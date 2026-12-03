"""Uninstaller: list installed software, run its own uninstaller, then offer to sweep leftovers.

Flow: launch the vendor uninstaller -> wait for it -> check it reported success and the program
is really gone -> look for leftover tasks, services, registry keys, shortcuts and folders -> the
user confirms each item -> everything is re-checked, registry keys, services and tasks are
exported first, and folders and shortcuts are moved to quarantine (quarantine.py), so a mistake
can be put back.

Only a program's own registered install folder is pre-ticked; anything found by name is listed
unticked. Per-user programs and Store apps are never uninstalled while Nestsweep runs as
administrator: their uninstaller would run with admin rights, possibly in another account.

Leftover detection is conservative (see safety.py): install folders that are too broad,
shared with another program, or inside Windows are ignored; Microsoft services/tasks and
anything that also matches another installed program are never offered.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import winreg
from dataclasses import dataclass, asdict, field

from . import common, quarantine, safety

# Exit codes that mean the uninstaller finished: success, and MSI's "restart needed/started".
OK_CODES = {0}
RESTART_CODES = {3010, 1641}

UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
SOURCES = [
    (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
    (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
    (winreg.HKEY_CURRENT_USER, 0),
]


@dataclass
class Software:
    id: str
    name: str
    version: str
    publisher: str
    install_location: str
    install_date: str
    size_bytes: int
    uninstall_string: str
    quiet_uninstall_string: str
    is_store_app: bool = False
    reg_path: str = ""
    reg_view: int = 0


@dataclass
class Leftover:
    kind: str          # folder | registry | service | task | shortcut
    target: str
    detail: dict = field(default_factory=dict)


def scan(include_store_apps: bool = True) -> list[Software]:
    out: dict[str, Software] = {}
    for hive, view in SOURCES:
        for key in common.reg_subkeys(hive, UNINSTALL, view):
            path = f"{UNINSTALL}\\{key}"
            v = {k: val for k, (val, _) in common.reg_values(hive, path, view).items()}
            name = v.get("DisplayName")
            if not name or v.get("SystemComponent") == 1 or v.get("ParentKeyName") or v.get("ReleaseType") in ("Update", "Hotfix", "Security Update"):
                continue
            if not (v.get("UninstallString") or v.get("QuietUninstallString")):
                continue
            sid = f"{common.HIVE_NAMES[hive]}:{view}:{key}"
            dedupe = (str(name).lower(), str(v.get("DisplayVersion", "")))
            if any((s.name.lower(), s.version) == dedupe for s in out.values()):
                continue
            out[sid] = Software(
                sid, str(name), str(v.get("DisplayVersion", "")), str(v.get("Publisher", "")),
                str(v.get("InstallLocation", "")).strip('"'), _fmt_date(v.get("InstallDate")),
                _size_kb(v.get("EstimatedSize")) * 1024,
                str(v.get("UninstallString", "")), str(v.get("QuietUninstallString", "")),
                False, f"{common.HIVE_NAMES[hive]}\\{path}", view,
            )
    items = list(out.values())
    if include_store_apps:
        items += _store_apps()
    return sorted(items, key=lambda s: s.name.lower())


def _size_kb(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0           # some installers write text or binary here


def _fmt_date(d) -> str:
    d = str(d or "")
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if re.fullmatch(r"\d{8}", d) else d


def _store_publisher(cert: str) -> str:
    """Store packages are signed CN=<GUID> by the Store; show that as "Microsoft Store"."""
    cn = re.sub(r"^CN=([^,]+).*", r"\1", cert)
    return "Microsoft Store" if re.fullmatch(r"[0-9A-Fa-f-]{36}", cn) else cn


def _store_apps() -> list[Software]:
    try:
        rows = common.powershell_json(
            "Get-AppxPackage | Where-Object { -not $_.IsFramework -and $_.SignatureKind -eq 'Store' -and -not $_.NonRemovable } |"
            " Select-Object Name, PackageFullName, Version, Publisher, InstallLocation", timeout=120)
    except Exception:
        return []
    return [Software("appx:" + r["PackageFullName"], r["Name"], r["Version"],
                     _store_publisher(r.get("Publisher") or ""), r.get("InstallLocation") or "",
                     "", 0, "", "", True) for r in rows]


# ---------------------------------------------------------------- remove

def is_per_user(sw: Software) -> bool:
    return sw.is_store_app or sw.reg_path.upper().startswith("HKCU")


def run_uninstaller(sw: Software, quiet: bool = False, progress=None) -> dict:
    """Run the vendor uninstaller and wait for it (and helpers it spawns) to exit.
    Returns {"code": exit code, "helpers_running": True if a helper outlived the wait}."""
    if common.is_admin() and is_per_user(sw):
        raise PermissionError(f"{sw.name} was installed just for your account. Nestsweep is running as "
                              "administrator, so it won't run that uninstaller: open Nestsweep normally "
                              "(not as administrator) to remove it.")
    _remember_location(sw)
    if progress:
        progress("launching_installer")
    if sw.is_store_app:
        # Synchronous: Remove-AppxPackage returns when Windows has removed the package (strict mode
        # makes any failure raise). Absence is then confirmed by registration_state in outcome().
        common.powershell("Remove-AppxPackage -Package $env:NS_PKG", args={"pkg": sw.id[5:]}, strict=True)
        return {"code": 0, "helpers_running": False, "tracked": True, "helpers_unknown": False}
    cmd = sw.quiet_uninstall_string if quiet and sw.quiet_uninstall_string else sw.uninstall_string
    # MsiExec /I{GUID} opens a modify dialog; /X{GUID} removes.
    cmd = re.sub(r"(?i)(msiexec(?:\.exe)?\s+)/I\s*(\{)", r"\1/X\2", cmd)
    # Uninstall strings are command lines written by the vendor's installer, so they go through
    # cmd.exe as Windows itself runs them, but via the System32 copy with AutoRun disabled (/d).
    before = _helpers()          # None: Windows wouldn't list processes
    # Started suspended and put in a job before it runs, so every process it starts is followed,
    # whatever it's called (then resumed; if it can't be resumed it is stopped, never left frozen).
    proc = subprocess.Popen(f'"{common.sys32("cmd")}" /d /s /c "{cmd}"', creationflags=0x00000004)   # CREATE_SUSPENDED
    job = None
    try:                         # the job handle is closed on every path from here on
        try:
            job = _Job.track(proc)
        finally:
            _resume(proc)
        if progress:
            progress("waiting_for_installer")
        proc.wait()
        # Many uninstallers re-launch themselves from %TEMP% and exit immediately (Au_.exe, Un_A.exe ...).
        deadline = time.time() + 600
        while True:
            # One process snapshot per check; both answers come from it, so they can't disagree.
            now = _helpers()
            unknown = before is None or now is None
            running = (job is not None and job.active()) or (not unknown and bool(now - before))
            if not running or time.time() >= deadline:
                break
            time.sleep(1)
        return {"code": proc.returncode, "helpers_running": running, "tracked": job is not None,
                "helpers_unknown": unknown}
    finally:
        if job is not None:
            job.close()


def _resume(proc) -> None:
    import ctypes
    try:
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
        if ntdll.NtResumeProcess(ctypes.c_void_p(int(proc._handle))) == 0:
            return
    except (OSError, AttributeError, ValueError):
        pass
    proc.kill()
    raise OSError("the uninstaller couldn't be started")


class _Job:
    """A Windows job object the uninstaller is put in, so its child processes can be waited for
    whatever they're named. It never kills anything (no kill-on-close)."""
    def __init__(self, handle):
        self.h = handle

    @classmethod
    def track(cls, proc):
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateJobObjectW.restype = wintypes.HANDLE
            k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            h = k.CreateJobObjectW(None, None)
            if not h:
                return None
            if not k.AssignProcessToJobObject(h, wintypes.HANDLE(int(proc._handle))):
                k.CloseHandle.argtypes = [wintypes.HANDLE]
                k.CloseHandle(h)
                return None
            return cls(h)
        except (OSError, AttributeError, ValueError):
            return None

    def close(self) -> None:
        if self.h:
            import ctypes
            k = ctypes.WinDLL("kernel32")
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            k.CloseHandle(self.h)
            self.h = None

    def active(self) -> bool:
        import ctypes
        from ctypes import wintypes

        class INFO(ctypes.Structure):
            _fields_ = [("tu", ctypes.c_longlong), ("tk", ctypes.c_longlong), ("pu", ctypes.c_longlong),
                        ("pk", ctypes.c_longlong), ("faults", wintypes.DWORD), ("total", wintypes.DWORD),
                        ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                ctypes.c_void_p]
        info = INFO()
        if not k.QueryInformationJobObject(self.h, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            return True          # can't tell: assume something is still running
        return info.active > 0


def outcome(sw: Software, result: dict) -> str | None:
    """Why leftovers must NOT be offered yet, or None when the program is verifiably gone.
    Leftovers need positive evidence the uninstaller finished: its processes were followed (job
    object) and Windows could list processes before and after. Work it hands to a Windows service
    (e.g. MSI) is covered by the registration check below."""
    if not result.get("tracked", False) or result.get("helpers_unknown"):
        return (f"Nestsweep couldn't follow {sw.name}'s uninstaller to the end, so its leftovers weren't "
                "touched. Scan again after it has finished.")
    if result.get("helpers_running"):
        return f"{sw.name}'s uninstaller is still running, so leftovers weren't checked. Scan again when it's done."
    code = result.get("code")
    if code in RESTART_CODES:
        return f"{sw.name} needs a restart to finish uninstalling. Restart, then check for leftovers."
    if code not in OK_CODES:
        return f"{sw.name}'s uninstaller reported an error (code {code}), so nothing else was removed."
    state = registration_state(sw)
    if state == "present":
        return f"{sw.name} is still installed (the uninstaller was cancelled or didn't finish)"
    if state == "unknown":
        return f"Nestsweep couldn't confirm {sw.name} was removed, so its leftovers weren't touched."
    return None


def _helpers() -> set[tuple[str, str]] | None:
    """Running uninstaller helper processes as (name, pid), so only ones started by this
    uninstall are waited for."""
    cp = common.run(["tasklist", "/fo", "csv", "/nh"])
    if cp.returncode != 0:
        return None                  # unknown, never "none running"
    out = set()
    for line in cp.stdout.splitlines():
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) > 1 and parts[0].lower() in {"au_.exe", "un_a.exe", "un_b.exe", "uninstall.exe", "unins000.exe"}:
            out.add((parts[0].lower(), parts[1]))
    return out


