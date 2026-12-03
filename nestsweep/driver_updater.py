"""Drivers: list device drivers, find newer ones on Windows Update, back up, update, restore.

Safety net, in order:
  1. Only a short list of device classes is ever updated here (display, sound/video, cameras,
     printers, monitors). Anything else, including a class Windows doesn't name, is left to
     Windows Update and the PC maker: a bad driver there can stop the PC booting or remove the
     keyboard, mouse or network needed to fix it.
  2. Only drivers dated *newer* than a known installed date are offered (no silent downgrades).
  3. One Windows Update driver package can apply to several devices. Every present device it
     matches is listed before approval, re-checked against a fresh device list right before
     installing, and must be in an allowed class and recoverable; the exact package revision
     shown is the one installed.
  4. A System Restore point is created and verified to exist before anything is installed.
     Without one (the user can choose to continue), only devices whose own driver was exported
     first are updated.
  5. Each third-party (oem*.inf) driver is exported with pnputil first; a device whose backup
     fails is skipped. Built-in Windows drivers stay in Windows' own driver store.
  6. Backups live in %ProgramData%\\Nestsweep\\DriverBackups, whose permissions are checked to be
     administrators-only before every backup and restore. Each backup's SHA-256 is kept both in
     the journal and in a record beside it in that folder; restore refuses any mismatch, restores
     only the backup the user picked, refuses when the same hardware ID is shared by another
     present device (it would be changed too), and reads the installed version back afterwards.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import tempfile
import time
import zipfile
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

from . import common, safety, windows_update

BACKUP_DIR = Path(os.environ.get("ProgramData") or r"C:\ProgramData") / common.APP_NAME / "DriverBackups"


class RestorePointError(RuntimeError):
    """No restore point could be created; the UI asks before continuing without one."""


def _ensure_backup_dir() -> Path:
    """%ProgramData%\\Nestsweep is readable and writable only by Administrators and SYSTEM (checked
    from its real permissions every time, see safety.secure_machine_root), so a standard user can't
    plant or swap a driver package for an elevated Nestsweep to install."""
    if not common.is_admin():
        raise PermissionError("Driver backups need administrator rights.")
    safety.secure_machine_root()
    BACKUP_DIR.mkdir(exist_ok=True)
    if not safety.driver_area_trusted():
        raise PermissionError("the driver backup folder can be changed by non-administrators or contains links, "
                              "so nothing was backed up")
    return BACKUP_DIR


def _staging() -> Path:
    """Scratch space for exports and restores, inside the admin-only folder (not %TEMP%)."""
    d = BACKUP_DIR.parent / "staging"
    d.mkdir(exist_ok=True)
    if safety.is_reparse(str(d)):
        raise PermissionError("the staging folder isn't a plain folder")
    return d


@dataclass
class Device:
    id: str                    # PnP device instance id
    name: str
    category: str
    manufacturer: str
    driver_version: str
    driver_date: str           # yyyy-MM-dd
    inf_name: str
    hardware_ids: list[str]
    problem_code: int = 0
    is_microsoft_inbox: bool = False
    update: dict | None = None     # matching newer Windows Update driver
    ignored: bool = False
    backups: list[str] = field(default_factory=list)   # backup file names, oldest first
    present: bool = True       # connected right now (Windows also keeps records of absent devices)
    affected: list[str] = field(default_factory=list)  # every present device the offered update matches


# Device Manager problem codes (CM_PROB_*) in plain words. Codes 22 and 45 are states the user
# chose or expects (disabled, unplugged), so they aren't counted as problems.
PROBLEMS = {
    1: "Not set up correctly", 3: "Driver may be damaged", 10: "Can't start", 12: "Not enough free resources",
    14: "Restart needed", 18: "Reinstall the driver", 19: "Settings in the registry are damaged",
    21: "Being removed", 22: "Disabled", 24: "Not present", 28: "No driver installed",
    29: "Disabled in firmware", 31: "Not working properly", 32: "Driver service is disabled",
    37: "Driver failed to load", 39: "Driver missing or damaged", 43: "Windows stopped this device",
    45: "Not connected", 47: "Prepared for safe removal", 48: "Driver blocked by Windows",
    52: "Driver signature can't be verified",
}
NOT_A_PROBLEM = {22, 45, 47}

# The only device classes whose drivers are updated from here. Everything else (storage, chipset,
# firmware, USB, input, network, Bluetooth, unknown or unnamed classes) is left to Windows Update
# and the PC maker's tools: a bad driver there can stop Windows booting or leave the PC without
# the keyboard, mouse or network needed to fix it.
OFFER_CLASSES = {"display", "media", "image", "camera", "printer", "monitor"}


def offerable(category: str) -> bool:
    return (category or "").strip().lower() in OFFER_CLASSES


def problem_text(code: int) -> str:
    return PROBLEMS.get(code, f"Problem (code {code})") if code else ""


def needs_attention(code: int) -> bool:
    return bool(code) and code not in NOT_A_PROBLEM


def scan_devices() -> list[Device]:
    rows = common.powershell_json(r"""
