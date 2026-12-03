"""Cleanup: rule-driven junk and privacy cleaning.

Rules live in rules.ini (a winapp2-style format):
  [Rule Name]
  ID=windows.tempfiles          stable identifier the UI selects by
  Default=True                  pre-checked in the UI
  Tags=...                      grouping
  Detect=HKCU\\...  DetectFile=%path%  DetectOS=6.0   rule only shown if present
  FileKeyN=<folder>|<mask;mask>[|RECURSE|REMOVESELF]
  RegKeyN=<HIVE\\key>[|<value>]
  ExcludeKeyN=FILE|<path>   or   PATH|<folder>[|<mask>]
  ActionN=CleanClipboard | CleanDNSCache | RemoveEmptyDirectories|<folder>
                                (emptying the Recycle Bin is never a rule: it is its own operation,
                                 empty_recycle_bin, with its own confirmation)
  ActiveProcesses=a.exe,b.exe   app must be closed first
  MinAgeHours=48                skip files created or changed more recently
  [Rule Vars]  NAME=path,path    referenced as <NAME> inside paths

Safety: folders are walked without following junctions or symlinks, a rule whose path uses
an unset environment variable is skipped, recursive rules refuse dangerous base folders (see
safety.cleanup_base_ok), and every item is deleted through a handle whose real location is
checked first (safety.delete_inside) while its rule folder is held open (safety.PinnedFolder), so a
folder swapped for a junction mid-clean can't redirect it.

The approved plan is the limit: analyse() records each item's identity (safety.file_identity), the
user approves that list, and clean() deletes only those objects, each checked again right before
it is deleted. A file that was replaced, changed or created after the scan is left alone; nothing
is re-scanned between the confirmation and the deletion.
"""
from __future__ import annotations

import configparser
import ctypes
import fnmatch
import glob
import os
import re
import time
import winreg
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

from . import common, safety

RULES_FILE = Path(__file__).with_name("rules.ini")


@dataclass
class Rule:
    name: str
    id: str
    default: bool
    tags: list[str]
    file_keys: list[tuple[str, list[str], set[str]]] = field(default_factory=list)
    reg_keys: list[tuple[str, str | None]] = field(default_factory=list)
    exclude: list[tuple[str, str, str | None]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    detect: list[str] = field(default_factory=list)
    detect_file: list[str] = field(default_factory=list)
    detect_os: str | None = None
    active_processes: list[str] = field(default_factory=list)
    warning: str | None = None
    min_age_hours: float = 0     # skip files changed more recently (files still in use, unsaved work)


@dataclass
class Finding:
    rule_id: str
    kind: str          # file | dir | reg | action
    target: str
    size: int = 0
    base: str = ""     # the rule folder this file/dir was found under
    base_id: str = ""  # that folder's real location when it was scanned (safety.folder_id)
    ident: tuple | None = None   # what the file/dir was when scanned (safety.file_identity)


# ------------------------------------------------------------- variables

def _known_folder(fid: str) -> str:
    guid = ctypes.c_byte * 16
    buf = ctypes.c_wchar_p()
    g = guid.from_buffer_copy(__import__("uuid").UUID(fid).bytes_le)
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(buf)) == 0:
        path = buf.value
        ctypes.windll.ole32.CoTaskMemFree(buf)
        return path
    return ""


def _env_join(var: str, *rest: str) -> str:
    base = os.environ.get(var, "")
    return os.path.join(base, *rest) if base else ""


_SPECIAL = {
    "systemdirectory": lambda: _env_join("WINDIR", "System32"),
    "commonappdata": lambda: os.environ.get("PROGRAMDATA", ""),
    "locallowappdata": lambda: _known_folder("A520A1A4-1780-4FF6-BD18-167343C5AF16"),
    "recent": lambda: _env_join("APPDATA", r"Microsoft\Windows\Recent"),
    "documents": lambda: _known_folder("FDD39AD0-238F-46AF-ADB4-6C85480369C7"),
    "mydocuments": lambda: _known_folder("FDD39AD0-238F-46AF-ADB4-6C85480369C7"),
    "desktop": lambda: _known_folder("B4BFCC3A-DB2C-424C-B029-7FE99A87C641"),
    "startmenu": lambda: _env_join("APPDATA", r"Microsoft\Windows\Start Menu"),
    "commonstartmenu": lambda: _env_join("PROGRAMDATA", r"Microsoft\Windows\Start Menu"),
}


