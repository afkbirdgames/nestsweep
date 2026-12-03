"""Shared helpers: registry access, elevation, PowerShell, system tools and the state journal.

Every change Nestsweep makes is written to one SQLite journal so it can be reverted,
and registry keys are exported to .reg files before they are deleted.
"""
from __future__ import annotations

import ctypes
import json
import os
import sqlite3
import subprocess
import sys
import time
import winreg
from contextlib import contextmanager
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)          # True inside the PyInstaller-built Nestsweep.exe

APP_NAME = "Nestsweep"
_LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home())
APP_DIR = _LOCAL / APP_NAME
APP_DIR.mkdir(parents=True, exist_ok=True)
BACKUP_DIR = APP_DIR / "backups"
BACKUP_DIR.mkdir(exist_ok=True)
DB_PATH = APP_DIR / "state.db"

CREATE_NO_WINDOW = 0x08000000
SYSTEM32 = os.path.join(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows", "System32")


def sys32(tool: str) -> str:
    """Full path to a Windows tool. Never rely on PATH or the current folder: when elevated,
    a planted reg.exe / sc.exe next to the downloaded exe would otherwise run as admin."""
    if tool == "powershell":
        return os.path.join(SYSTEM32, "WindowsPowerShell", "v1.0", "powershell.exe")
    return os.path.join(SYSTEM32, tool if tool.endswith(".exe") else tool + ".exe")

HIVES = {
    "HKLM": winreg.HKEY_LOCAL_MACHINE,
    "HKCU": winreg.HKEY_CURRENT_USER,
    "HKU": winreg.HKEY_USERS,
    "HKCR": winreg.HKEY_CLASSES_ROOT,
}
HIVE_NAMES = {v: k for k, v in HIVES.items()}


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (OSError, AttributeError):
        return False


def elevated_as_other_user() -> bool:
    """True when this process runs as a different account from the person signed in to this
    session (UAC asked for another administrator's password). Per-user changes would then land
    in that administrator's profile, not the signed-in user's."""
    try:
        from ctypes import wintypes
        buf, n = ctypes.c_wchar_p(), wintypes.DWORD()
        wts = ctypes.windll.wtsapi32
        if not wts.WTSQuerySessionInformationW(None, wintypes.DWORD(0xFFFFFFFF), 5, ctypes.byref(buf), ctypes.byref(n)):
            return False                       # WTSUserName = 5, WTS_CURRENT_SESSION = -1
        session_user = buf.value or ""
        wts.WTSFreeMemory(buf)
        me = ctypes.create_unicode_buffer(257)
        size = wintypes.DWORD(257)
        if not ctypes.windll.advapi32.GetUserNameW(me, ctypes.byref(size)):
            return False
        return bool(session_user) and session_user.lower() != me.value.lower()
    except (OSError, AttributeError):
        return False


# ---------------------------------------------------------------- processes

def process_created(pid: int):
    """A process's creation time (FILETIME), which with its id identifies it even after ids are
    reused. None if it can't be read."""
    try:
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        h = k.OpenProcess(0x1000, False, int(pid))            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            t = [wintypes.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return None
            return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
        finally:
            k.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        return None


def process_state(pid, created) -> str:
    """"alive" (that exact process: id and creation time), "gone" (it has certainly exited or the id
    now belongs to another process), or "unknown" (it couldn't be established either way). Callers
    that would act destructively on "gone" must treat "unknown" as possibly alive."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return "unknown"
    if pid <= 0:
        return "unknown"
    try:
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = ctypes.c_void_p
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        h = k.OpenProcess(0x1000, False, pid)             # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            # ERROR_INVALID_PARAMETER: no process has this id at all. Anything else: can't tell.
            return "gone" if ctypes.get_last_error() == 87 else "unknown"
        try:
            code = wintypes.DWORD()
            if not k.GetExitCodeProcess(h, ctypes.byref(code)):
                return "unknown"
            if code.value != 259:                         # not STILL_ACTIVE: it has exited
                return "gone"
        finally:
            k.CloseHandle(h)
        if created is None:
            return "unknown"                              # running, but which process is it?
        now = process_created(pid)
        if now is None:
            return "unknown"
        return "alive" if now == created else "gone"
    except (OSError, AttributeError, ValueError):
        return "unknown"


def process_alive(pid, created) -> bool:
    """Conservative: True unless that exact process has certainly gone."""
    return process_state(pid, created) != "gone"


# ---------------------------------------------------------------- one copy at a time

_INSTANCE = None
_INSTANCE_NAME = "Local\\Nestsweep.SingleInstance"


LOCK_ENV = "NESTSWEEP_INSTANCE_LOCK"


def instance_lock_handle():
    return _INSTANCE


def _adopt_inherited_lock() -> bool:
    """A copy started by Nestsweep's own updater inherits the lock handle (named in LOCK_ENV)."""
    global _INSTANCE
    raw = os.environ.pop(LOCK_ENV, None)
    if not raw or not raw.isdigit():
        return False
    try:
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetHandleInformation.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        flags = wintypes.DWORD()
        if not k.GetHandleInformation(ctypes.c_void_p(int(raw)), ctypes.byref(flags)):
            return False
        os.set_handle_inheritable(int(raw), False)
    except (OSError, AttributeError, ValueError):
        return False
    _INSTANCE = int(raw)
    return True


def acquire_instance_lock(wait: float = 20.0) -> bool:
    """Only one Nestsweep runs per session, so two copies can't change the same service, task or
    file, or update the exe, at the same time. Waits up to `wait` seconds (a copy restarting as
    administrator, or after an update, briefly overlaps the old one)."""
    global _INSTANCE
    if _INSTANCE is not None or _adopt_inherited_lock():
        return True
    k = _kernel32()
    deadline = time.time() + wait
    while True:
        h = k.CreateMutexW(None, False, _INSTANCE_NAME)
        err = ctypes.get_last_error()
        if h and err != 183:                   # ERROR_ALREADY_EXISTS
            _INSTANCE = h
            return True
        if h:
            k.CloseHandle(h)
        if time.time() >= deadline:          # NULL with access denied: another account's copy holds it
            return False
        time.sleep(0.25)


def release_instance_lock() -> None:
    global _INSTANCE
    if _INSTANCE is not None:
        try:
            _kernel32().CloseHandle(_INSTANCE)
        except (OSError, AttributeError):
            pass
        _INSTANCE = None


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    return k


def relaunch_as_admin(extra_args: list[str] | None = None) -> bool:
    """Re-run the current command line elevated (UAC prompt). Returns True if launched.

    From source, sys.executable is python.exe and argv[0] is the script/module, so argv is
    passed through whole. In the built exe, sys.executable *is* Nestsweep.exe, so argv[0] is dropped.
    """
    args = list(sys.argv[1:] if FROZEN else sys.argv) + list(extra_args or [])
    if not FROZEN and sys.argv and sys.argv[0].endswith("__main__.py"):
        args = ["-m", "nestsweep", *sys.argv[1:], *(extra_args or [])]
    params = subprocess.list2cmdline(args)
    # The elevated copy must extract its own files, not reuse this process's (PyInstaller 6.10+).
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)
    finally:
        os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
    return rc > 32


def run(cmd: list[str], timeout: int = 600, check: bool = False, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run a command (argument list, never a shell string). System tools resolve to System32."""
    if isinstance(cmd, str):
        raise TypeError("pass an argument list, not a command string")
    cmd = list(cmd)
    if not os.path.isabs(cmd[0]) and cmd[0].lower().removesuffix(".exe") in _SYSTEM_TOOLS:
        cmd[0] = sys32(cmd[0].lower().removesuffix(".exe"))
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update({k: str(v) for k, v in env.items()})
    return subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=CREATE_NO_WINDOW, check=check, env=full_env,
    )


_SYSTEM_TOOLS = {"powershell", "reg", "sc", "pnputil", "ipconfig", "tasklist", "icacls", "schtasks", "taskkill"}


def powershell(script: str, timeout: int = 600, args: dict | None = None, strict: bool = False) -> str:
    """Run a PowerShell snippet and return stdout. Raises RuntimeError on failure.

    Never format untrusted values (task names, package names, IDs) into `script`. Pass them in
    `args` instead: each becomes an environment variable the script reads as `$env:NS_<KEY>`,
    so the value is data and can't be parsed as code. `strict` makes any error fatal.
    """
    prefix = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    if strict:
        prefix += "$ErrorActionPreference='Stop';"
    env = {f"NS_{k.upper()}": v for k, v in (args or {}).items()}
    cp = run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
              "-Command", prefix + script], timeout=timeout, env=env)
    if cp.returncode != 0:
        raise RuntimeError(cp.stderr.strip() or f"PowerShell exited {cp.returncode}")
    return cp.stdout


def powershell_json(script: str, timeout: int = 600, args: dict | None = None) -> list[dict]:
    out = powershell(f"$r = & {{ {script} }}; if ($r) {{ $r | ConvertTo-Json -Depth 4 -Compress }}", timeout, args)
    out = out.strip()
    if not out:
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


# ---------------------------------------------------------------- registry

def split_key(path: str) -> tuple[int, str]:
    hive, _, sub = path.partition("\\")
    return HIVES[hive.upper()], sub


def reg_values(root: int, sub: str, view: int = 0) -> dict[str, tuple[object, int]]:
    out: dict[str, tuple[object, int]] = {}
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as k:
            i = 0
            while True:
                try:
                    name, val, typ = winreg.EnumValue(k, i)
                except OSError:
                    break
                out[name] = (val, typ)
                i += 1
    except OSError:
        pass
    return out


def reg_subkeys(root: int, sub: str, view: int = 0) -> list[str]:
    keys = []
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as k:
            i = 0
            while True:
                try:
                    keys.append(winreg.EnumKey(k, i))
                except OSError:
                    break
                i += 1
    except OSError:
        pass
    return keys


def reg_get(root: int, sub: str, name: str, default=None, view: int = 0):
    try:
        with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return default


def reg_key_exists(root: int, sub: str, view: int = 0) -> bool:
    try:
        winreg.CloseKey(winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view))
        return True
    except OSError:
        return False


def reg_key_state(root: int, sub: str, view: int = 0) -> str:
    """"present", "absent" or "unknown" (access denied or any other error). Use this where
    "absent" leads to something destructive, so an unreadable key is never taken as gone."""
    try:
        winreg.CloseKey(winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view))
        return "present"
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unknown"


def reg_export(path: str, tag: str, view: int = 0) -> Path | None:
    """Export a key to a unique .reg file before it is modified. Returns None if the export
    failed, and callers must then leave the key alone."""
    import re
    import uuid
    safe_tag = re.sub(r"[^\w.-]+", "_", tag)[-60:]
    dest = BACKUP_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}_{safe_tag}.reg"
    cmd = ["reg", "export", path, str(dest), "/y"]
    if view & winreg.KEY_WOW64_32KEY:
        cmd.append("/reg:32")
    elif view & winreg.KEY_WOW64_64KEY:
        cmd.append("/reg:64")
    cp = run(cmd, timeout=60)
    return dest if cp.returncode == 0 and dest.is_file() and dest.stat().st_size > 0 else None


def reg_delete_tree(root: int, sub: str, view: int = 0) -> None:
    for child in reg_subkeys(root, sub, view):
        reg_delete_tree(root, sub + "\\" + child, view)
    winreg.DeleteKeyEx(root, sub, view, 0)


# ---------------------------------------------------------------- journal

SCHEMA = """
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    feature TEXT NOT NULL,
    subject TEXT NOT NULL,
    action TEXT NOT NULL,
    data TEXT NOT NULL,
    time TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    reverted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA synchronous=FULL")     # a committed recovery record survives a power cut
    con.executescript(SCHEMA)
    try:
        yield con
        con.commit()
    finally:
        con.close()


def journal_add(feature: str, subject: str, action: str, data: dict) -> int:
    """Committed to disk before this returns (a write-ahead record for changes made after it)."""
    with db() as c:
        cur = c.execute("INSERT INTO journal (feature, subject, action, data) VALUES (?,?,?,?)",
                        (feature, subject, action, json.dumps(data)))
        return cur.lastrowid


def journal_note(row_id: int, extra: dict) -> None:
    """Merge extra facts into an existing row's data (e.g. how many parts were actually changed)."""
    with db() as c:
        r = c.execute("SELECT data FROM journal WHERE id=?", (row_id,)).fetchone()
        if r:
            d = json.loads(r["data"])
            d.update(extra)
            c.execute("UPDATE journal SET data=? WHERE id=?", (json.dumps(d), row_id))


def journal_open(feature: str, subject: str | None = None) -> list[sqlite3.Row]:
    q = "SELECT * FROM journal WHERE feature=? AND reverted=0"
    args: list = [feature]
    if subject is not None:
        q += " AND subject=?"
        args.append(subject)
    with db() as c:
        return c.execute(q + " ORDER BY id DESC", args).fetchall()


def journal_mark_reverted(row_id: int) -> None:
    with db() as c:
        c.execute("UPDATE journal SET reverted=1 WHERE id=?", (row_id,))


def setting_get(key: str, default=None):
    with db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def setting_set(key: str, value) -> None:
    with db() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))