$err = @{}; $ids = @{}; $present = @{}
Get-CimInstance Win32_PnPEntity | ForEach-Object { $err[$_.PNPDeviceID] = $_.ConfigManagerErrorCode; $ids[$_.PNPDeviceID] = @($_.HardwareID) }
Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | ForEach-Object { $present[$_.InstanceId] = $true }
Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.DeviceName -and $_.InfName } | ForEach-Object {
  [pscustomobject]@{ Id=$_.DeviceID; Name=$_.DeviceName; Class=[string]$_.DeviceClass; Mfr=[string]$_.Manufacturer
    Provider=[string]$_.DriverProviderName; Version=[string]$_.DriverVersion
    Date= if ($_.DriverDate) { $_.DriverDate.ToString('yyyy-MM-dd') } else { '' }
    Inf=[string]$_.InfName; HwId=[string]$_.HardWareID; HwIds=@($ids[$_.DeviceID] | Where-Object { $_ })
    Err=[int]$err[$_.DeviceID]; Present=[bool]$present[$_.DeviceID] } }""", timeout=300)
    ignored = set(common.setting_get("du_ignored", []))
    out = []
    for r in rows:
        out.append(Device(r["Id"], r["Name"], r["Class"] or "OTHER", r["Mfr"] or r["Provider"], r["Version"],
                          r["Date"], r["Inf"], _hardware_ids(r), r["Err"] or 0,
                          r["Provider"] == "Microsoft" and not r["Inf"].lower().startswith("oem"),
                          ignored=r["Id"] in ignored, present=bool(r.get("Present", True))))
    return out


def _known_backups() -> dict[str, dict]:
    """Backups this app made, from the journal: {file name: info incl. sha256}."""
    out = {}
    for row in common.journal_open("driver_updater"):
        if row["action"] == "backup":
            info = json.loads(row["data"])
            out[info["file"]] = info
    return out


def _attach_backups(devs: list[Device]) -> None:
    known = _known_backups()
    if not known or not BACKUP_DIR.is_dir():
        return
    for d in devs:
        mine = [i for i in known.values() if i.get("device_id") == d.id and (BACKUP_DIR / i["file"]).is_file()]
        d.backups = [i["file"] for i in sorted(mine, key=lambda i: i["backup_created"])]


def _is_newer(update_date: str, installed_date: str) -> bool:
    """Both are yyyy-MM-dd. Either date unknown -> not offered (it can't be shown to be newer)."""
    dates = (update_date or "", installed_date or "")
    if not all(re_date.fullmatch(d) for d in dates):
        return False
    return dates[0] > dates[1]


re_date = re.compile(r"\d{4}-\d{2}-\d{2}")


def _hardware_ids(row: dict) -> list[str]:
    """The installed driver's hardware ID first (restore installs onto it), then every hardware ID
    Windows lists for the device, most specific first."""
    more = row.get("HwIds") or []
    if isinstance(more, dict):              # Windows PowerShell 5.1 sometimes wraps arrays
        more = more.get("value") or []
    if isinstance(more, str):
        more = [more]
    out = []
    for h in [row.get("HwId")] + list(more):
        if isinstance(h, str) and h and h.lower() not in (x.lower() for x in out):
            out.append(h)
    return out


def _hw_match(wu_id: str, device_ids: list[str]) -> bool:
    """Exact match against one of the device's own hardware IDs, the way Windows matches drivers.
    A prefix match would let a driver for a USB composite parent (USB\\VID_x&PID_y) land on its
    audio or camera child (USB\\VID_x&PID_y&MI_00), which is a different device class."""
    w = (wu_id or "").strip().lower()
    return bool(w) and any(h.lower() == w for h in device_ids)


def _offer_ok(update: dict, dev: "Device") -> bool:
    """Both the device and the driver Windows Update offers must be in a class we update."""
    return offerable(dev.category) and offerable(update.get("DriverClass") or "")


def affected_devices(update: dict, devs: list["Device"]) -> list["Device"]:
    """Every present device whose own hardware IDs include the package's hardware ID: Windows
    installs a driver package on all of them, not just the one the user clicked."""
    hw = update.get("DriverHardwareID") or ""
    return [d for d in devs if _hw_match(hw, d.hardware_ids)]


def _package_ok(update: dict, devs: list["Device"]) -> bool:
    group = affected_devices(update, devs)
    return bool(group) and all(_offer_ok(update, d) and _is_newer(update.get("DriverVerDate") or "", d.driver_date)
                               for d in group)


def scan(progress=None, notes: list | None = None) -> list[Device]:
    """Devices with any offered update attached. Problems (Windows Update unreachable...) are
    appended to `notes` instead of looking like "no updates"."""
    notes = [] if notes is None else notes
    if progress:
        progress("Listing devices")
    devs = scan_devices()
    if progress:
        progress("Asking Windows Update for newer drivers")
    try:
        updates = windows_update.search("Driver")
    except Exception as e:
        updates = []
        notes.append(f"Windows Update couldn't be checked for drivers: {e}")
    for u in updates:
        date = u.get("DriverVerDate") or ""
        if not _package_ok(u, devs):
            continue                  # some device it would land on isn't safe to update here
        group = affected_devices(u, devs)
        for d in group:
            if not d.update or date > (d.update.get("DriverVerDate") or ""):
                d.update = u
                d.affected = [g.id for g in group]
    try:
        _attach_backups(devs)
    except OSError:
        pass
    return devs


# ---------------------------------------------------------------- backup / restore

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(dev: Device, reason: str = "manual") -> str | None:
    """Export the device's current third-party driver package into a zip, journal its hash.
    Returns the file name, or None for built-in Windows drivers (nothing to export)."""
    if not dev.inf_name.lower().startswith("oem"):
        return None
    folder = _ensure_backup_dir()
    with tempfile.TemporaryDirectory(dir=_staging()) as tmp:
        cp = common.run(["pnputil", "/export-driver", dev.inf_name, tmp], timeout=300)
        if cp.returncode != 0:
            raise RuntimeError(cp.stdout.strip() or cp.stderr.strip() or "pnputil export failed")
        safe = lambda s: re.sub(r'[^\w.-]+', "_", s)[:40]
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dev_tag = hashlib.sha1(dev.id.encode()).hexdigest()[:8]
        name = f"{safe(dev.manufacturer)}_{safe(dev.name)}_{safe(dev.driver_version)}_{dev_tag}_{stamp}.zip"
        infs = sorted(os.path.relpath(os.path.join(r, f), tmp) for r, _, fs in os.walk(tmp) for f in fs
                      if f.lower().endswith(".inf"))
        if len(infs) != 1:
            raise RuntimeError(f"the exported driver has {len(infs)} INF files, so it can't be restored reliably")
        info = {"backup_created": time.strftime("%Y-%m-%dT%H:%M:%S"), "device_id": dev.id, "file": name, "reason": reason,
                "hardware_ids": dev.hardware_ids, "oem_inf": dev.inf_name, "inf_file": infs[0],
                "driver_version": dev.driver_version, "driver_date": dev.driver_date,
                "manufacturer": dev.manufacturer, "name": dev.name}
        dest = folder / name
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for root, _, files in os.walk(tmp):
                for f in files:
                    full = os.path.join(root, f)
                    z.write(full, os.path.relpath(full, tmp))
            z.writestr("DriverInfo.json", json.dumps(info, indent=2))
    info["sha256"] = _sha256(dest)
    # A second copy of the digest in the admin-only folder: the journal is in the user's profile.
    (folder / (name + ".json")).write_text(json.dumps(info, indent=2), encoding="utf-8")
    common.journal_add("driver_updater", dev.id, "backup", info)
    return name


def _force_install(hardware_id: str, inf: str) -> bool:
    """UpdateDriverForPlugAndPlayDevices with INSTALLFLAG_FORCE (allows going back to an older
    driver). Applies to every present device with this hardware ID, which is how Windows itself
    rolls back identical devices."""
    fn = ctypes.windll.newdev.UpdateDriverForPlugAndPlayDevicesW
    fn.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.BOOL)]
    reboot = wintypes.BOOL(False)
    ok = fn(None, hardware_id, inf, 0x1, ctypes.byref(reboot))
    if not ok:
        raise ctypes.WinError()
    return bool(reboot.value)