def expand(path: str) -> str:
    """Expand %VARS%. Returns "" if any variable is unset or empty, so a rule can never fall
    back to a different folder (an empty %WinDir% must not turn "\\Temp" into "C:\\Temp")."""
    missing = False

    def sub(m: re.Match) -> str:
        nonlocal missing
        name = m.group(1)
        f = _SPECIAL.get(name.lower())
        val = f() if f else os.environ.get(name, "")
        if not val:
            missing = True
        return val
    out = re.sub(r"%([A-Za-z_()0-9]+)%", sub, path)
    return "" if missing or "%" in out or "<" in out else out


def _expand_vars(value: str, rule_vars: dict[str, list[str]]) -> list[str]:
    """`<NAME>\\sub` -> one entry per path in [Rule Vars] NAME."""
    m = re.match(r"<([A-Z_]+)>(.*)", value)
    if not m or m.group(1) not in rule_vars:
        return [value]
    return [p + m.group(2) for p in rule_vars[m.group(1)]]


def _glob_dirs(folder: str) -> list[str]:
    """Folder paths may contain wildcards (e.g. `User Data\\*`)."""
    folder = expand(folder)
    if not folder or not os.path.isabs(folder):
        return []
    if any(c in folder for c in "*?"):
        found = glob.glob(folder)
        # the fixed part of the path, before the first wildcard
        static = os.path.dirname(folder[:min(i for i in (folder.find("*"), folder.find("?")) if i >= 0)])
    else:
        found, static = [folder], folder

    def plain(p: str) -> bool:
        """No junction/symlink anywhere between the fixed prefix and the matched folder."""
        cur = p
        while len(cur) > len(static):
            if safety.is_reparse(cur):
                return False
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        return not safety.is_reparse(p)
    return [p for p in found if os.path.isdir(p) and plain(p)]


def _temp_base_ok(spec: str, base: str) -> bool:
    """A rule built on %TEMP%/%TMP% only runs when that variable is Windows' own per-user temp
    folder (%LOCALAPPDATA%\\Temp, or its numbered Remote Desktop session subfolder). A custom
    TEMP (D:\\Work, Documents\\Project\\Temp, C:\\Temp) is never emptied in bulk: it may hold
    the user's own files, and leaving some junk behind is fine."""
    if not spec.upper().startswith(("%TEMP%", "%TMP%")):
        return True
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return False
    default = safety.norm(os.path.join(local, "Temp"))
    b = safety.norm(base)
    return bool(default) and (b == default or bool(re.fullmatch(re.escape(default) + r"\\\d{1,3}", b)))


# ------------------------------------------------------------- parsing

def load_rules(path: Path | None = None) -> list[Rule]:
    """Raises if the rules file is missing, unreadable or holds no rules: an empty list would look
    like a working Cleanup page and let a broken build acknowledge an update."""
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    if not cp.read(path or RULES_FILE, encoding="utf-8-sig"):
        raise FileNotFoundError(f"the cleaning rules ({(path or RULES_FILE).name}) are missing from this copy")
    if not [sec for sec in cp.sections() if sec != "Rule Vars"]:
        raise ValueError("the cleaning rules file holds no rules")
    rule_vars = {}
    if cp.has_section("Rule Vars"):
        rule_vars = {k: [p.strip() for p in v.split(",")] for k, v in cp.items("Rule Vars")}

    rules = []
    for sec in cp.sections():
        if sec == "Rule Vars":
            continue
        items = dict(cp.items(sec))
        r = Rule(
            name=sec,
            id=items.get("ID", sec.lower().replace(" ", "_")),
            default=items.get("Default", "False").lower() == "true",
            tags=[t for t in items.get("Tags", "").split(",") if t],
            detect_os=items.get("DetectOS"),
            warning=items.get("Warning"),
            min_age_hours=float(items.get("MinAgeHours", 0) or 0),
        )
        for k, v in sorted(items.items(), key=lambda kv: _keynum(kv[0])):
            base = re.sub(r"\d+$", "", k).lower()
            if base == "filekey":
                parts = v.split("|")
                masks = parts[1].split(";") if len(parts) > 1 else ["*"]
                flags = {p.strip().upper() for p in parts[2:]}
                for folder in _expand_vars(parts[0], rule_vars):
                    r.file_keys.append((folder, masks, flags))
            elif base == "regkey":
                key, _, val = v.partition("|")
                r.reg_keys.append((key, val or None))
            elif base == "excludekey":
                parts = v.split("|")
                r.exclude.append((parts[0].upper(), expand(parts[1]), parts[2] if len(parts) > 2 else None))
            elif base == "action":
                r.actions.append(v)
            elif base == "detect":
                r.detect.append(v)
            elif base == "detectfile":
                r.detect_file.extend(_expand_vars(v, rule_vars))
            elif base == "activeprocesses":
                r.active_processes = [p.strip().lower() for p in v.split(",") if p.strip()]
        rules.append(r)
    return rules