def file_company(path: str) -> str:
    """CompanyName from a PE's version resource (used to skip Microsoft components)."""
    ver = ctypes.windll.version
    size = ver.GetFileVersionInfoSizeW(path, None)
    if not size:
        return ""
    buf = ctypes.create_string_buffer(size)
    if not ver.GetFileVersionInfoW(path, 0, size, buf):
        return ""
    ptr, n = ctypes.c_void_p(), ctypes.c_uint()
    if not ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(ptr), ctypes.byref(n)) or n.value < 4:
        return ""
    lang, cp = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_ushort * 2)).contents
    sub = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\CompanyName"
    if ver.VerQueryValueW(buf, sub, ctypes.byref(ptr), ctypes.byref(n)) and n.value:
        return ctypes.wstring_at(ptr).strip()
    return ""


def indirect_string(s: str) -> str:
    """Resolve '@shell32.dll,-8506' style resource strings."""
    if not s.startswith("@"):
        return s
    buf = ctypes.create_unicode_buffer(512)
    if ctypes.windll.shlwapi.SHLoadIndirectString(s, buf, 512, None) == 0:
        return buf.value
    return s


def exe_from_command(cmd: str) -> str:
    """Best-effort executable path from a command line / ImagePath."""
    path = _exe_from_command(cmd)
    if path and not os.path.isabs(path):
        import shutil
        path = shutil.which(path) or path
    return path


def _exe_from_command(cmd: str) -> str:
    cmd = os.path.expandvars(cmd.strip())
    if cmd.startswith('"'):
        return cmd[1:].split('"', 1)[0]
    low = cmd.lower()
    for ext in (".exe", ".dll", ".sys", ".bat", ".cmd", ".com"):
        i = low.find(ext)
        if i != -1:
            path = cmd[: i + len(ext)]
            if path.lower().startswith("\\systemroot\\"):
                path = os.environ["WINDIR"] + path[11:]
            elif path.startswith("\\??\\"):
                path = path[4:]
            return path
    return cmd.split(" ", 1)[0]


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)