def _installed(device_id: str) -> Device | None:
    return next((d for d in scan_devices() if d.id == device_id), None)


def restore(dev: Device, file_name: str) -> dict:
    """Reinstall the backup the user picked for this device, if that can be done safely."""
    if not common.is_admin():
        raise PermissionError("Restoring drivers requires administrator rights.")
    if not file_name:
        raise ValueError("Pick which backup to restore.")
    if not safety.driver_area_trusted():
        raise PermissionError("Nestsweep's backup folder doesn't have administrator-only permissions any more, "
                              "so nothing from it will be installed.")
    known = _known_backups()
    info = known.get(file_name)
    if not info or info.get("device_id") != dev.id or os.path.basename(file_name) != file_name:
        raise FileNotFoundError(f"There's no backup called {file_name} for {dev.name}.")
    path = BACKUP_DIR / file_name
    if not path.is_file() or safety.is_reparse(str(path)):
        raise FileNotFoundError(f"{file_name} is missing from the backup folder.")
    # The backup and its record must each be administrators-only (not just the folders above them).
    if not safety.admin_only(str(path)):
        raise PermissionError("The backup file can be changed by non-administrators, so it won't be installed.")
    digest = _sha256(path)
    side = BACKUP_DIR / (file_name + ".json")
    if side.is_file():
        if safety.is_reparse(str(side)) or not safety.admin_only(str(side)):
            raise PermissionError("The backup's record can be changed by non-administrators, so it won't be installed.")
        side_sha = json.loads(side.read_text(encoding="utf-8")).get("sha256")
    else:
        side_sha = info.get("sha256")    # made before 1.0.5: the admin-only file and the journal must agree
    if digest != info.get("sha256") or digest != side_sha:
        raise PermissionError("The backup file has been changed since it was made, so it won't be installed.")
    # Work from a fresh device list, not the scan the dialog was built from: the device must be
    # connected right now, and its current hardware ID is the one used.
    live = scan_devices()
    target = next((d for d in live if d.id == dev.id and d.present), None)
    if target is None:
        raise FileNotFoundError(f"{dev.name} isn't connected right now, so nothing was restored.")
    if not target.hardware_ids:
        raise ValueError(f"{dev.name} has no hardware ID to install onto.")
    hwid = target.hardware_ids[0]
    # Windows installs onto every present device with this hardware ID. If another device shares
    # it, restoring here would silently change that one too: refuse (Device Manager's per-device
    # "Roll Back Driver" is the safe tool for that case).
    # Absent devices count too: being cautious costs a refusal, guessing wrong costs a device.
    others = [d for d in live if d.id != dev.id and _hw_match(hwid, d.hardware_ids)]
    if others:
        raise PermissionError(f"{len(others)} other device(s) ({', '.join(d.name for d in others[:3])}) share this "
                              "hardware ID and would be changed too, so Nestsweep won't restore it. Use Device "
                              "Manager > the device > Driver > Roll Back Driver instead.")
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory(dir=_staging()) as tmp:
        z.extractall(tmp)        # zipfile strips absolute paths and ".." parts
        infs = [os.path.join(r, f) for r, _, fs in os.walk(tmp) for f in fs if f.lower().endswith(".inf")]
        want = info.get("inf_file")
        if want:
            infs = [i for i in infs if os.path.relpath(i, tmp) == want]
        if len(infs) != 1:
            raise FileNotFoundError("The backup doesn't contain exactly one matching driver INF, so it wasn't installed.")
        cp = common.run(["pnputil", "/add-driver", infs[0]], timeout=600)
        if cp.returncode not in (0, 259, 3010):    # 259: already in the store, 3010: restart needed
            raise RuntimeError(cp.stdout.strip() or "pnputil couldn't add the driver")
        reboot = _force_install(hwid, infs[0])
    common.journal_add("driver_updater", dev.id, "restore", info)
    now = _installed(dev.id)
    actual = now.driver_version if now else ""
    return {"device": dev.name, "version": actual or info["driver_version"], "expected": info["driver_version"],
            "verified": bool(actual) and actual == info["driver_version"], "reboot_required": reboot}


