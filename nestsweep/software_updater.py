"""App updates: find outdated applications (winget) and missing Windows patches (Windows Update).

Flow: scan -> the user picks -> each app is upgraded silently by winget, patches are
installed through the Windows Update Agent. Skipped versions and ignored apps are remembered.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import common, safety, windows_update


@dataclass
class Product:
    id: str
    name: str
    current_version: str
    available_version: str
    source: str
    category: str = "application"     # application | windows-patch
    severity: str = "unknown"
    size_bytes: int = 0
    ignored: bool = False
    status: str = ""


_WINGET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def winget_path() -> str | None:
    """Where winget.exe is, never found through PATH or the current folder.

    Normally that's the App Installer alias in the user's WindowsApps folder. When Nestsweep runs as
    administrator it uses the real winget.exe inside App Installer's package folder under
    %ProgramFiles%\\WindowsApps instead: only Windows can write there, whereas the alias folder is
    writable by the user, and whatever is there would run with admin rights."""
    import os
    if common.is_admin():
        return _packaged_winget()
    alias = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps", "winget.exe")
    return alias if os.environ.get("LOCALAPPDATA") and os.path.exists(alias) else None


def _packaged_winget() -> str | None:
    import os
    try:
        rows = common.powershell_json("Get-AppxPackage -Name Microsoft.DesktopAppInstaller |"
                                      " Select-Object InstallLocation", timeout=60)
    except Exception:
        return None
    pf = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or ""
    store = os.path.join(pf, "WindowsApps")
    for r in rows:
        exe = os.path.join(r.get("InstallLocation") or "", "winget.exe")
        if pf and safety.is_under(exe, store) and os.path.isfile(exe) and not safety.is_reparse(exe):
            return exe
    return None


def winget_available() -> bool:
    return winget_path() is not None


class UnreadableOutput(RuntimeError):
    """winget printed a table Nestsweep can't read (usually a non-English Windows)."""


ENGLISH_COLUMNS = ("Name", "Id", "Version", "Available")


def _parse_winget_table(text: str) -> list[dict]:
    lines = [l.rstrip() for l in text.splitlines()]
    # winget draws a spinner with \r; keep the last frame of each line
    lines = [l.split("\r")[-1] for l in lines]
    for i, l in enumerate(lines):
        if re.match(r"^-{10,}$", l.strip()) and i > 0:
            header = lines[i - 1]
            break
    else:
        return []
    cols = [(m.group(0).strip(), m.start()) for m in re.finditer(r"\S+\s*", header)]
    if not all(c in [n for n, _ in cols] for c in ENGLISH_COLUMNS):
        # Column titles are translated on non-English Windows, and guessing which column is the
        # version could install or skip the wrong thing. Say so instead of showing "no updates".
        raise UnreadableOutput("winget's list couldn't be read on this Windows display language, "
                               "so app updates weren't checked.")
    rows = []
    for l in lines[i + 1:]:
        if not l.strip() or re.match(r"^\d+ (upgrades?|packages?) ", l) or l.startswith(("The following", "No ")):
            continue
        row = {}
        for n, (name, start) in enumerate(cols):
            end = cols[n + 1][1] if n + 1 < len(cols) else None
            row[name] = l[start:end].strip() if len(l) > start else ""
        rows.append(row)
    return rows


def scan_apps(notes: list | None = None) -> list[Product]:
    """Apps winget can upgrade. An app listed more than once (same ID from two sources) is left
    out with a note: which one would be installed can't be pinned down."""
    if not winget_available():
        raise FileNotFoundError("winget (App Installer) is not installed")
    cp = common.run([winget_path(), "upgrade", "--accept-source-agreements",
                     "--disable-interactivity"], timeout=300)
    if cp.returncode != 0:
        # Even with a (partial) table printed, a failed run isn't a trustworthy list.
        raise RuntimeError(f"winget couldn't list updates (exit code {cp.returncode}): "
                           f"{(cp.stdout or cp.stderr).strip()[-300:]}")
    skipped = common.setting_get("su_skipped", {})
    ignored = set(common.setting_get("su_ignored", []))
    out = []
    rows = _parse_winget_table(cp.stdout)
    ids = [r.get("Id", "") for r in rows]
    for dup in sorted({i for i in ids if i and ids.count(i) > 1}):
        if notes is not None:
            notes.append(f"{dup} is offered by more than one source, so it was left out.")
    for r in rows:
        pid, avail = r.get("Id", ""), r.get("Available", "")
        if ids.count(pid) > 1:
            continue
        if not pid or not avail or not _WINGET_ID.match(pid):
            continue          # also drops ARP\\... / MSIX\\... entries winget can't upgrade by id
        if skipped.get(pid) == avail:
            continue
        out.append(Product(pid, r.get("Name", pid), r.get("Version", ""), avail, r.get("Source", ""),
                           ignored=pid in ignored))
    return out