def _remember_location(sw: Software) -> None:
    common.journal_add("uninstaller", sw.id, "remove", asdict(sw))


def registration_state(sw: Software) -> str:
    """After the vendor uninstaller exits: "present", "absent" or "unknown" (couldn't read)."""
    if sw.is_store_app:
        # Only an explicit answer counts: empty or unexpected output, or any error, is "unknown".
        try:
            out = common.powershell(
                "$p = @(Get-AppxPackage -ErrorAction Stop | Where-Object { $_.PackageFullName -eq $env:NS_PKG });"
                " if ($p.Count -gt 0) { 'present' } else { 'absent' }", args={"pkg": sw.id[5:]}, strict=True)
        except Exception:
            return "unknown"
        out = out.strip()
        return out if out in ("present", "absent") else "unknown"
    hive_name, _, sub = sw.reg_path.partition("\\")
    if not sub or hive_name not in common.HIVES:
        return "unknown"
    return common.reg_key_state(common.HIVES[hive_name], sub, sw.reg_view)


def still_installed(sw: Software) -> bool:
    return registration_state(sw) != "absent"


def find_leftovers(sw: Software, others: list[Software] = ()) -> list[Leftover]:
    """Look for what the vendor uninstaller left behind. `others` are the other installed
    programs; anything that could belong to one of them is never offered.

    Each leftover carries detail["suggested"]: True only for items that clearly belonged to this
    program (its own install folder, its registry keys, its shortcuts). Name-matched folders,
    services and tasks are listed unticked so the user decides.
    """
    if sw.is_store_app:
        return []
    out: list[Leftover] = []
    tokens = _tokens(sw)
    other_locs = [o.install_location for o in others if o.install_location and o.id != sw.id]
    # Many programs register no InstallLocation; their uninstaller's folder tells us where they live.
    for o in others:
        if o.id != sw.id and o.uninstall_string:
            exe_dir = os.path.dirname(common.exe_from_command(o.uninstall_string))
            if exe_dir and not safety.is_protected_dir(exe_dir) and not safety.is_inside_windows(exe_dir):
                other_locs.append(exe_dir)
    other_names = set()
    for o in others:
        if o.id != sw.id:
            other_names |= _tokens(o)["name"]
    loc = safety.safe_install_location(sw.install_location, other_locs)
    # Other programs' folders, but only the specific ones: a program that (wrongly) reports
    # "C:\\Program Files" as its location must not make everything inside look like it's taken.
    other_safe = [n for n in (safety.safe_install_location(o) for o in other_locs) if n]

    def owned_by_other(path: str, own_folder: bool = False) -> bool:
        n = safety.norm(path)
        for o in other_safe:
            if n == o or o.startswith(n + "\\") or n.startswith(o + "\\"):
                return True
        # a folder found only by name is skipped when another installed program has the same name
        return not own_folder and _matches(os.path.basename(n), other_names)

    # 1. registry: Software\<Publisher>\<Product>  (the Uninstall key itself is gone by now)
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for vendor in common.reg_subkeys(hive, "Software"):
            if vendor.lower() in tokens["publisher"] and vendor.lower() not in ("microsoft", "classes", "policies", "wow6432node"):
                for prod in common.reg_subkeys(hive, f"Software\\{vendor}"):
                    if _matches(prod, tokens["name"]) and not _matches(prod, other_names):
                        out.append(Leftover("registry", f"{common.HIVE_NAMES[hive]}\\Software\\{vendor}\\{prod}",
                                            {"view": 0, "suggested": False}))     # found by name: opt-in
    # 2. folders: the install folder + AppData/ProgramData/Program Files folders named after the product
    cands: dict[str, bool] = {}
    if loc:
        # Only pre-ticked when it's a normal program folder; anywhere else (D:\\Games, Documents\\Tools)
        # the folder may hold other things, so the user decides. A folder named after the publisher
        # rather than the product (C:\\Program Files\\Acme) is often shared with the publisher's
        # other programs, which may not say where they live (MSI installs), so it isn't pre-ticked either.
        cands[sw.install_location.strip().strip('"').rstrip("\\")] = \
            safety.under_program_files(loc) and not safety.in_personal_folder(loc) \
            and not _maybe_shared(loc, sw, others, tokens)
    for base in (os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA"), os.environ.get("PROGRAMDATA"),
                 os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")):
        if not base or not os.path.isdir(base):
            continue
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for d in names:
            if _matches(d, tokens["name"]):
                cands.setdefault(os.path.join(base, d), False)
            elif d.lower() in tokens["publisher"]:
                pub = os.path.join(base, d)
                if os.path.isdir(pub) and not safety.is_reparse(pub):
                    try:
                        inner = os.listdir(pub)
                    except OSError:
                        inner = []
                    for x in inner:
                        if _matches(x, tokens["name"]):
                            cands.setdefault(os.path.join(pub, x), False)
    seen = set()
    for c, suggested in cands.items():
        key = safety.norm(c)
        if key in seen:
            continue
        seen.add(key)
        if (os.path.isdir(c) and not safety.is_reparse(c) and not safety.is_protected_dir(c)
                and not safety.is_inside_windows(c) and not owned_by_other(c, own_folder=(key == loc))):
            try:
                ident = list(safety.file_identity(c, is_dir=True)[:2])
            except OSError:
                continue                       # can't identify it, so it can't be re-checked later
            out.append(Leftover("folder", c, {"size": _dir_size(c), "suggested": suggested, "ident": ident,
                                              "program": sw.name}))
    # 3. services and scheduled tasks whose program lives in the (verified) install folder
    if loc:
        base = r"SYSTEM\CurrentControlSet\Services"
        for svc in common.reg_subkeys(winreg.HKEY_LOCAL_MACHINE, base):
            v = {k: val for k, (val, _) in common.reg_values(winreg.HKEY_LOCAL_MACHINE, f"{base}\\{svc}").items()}
            img = str(v.get("ImagePath") or "")
            if img and safety.is_under(common.exe_from_command(img), loc) and not safety.is_critical_service(svc, v):
                out.append(Leftover("service", svc, {"suggested": False, "loc": loc, "image": img}))
        try:
            # One read per task: its exported definition gives both the program (to decide
            # ownership) and the digest (to re-check at removal), so they describe the same task.
            for t in common.powershell_json(_TASK_READ):
                cmds = task_commands(t, loc)
                if not (cmds and t.get("Digest") and not safety.is_system_task(t["Path"])):
                    continue
                try:
                    safety.check_task_ref(t["Path"], t["Name"])
                except ValueError:
                    continue
                out.append(Leftover("task", t["Path"] + t["Name"], {"path": t["Path"], "name": t["Name"],
                                                                    "exec": "; ".join(cmds), "digest": t["Digest"],
                                                                    "loc": loc, "suggested": False}))
        except Exception:
            pass
    # 4. Start Menu shortcuts named after the product
    for menu in (os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
                 os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs")):
        if not os.path.isdir(menu):
            continue
        for root, _, files in safety.walk(menu):
            for f in files:
                if f.lower().endswith(".lnk") and _matches(f[:-4], tokens["name"]) and not _matches(f[:-4], other_names):
                    lnk = os.path.join(root, f)
                    try:
                        ident = list(safety.file_identity(lnk))
                    except OSError:
                        continue
                    out.append(Leftover("shortcut", lnk, {"suggested": False, "program": sw.name, "ident": ident}))
    return out


# Every non-Microsoft task, read once: its exported XML, the SHA-256 of that XML (the whole
# definition: every action, trigger, account and setting) and the first program, from the same XML.
_TASK_READ = ("Get-ScheduledTask | Where-Object { $_.TaskPath -notlike '\\Microsoft\\*' } | ForEach-Object {"
              " $x = [string](Export-ScheduledTask -InputObject $_); $ex = @(); $n = -1;"
              " try { $a = ([xml]$x).Task.Actions;"
              "  $n = @($a.ChildNodes | Where-Object { $_.NodeType -eq 'Element' }).Count;"
              "  $ex = @($a.ChildNodes | Where-Object { $_.LocalName -eq 'Exec' } | ForEach-Object { [string]$_.Command }) } catch { };"
              " [pscustomobject]@{ Path = $_.TaskPath; Name = $_.TaskName; Actions = $n; Exec = ($ex -join [char]10);"
              " Digest = (-join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::Unicode.GetBytes($x))"
              " | ForEach-Object { $_.ToString('x2') })) } }")


def task_commands(t: dict, loc: str) -> list[str] | None:
    """A task is a candidate only if EVERY one of its actions is a program inside `loc`. A task that
    also sends mail, shows a message, runs a COM handler, runs something elsewhere, or whose
    actions couldn't be read, is ambiguous and left alone."""
    raw = [c for c in str(t.get("Exec") or "").split("\n") if c.strip()]
    if not raw or t.get("Actions") != len(raw):
        return None
    cmds = [os.path.expandvars(c.strip().strip('"')) for c in raw]
    if not all(c and safety.is_under(c, loc) for c in cmds):
        return None
    return cmds


def _maybe_shared(loc: str, sw: Software, others: list[Software], tokens: dict) -> bool:
    """Could this install folder hold another program too? True when it's named after the publisher
    and not the product, or when another installed program from the same publisher doesn't say
    where it lives."""
    base = os.path.basename(loc).lower()
    if base in tokens["publisher"] and not _matches(base, tokens["name"]):
        return True
    pub = (sw.publisher or "").strip().lower()
    for o in others:
        if o.id == sw.id or not pub or (o.publisher or "").strip().lower() != pub:
            continue
        if not o.install_location:
            return True
    return False


def _tokens(sw: Software) -> dict:
    name = re.sub(r"\s*[\d.]+(\s*\(.*\))?$", "", sw.name).strip().lower()
    pub = sw.publisher.lower()
    pub_words = {pub, pub.split(",")[0].strip(), pub.split(" ")[0]} - {""}
    return {"name": {name, name.replace(" ", "")}, "publisher": pub_words}


def _matches(candidate: str, names: set[str]) -> bool:
    c = candidate.lower()
    return any(n and len(n) >= 4 and (c == n or c.replace(" ", "") == n) for n in names)


def _dir_size(p: str) -> int:
    total = 0
    for root, _, files in safety.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _backup_file(tag: str, ext: str):
    import uuid
    safe = re.sub(r"[^\w.-]+", "_", tag)[-60:]
    return common.BACKUP_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}_{safe}{ext}"


def remove_leftovers(leftovers: list[Leftover], progress=None) -> dict:
    stats = {"removed": 0, "errors": []}
    order = {"task": 0, "service": 1, "registry": 2, "shortcut": 3, "folder": 4}
    for lo in sorted(leftovers, key=lambda l: order[l.kind]):
        if progress:
            progress({"task": "deleting_tasks", "service": "deleting_services", "registry": "deleting_registry_keys",
                      "shortcut": "deleting_startup_objects", "folder": "deleting_files"}[lo.kind])
        try:
            if lo.kind == "task":
                safety.check_task_ref(lo.detail["path"], lo.detail["name"])
                if safety.is_system_task(lo.detail["path"]):
                    raise PermissionError("Windows tasks are never removed")
                # Export the task's XML first (re-import with schtasks /create /xml); no backup, no delete.
                dest = _backup_file("leftover_task_" + lo.detail["name"], ".xml")
                # Still the task that was reviewed: its whole exported definition is unchanged.
                common.powershell("$t = @(Get-ScheduledTask | Where-Object { $_.TaskPath -eq $env:NS_PATH -and"
                                  " $_.TaskName -eq $env:NS_NAME }); if ($t.Count -ne 1) { throw 'task not found' };"
                                  " $x = Export-ScheduledTask -InputObject $t[0];"
                                  " if (-not $x) { throw 'could not export the task' };"
                                  " $d = -join ([Security.Cryptography.SHA256]::Create().ComputeHash("
                                  "[Text.Encoding]::Unicode.GetBytes([string]$x)) | ForEach-Object { $_.ToString('x2') });"
                                  " if (-not $env:NS_DIGEST -or $d -ne $env:NS_DIGEST) { throw 'the task changed since it was reviewed' };"
                                  " [IO.File]::WriteAllText($env:NS_DEST, $x, [Text.Encoding]::Unicode);"
                                  " $t[0] | Unregister-ScheduledTask -Confirm:$false",
                                  args={"path": lo.detail["path"], "name": lo.detail["name"], "dest": str(dest),
                                        "digest": lo.detail.get("digest", "")}, strict=True)
            elif lo.kind == "service":
                v = {k: val for k, (val, _) in common.reg_values(
                    winreg.HKEY_LOCAL_MACHINE, f"SYSTEM\\CurrentControlSet\\Services\\{lo.target}").items()}
                if safety.is_critical_service(lo.target, v):
                    raise PermissionError("protected service")
                img = str(v.get("ImagePath") or "")
                if not lo.detail.get("loc") or img != lo.detail.get("image") or \
                        not safety.is_under(common.exe_from_command(img), lo.detail["loc"]):
                    raise PermissionError("the service changed since it was reviewed, so it was left alone")
                if not common.reg_export(f"HKLM\\SYSTEM\\CurrentControlSet\\Services\\{lo.target}",
                                         "leftover_service_" + lo.target):
                    raise OSError("couldn't back up the service's settings, so it was left alone")
                common.run(["sc", "stop", lo.target])
                cp = common.run(["sc", "delete", lo.target])
                if cp.returncode:
                    raise OSError(cp.stdout.strip())
            elif lo.kind == "registry":
                view = lo.detail.get("view", 0)
                if not common.reg_export(lo.target, "leftover_" + lo.target, view):
                    raise OSError("couldn't back up the key, so it was left alone")
                root, sub = common.split_key(lo.target)
                common.reg_delete_tree(root, sub, view)
            elif lo.kind == "shortcut":
                if safety.is_reparse(lo.target) or not lo.target.lower().endswith(".lnk") or not lo.detail.get("ident"):
                    raise PermissionError("not a plain shortcut")
                # Moved through a handle, and only if it is still the very file that was reviewed.
                quarantine.move_in(lo.target, lo.detail.get("program", ""), "shortcut", expect=lo.detail["ident"])
            elif lo.kind == "folder":
                if (safety.is_reparse(lo.target) or safety.is_protected_dir(lo.target)
                        or safety.is_inside_windows(lo.target)):
                    raise PermissionError("protected folder")
                if not lo.detail.get("ident"):
                    raise PermissionError("the folder wasn't identified when it was found, so it was left alone")
                # Moved, not deleted, through a handle to the reviewed folder (checked on that same
                # handle), so it can be put back from the Uninstaller page and can't be swapped first.
                quarantine.move_in(lo.target, lo.detail.get("program", ""), "folder", lo.detail.get("size", 0),
                                   expect=lo.detail["ident"])
            stats["removed"] += 1
        except Exception as e:
            stats["errors"].append(f"{lo.kind} {lo.target}: {e}")
    common.journal_add("uninstaller", "leftovers", "cleanup", {"removed": stats["removed"], "items": [asdict(l) for l in leftovers]})
    return stats