def _latest_restore_point() -> int:
    """Highest restore point sequence number (0 if none). Compared before/after, because Windows
    may delete the oldest point when it adds one, so the count alone can't be trusted."""
    out = common.powershell("$p = @(Get-ComputerRestorePoint -ErrorAction SilentlyContinue);"
                            " if ($p.Count) { ($p | Measure-Object -Property SequenceNumber -Maximum).Maximum } else { 0 }",
                            timeout=120)
    return int((out.strip() or "0").split()[0])


def create_restore_point(description: str = f"{common.APP_NAME} driver update") -> None:
    """Create a restore point and confirm a new one exists. Raises RestorePointError otherwise."""
    try:
        before = _latest_restore_point()
        common.powershell("Checkpoint-Computer -Description $env:NS_DESC -RestorePointType MODIFY_SETTINGS",
                          timeout=900, args={"desc": description}, strict=True)
        after = _latest_restore_point()
    except Exception as e:
        raise RestorePointError(f"Windows couldn't create a restore point ({e}). System Restore may be turned off.")
    if after <= before:
        raise RestorePointError("Windows didn't create a restore point. It allows one every 24 hours, "
                                "or System Restore may be turned off for this drive.")


def update(devices: list[Device], restore_point: bool = True, progress=None) -> dict:
    """Install newer drivers. Returns {"results": [...], "skipped": ["Device: reason", ...]}.

    Each selected device's package is re-checked against a fresh device list: every device it
    would land on must be the same set that was shown, still eligible, and recoverable (its own
    driver exported first, or, for a built-in Windows driver, a verified restore point)."""
    if not common.is_admin():
        raise PermissionError("Updating drivers requires administrator rights.")
    picks = [d for d in devices if d.update]
    if not picks:
        return {"results": [], "skipped": []}
    if progress:
        progress("Checking devices again")
    live = scan_devices()
    packages: dict[tuple[str, int], dict] = {}
    skipped: list[str] = []
    for d in picks:
        u = d.update
        key = (u.get("Id"), int(u.get("Rev") or 0))
        if key in packages:
            continue
        group = affected_devices(u, live)
        if sorted(g.id for g in group) != sorted(d.affected or [d.id]):
            skipped.append(f"{d.name}: the devices this driver would install on changed since the scan; scan again")
            continue
        if not _package_ok(u, live):
            skipped.append(f"{d.name}: not eligible any more; scan again")
            continue
        packages[key] = {"update": u, "group": group, "state": _group_state(group)}
    if not packages:
        return {"results": [], "skipped": skipped}
    made_rp = False
    if restore_point:
        if progress:
            progress("Creating a System Restore point")
        create_restore_point()
        made_rp = True
    ready = []
    for key, pk in packages.items():
        reasons = []
        for g in pk["group"]:
            if g.inf_name.lower().startswith("oem"):
                if progress:
                    progress(f"Backing up {g.name}")
                try:
                    backup(g, "before_update")
                except Exception as e:
                    reasons.append(f"{g.name}'s backup failed ({e})")
            elif not made_rp:
                reasons.append(f"{g.name} uses a built-in Windows driver, which can only be rolled back "
                               "with a restore point")
        if reasons:
            skipped.append(f"{pk['update'].get('Title') or 'Driver'}: not installed because " + "; ".join(reasons))
        else:
            ready.append(key)
    if ready:
        # The restore point and exports take a while: check once more, right before installing,
        # that every package still lands on exactly the same devices, still on the drivers that
        # were backed up.
        if progress:
            progress("Checking devices once more")
        now = scan_devices()
        still = []
        for key in ready:
            pk = packages[key]
            group = affected_devices(pk["update"], now)
            if _group_state(group) != pk["state"]:
                skipped.append(f"{pk['update'].get('Title') or 'Driver'}: devices or their drivers changed during the "
                               "backup, so it wasn't installed; scan again")
            else:
                still.append(key)
        ready = still
    results = []
    if ready:
        if progress:
            progress("Downloading and installing drivers")
        results = windows_update.install(ready)
        for r in results:
            common.journal_add("driver_updater", r["Id"], "update", r)
    return {"results": results, "skipped": skipped, "requested": len(ready)}


def _group_state(group: list[Device]) -> list[tuple[str, str, str]]:
    """Which devices, on which driver package and version: compared before and after backups."""
    return sorted((g.id, g.inf_name.lower(), g.driver_version) for g in group)


def set_ignored(device_id: str, on: bool) -> None:
    s = set(common.setting_get("du_ignored", []))
    s.add(device_id) if on else s.discard(device_id)
    common.setting_set("du_ignored", sorted(s))