def scan_patches() -> list[Product]:
    """Only updates Windows itself would pick (not optional, not browse-only extras such as
    feature or preview updates), so this list really is missing patches."""
    out = []
    for u in windows_update.search("Software"):
        if u.get("Optional") or u.get("BrowseOnly"):
            continue
        sev = (u.get("Severity") or "").lower() or ("low" if u.get("Optional") else "moderate")
        out.append(Product(f'{u["Id"]}#{int(u.get("Rev") or 0)}', u["Title"], "", "KB" + u["KB"] if u.get("KB") else "",
                           "Windows Update", "windows-patch", sev, int(u.get("Size") or 0)))
    return out


def scan(include_patches: bool = True) -> list[Product]:
    items = scan_apps()
    if include_patches:
        try:
            items += scan_patches()
        except Exception:
            pass
    return items


def update(products: list[Product], progress=None) -> list[Product]:
    apps = [p for p in products if p.category == "application"]
    patches = [p for p in products if p.category == "windows-patch"]
    for n, p in enumerate(apps):
        if progress:
            progress(n, len(products), p.name)
        if not _WINGET_ID.match(p.id):
            p.status = "failed"
            continue
        if not p.available_version or not re.fullmatch(r"[\w.+-]{1,64}", p.available_version):
            p.status = "failed"
            continue
        # The exact version and source the user approved, not whatever is newest by now.
        if not p.source or not re.fullmatch(r"[\w.-]{1,40}", p.source):
            p.status = "failed"                # no source to pin: never let winget pick one
            continue
        cmd = [winget_path(), "upgrade", "--id", p.id, "--exact", "--version", p.available_version,
               "--source", p.source, "--silent", "--disable-interactivity", "--accept-package-agreements",
               "--accept-source-agreements"]
        cp = common.run(cmd, timeout=3600)
        out = cp.stdout.lower()
        if cp.returncode == 0:
            p.status = "need_reboot_to_finish" if "restart" in out else "successfully_updated"
        else:
            p.status = "failed"
        common.journal_add("software_updater", p.id, "update", {"from": p.current_version, "to": p.available_version, "status": p.status})
    if patches:
        if progress:
            progress(len(apps), len(products), "Windows patches")
        pairs = []
        for p in patches:
            uid, _, rev = p.id.partition("#")
            pairs.append((uid, int(rev or 0)))
        results = {f'{r["Id"]}#{r["Rev"]}': r for r in windows_update.install(pairs)}
        for p in patches:
            r = results.get(p.id)
            if not r or not r.get("Found"):
                p.status = "failed"            # no longer offered in that exact revision
                continue
            p.status = windows_update.RESULT.get(r["ResultCode"], "failed")
            if r.get("RebootRequired") and p.status in ("successfully_updated", "succeeded_with_errors"):
                p.status = "need_reboot_to_finish"
            common.journal_add("software_updater", p.id, "update", {"status": p.status, "hresult": r.get("HResult")})
    return products


def skip_update(pid: str, version: str) -> None:
    s = common.setting_get("su_skipped", {})
    s[pid] = version
    common.setting_set("su_skipped", s)


def set_ignored(pid: str, on: bool) -> None:
    s = set(common.setting_get("su_ignored", []))
    s.add(pid) if on else s.discard(pid)
    common.setting_set("su_ignored", sorted(s))