def _keynum(k: str) -> tuple[str, int]:
    m = re.match(r"(.*?)(\d+)$", k)
    return (m.group(1), int(m.group(2))) if m else (k, 0)


def is_applicable(r: Rule) -> bool:
    if r.detect_os:
        ver = tuple(int(x) for x in r.detect_os.split("|")[0].split(".") if x)
        win = __import__("sys").getwindowsversion()
        if (win.major, win.minor) < ver:
            return False
    if not r.detect and not r.detect_file:
        return True
    for d in r.detect:
        try:
            root, sub = common.split_key(d)
            if common.reg_key_exists(root, sub):
                return True
        except KeyError:
            pass
    return any(_glob_dirs(p) or os.path.exists(expand(p)) for p in r.detect_file)


# ------------------------------------------------------------- scanning

def _excluded(path: str, r: Rule) -> bool:
    lp = path.lower()
    for kind, target, mask in r.exclude:
        t = target.lower()
        if kind == "FILE" and fnmatch.fnmatch(lp, t):
            return True
        if kind == "PATH" and lp.startswith(t.rstrip("\\") + "\\"):
            if mask is None or fnmatch.fnmatch(os.path.basename(lp), mask.lower()):
                return True
    return False


def _broad(masks: list[str], flags: set[str]) -> bool:
    return bool(flags & {"RECURSE", "REMOVESELF"}) or any(m.strip() in ("*", "*.*") for m in masks)


def _scan_file_key(r: Rule, folder: str, masks: list[str], flags: set[str], out: list[Finding]) -> None:
    recurse = bool(flags & {"RECURSE", "REMOVESELF"})
    newest = time.time() - r.min_age_hours * 3600
    for base in _glob_dirs(folder):
        if safety.is_drive_root(base) or not _temp_base_ok(folder, base) or \
                (_broad(masks, flags) and not safety.cleanup_base_ok(base)):
            continue
        try:
            base_id = safety.folder_id(base)   # checked again when cleaning (see clean)
        except OSError:
            continue
        dirs_seen = []
        for root, dirs, files in safety.walk(base, recurse):
            dirs_seen.append(root)
            for f in files:
                if any(fnmatch.fnmatch(f.lower(), m.lower()) for m in masks):
                    p = os.path.join(root, f)
                    if _excluded(p, r):
                        continue
                    try:
                        st = os.stat(p)
                        if r.min_age_hours and max(st.st_mtime, st.st_ctime) > newest:
                            continue
                        ident = safety.file_identity(p)
                    except OSError:
                        continue                  # can't be identified, so it can't be in the plan
                    out.append(Finding(r.id, "file", p, ident[2], base, base_id, ident))
        if "REMOVESELF" in flags and not safety.is_protected_dir(base):
            dirs = dirs_seen                  # deepest first so empty parents go after their children
        elif recurse:
            dirs = dirs_seen[1:]
        else:
            dirs = []
        for d in sorted(dirs, key=len, reverse=True):
            try:
                ident = safety.file_identity(d, is_dir=True)
            except OSError:
                continue
            out.append(Finding(r.id, "dir", d, 0, base, base_id, ident))


def _value_digest(data) -> str:
    import hashlib
    return hashlib.sha256(repr(data).encode("utf-8", "replace")).hexdigest()


def _read_key(root: int, path: str):
    """(value name -> (data, type), subkey names) of one key, read on one handle. Raises on any
    error, so an unreadable key is never mistaken for an empty one."""
    vals, subs = {}, []
    with winreg.OpenKey(root, path, 0, winreg.KEY_READ) as k:
        nsub, nval, _ = winreg.QueryInfoKey(k)
        for i in range(nval):
            name, data, typ = winreg.EnumValue(k, i)
            vals[name] = (data, typ)
        for i in range(nsub):
            subs.append(winreg.EnumKey(k, i))
    return vals, sorted(subs)


def reg_snapshot(root: int, sub: str, value: str | None = None, depth: int = 0) -> list:
    """Exactly what the user approves deleting, in one read: every subkey (relative path, deepest
    first) with each value name *and a digest of its content*. Cleaning compares each value right
    before deleting it and removes only keys left empty, so a value rewritten or added after the
    analysis survives, and so does its key."""
    if depth > 32:
        raise OSError("registry key is nested too deeply")
    vals, subs = _read_key(root, sub)
    if value is not None:
        if value not in vals:
            raise FileNotFoundError(value)
        return [["", [[value, _value_digest(vals[value])]]]]
    out = []
    for child in subs:
        out += [[child + ("\\" + rel if rel else ""), names]
                for rel, names in reg_snapshot(root, sub + "\\" + child, None, depth + 1)]
    out.append(["", sorted([n, _value_digest(v)] for n, v in vals.items())])
    return out


def reg_fingerprint(snapshot) -> str:
    import hashlib
    return hashlib.sha256(repr(snapshot).encode("utf-8", "replace")).hexdigest()


def _delete_snapshot(root: int, sub: str, snapshot, whole_keys: bool = True) -> int:
    """Delete the approved values whose content is still exactly what was approved, then (with
    whole_keys) each approved key only if nothing at all is left in it. Returns how many approved
    values were left alone because they changed."""
    kept = 0
    for rel, names in snapshot:                       # deepest first
        path = sub + ("\\" + rel if rel else "")
        try:
            with winreg.OpenKey(root, path, 0, winreg.KEY_SET_VALUE | winreg.KEY_READ) as k:
                for name, digest in names:
                    try:
                        data, typ = winreg.QueryValueEx(k, name)
                    except FileNotFoundError:
                        continue
                    if _value_digest((data, typ)) != digest:
                        kept += 1                     # rewritten since it was approved: keep it
                        continue
                    winreg.DeleteValue(k, name)
        except FileNotFoundError:
            continue
        if not whole_keys:
            continue
        try:
            vals, subs = _read_key(root, path)
        except OSError:
            continue                                  # can't tell it's empty: keep it
        if not vals and not subs:
            try:
                winreg.DeleteKey(root, path)          # fails if a subkey appeared meanwhile: then it stays
            except OSError:
                pass
    return kept


def _scan_reg_key(r: Rule, key: str, value: str | None, out: list[Finding]) -> None:
    try:
        root, sub = common.split_key(key)
    except KeyError:
        return
    if not common.reg_key_exists(root, sub):
        return
    try:
        snap = reg_snapshot(root, sub, value)
    except OSError:
        return
    target = key if value is None else f"{key}|{value}"
    out.append(Finding(r.id, "reg", target, ident=("reg", reg_fingerprint(snap), snap)))


def recycle_bin_info() -> dict:
    """{"items": n, "bytes": n} across every drive's Recycle Bin."""
    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]
    info = SHQUERYRBINFO(ctypes.sizeof(SHQUERYRBINFO))
    hr = ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
    if hr & 0xFFFFFFFF:
        raise OSError(f"Windows couldn't read the Recycle Bin (0x{hr & 0xFFFFFFFF:08X})")
    return {"items": int(info.i64NumItems), "bytes": int(info.i64Size)}


def empty_recycle_bin(approved_items: int, approved_bytes: int) -> dict:
    """Permanently empty the Recycle Bin, but only if it still holds exactly what the user saw
    when they approved it. Raises if it changed or if Windows reports a failure."""
    now = recycle_bin_info()
    if now["items"] == 0:
        return {"items": 0, "bytes": 0}
    if (now["items"], now["bytes"]) != (approved_items, approved_bytes):
        raise ChangedError("The Recycle Bin changed since you looked at it, so it wasn't emptied. Check it again.")
    SHERB_NOCONFIRMATION, SHERB_NOPROGRESSUI, SHERB_NOSOUND = 1, 2, 4
    hr = ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND)
    if hr & 0xFFFFFFFF:
        raise OSError(f"Windows couldn't empty the Recycle Bin (0x{hr & 0xFFFFFFFF:08X})")
    common.journal_add("custom_clean", "recyclebin", "empty", now)
    return now


class ChangedError(RuntimeError):
    """What the user approved no longer matches what is there."""


def analyse(rule_ids: list[str] | None = None, progress=None) -> list[Finding]:
    rules = [r for r in load_rules() if (rule_ids is None and r.default) or (rule_ids and r.id in rule_ids)]
    out: list[Finding] = []
    for i, r in enumerate(rules):
        if progress:
            progress(i, len(rules), r.name)
        if not is_applicable(r):
            continue
        for folder, masks, flags in r.file_keys:
            _scan_file_key(r, folder, masks, flags, out)
        for key, value in r.reg_keys:
            _scan_reg_key(r, key, value, out)
        for a in r.actions:
            if a.split("|")[0] in ACTIONS:
                out.append(Finding(r.id, "action", a, 0))
    return out


def running_blockers(rule_ids: list[str]) -> dict[str, list[str]]:
    """Rules whose ActiveProcesses are running (UI asks the user to close them)."""
    cp = common.run(["tasklist", "/fo", "csv", "/nh"])
    running = {line.split('","')[0].strip('"').lower() for line in cp.stdout.splitlines() if line}
    out = {}
    for r in load_rules():
        if r.id in rule_ids:
            hits = [p for p in r.active_processes if p in running]
            if hits:
                out[r.id] = hits
    return out


# ------------------------------------------------------------- cleaning

ACTIONS = ("CleanClipboard", "CleanDNSCache", "RemoveEmptyDirectories")


def _run_action(action: str) -> None:
    """Raises OSError when the action didn't happen, so it is never counted as done."""
    name, _, arg = action.partition("|")
    if name == "CleanClipboard":
        u = ctypes.windll.user32
        if not u.OpenClipboard(None):
            raise OSError("the clipboard is in use by another program")
        try:
            if not u.EmptyClipboard():
                raise OSError("Windows couldn't clear the clipboard")
        finally:
            u.CloseClipboard()
    elif name == "CleanDNSCache":
        cp = common.run(["ipconfig", "/flushdns"])
        if cp.returncode != 0:
            raise OSError((cp.stdout or cp.stderr).strip() or f"ipconfig exited {cp.returncode}")
    elif name == "RemoveEmptyDirectories":
        for root_dir in arg.split("|"):
            top = expand(root_dir)
            if not top or not safety.cleanup_base_ok(top) or safety.is_reparse(top):
                continue
            try:
                pin = safety.PinnedFolder(top, safety.folder_id(top))
            except OSError:
                continue
            with pin:
                for d, _, _ in sorted(safety.walk(top), key=lambda t: len(t[0]), reverse=True):
                    if d != top:
                        try:
                            safety.delete_inside(d, pin.id, is_dir=True)   # only succeeds when empty
                        except OSError:
                            pass
    else:
        raise NotImplementedError(name)


def clean(findings: list[Finding], progress=None) -> dict:
    """Delete exactly these findings (an approved plan from analyse), nothing else."""
    stats = {"files": 0, "bytes": 0, "errors": 0, "skipped_in_use": 0, "changed": 0}
    backed_up = set()
    for key in {f.target.split("|")[0] for f in findings if f.kind == "reg"}:
        if common.reg_export(key, "cleanup_" + key):
            backed_up.add(key)
    pins = _Pins()                    # the rule folder being cleaned is held open meanwhile
    try:
        for i, f in enumerate(findings):
            if progress and i % 50 == 0:
                progress(i, len(findings), f.target)
            try:
                if f.kind in ("file", "dir"):
                    _delete_item(f, pins, stats)
                elif f.kind == "reg":
                    if f.target.split("|")[0] not in backed_up:
                        stats["errors"] += 1          # never delete a key we couldn't back up
                        continue
                    key, _, value = f.target.partition("|")
                    root, sub = common.split_key(key)
                    try:
                        same = bool(f.ident) and f.ident[0] == "reg" and len(f.ident) > 2 and \
                            f.ident[1] == reg_fingerprint(reg_snapshot(root, sub, value or None))
                    except OSError:
                        same = False
                    if not same:
                        stats["changed"] += 1           # gained or changed entries since the analysis
                        continue
                    # Only what was approved, each value compared again right before it goes.
                    if _delete_snapshot(root, sub, f.ident[2], whole_keys=not value):
                        stats["changed"] += 1
                elif f.kind == "action":
                    pins.release()            # our hold on a folder mustn't block the action
                    _run_action(f.target)
                    stats["bytes"] += f.size
            except safety.ChangedSinceScan:
                stats["changed"] += 1
            except PermissionError:
                stats["skipped_in_use"] += 1
            except OSError:
                stats["errors"] += 1
            except NotImplementedError:
                stats["errors"] += 1
    finally:
        pins.release()
    common.journal_add("custom_clean", "run", "clean", stats)
    return stats


class _Pins:
    """Holds one rule folder open at a time (findings come grouped by folder), and remembers
    folders that couldn't be pinned so nothing in them is tried again."""
    def __init__(self):
        self.id, self.pin, self.failed = None, None, set()

    def hold(self, path: str, base_id: str) -> None:
        if base_id in self.failed:
            raise OSError(f"{path} isn't the folder that was scanned, so nothing in it was deleted")
        if self.id == base_id:
            return
        self.release()
        try:
            self.pin = safety.PinnedFolder(path, base_id)
        except PermissionError:
            # Another program has the folder open in a way that stops us holding it. Carry on
            # without the hold: every item is still checked against the scanned location.
            self.pin = None
        except OSError:
            self.failed.add(base_id)
            raise
        self.id = base_id

    def release(self) -> None:
        if self.pin:
            self.pin.close()
        self.id, self.pin = None, None


def _delete_item(f: Finding, pins: _Pins, stats: dict) -> None:
    """Delete one scanned file or folder through safety.delete_inside, with its rule folder pinned
    (checked to be the folder that was scanned, then held open so it can't be swapped)."""
    if not _still_safe(f) or not f.base_id or not f.ident:
        raise OSError(f"{f.target} failed the safety re-check")
    is_dir = f.kind == "dir"
    if is_dir and safety.norm(f.target) == safety.norm(f.base):
        pins.release()                        # REMOVESELF: the rule folder itself; let go of it first
        safety.delete_inside(f.target, f.base_id, is_dir=True, may_be_base=True, expect=f.ident)
        return
    pins.hold(f.base, f.base_id)
    safety.delete_inside(f.target, f.base_id, is_dir=is_dir, expect=f.ident)
    if not is_dir:
        stats["files"] += 1
        stats["bytes"] += f.size


def _still_safe(f: Finding) -> bool:
    """Re-check right before deleting: the item must still be a plain file/folder (not swapped
    for a junction or symlink since the analysis) and must still resolve inside its rule folder."""
    if not f.base or safety.is_reparse(f.target):
        return False
    return safety.is_under(f.target, f.base) or (f.kind == "dir" and safety.norm(f.target) == safety.norm(f.base))


def summarize(findings: list[Finding]) -> dict[str, dict]:
    """Per rule: item count, size, and the real folders the items are in (shown before cleaning)."""
    out: dict[str, dict] = {}
    for f in findings:
        s = out.setdefault(f.rule_id, {"items": 0, "bytes": 0, "roots": []})
        if f.kind != "dir":
            s["items"] += 1
        s["bytes"] += f.size
        if f.base and f.base not in s["roots"]:
            s["roots"].append(f.base)
    return out
