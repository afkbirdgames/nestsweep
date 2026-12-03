"""Snapshot and check the on-disk state the checklist's update and quarantine rows grade.

Read-only towards what it measures: files are hashed; state.db is never opened in place. Its file
(and its -wal journal, if any) are copied to a temporary folder and the copy is read, so SQLite
can't create -wal/-shm files or checkpoint anything next to Nestsweep's database. The originals'
size, time and hash are compared before and after; if they changed meanwhile, the read counts as
unreadable. Evidence that is missing or unreadable never satisfies an expectation.

  snapshot  python state.py snapshot --folder "C:\\Users\\t\\Apps" --out s.json
            (install folder; %LOCALAPPDATA%\\Nestsweep and %ProgramData%\\Nestsweep are read too;
            written as UTF-8 without BOM. Without --out it prints the JSON)
  check     python state.py check s.json --exe-sha <hex> --no-old --no-pending ...
            prints one PASS/FAIL line per expectation; exit 0 only if all pass
  same      python state.py same before.json after.json --part machine_acl
            (H4/H7: unchanged and actually captured both times)

Expectations map to checklist rows in docs/ACCEPTANCE-PLAN.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

NAMES = ("Nestsweep.exe", "Nestsweep.exe.old", "Nestsweep.exe.failed", "Nestsweep-broken.exe")
KEYS = ("update_pending", "update_failed", "update_failed_file", "update_highest_seen", "update_min_safe")


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _file(p: Path):
    """None if absent, {"sha256", "bytes"} if read, {"error"} if it exists but can't be read."""
    try:
        size = p.stat().st_size
    except FileNotFoundError:
        return None
    except OSError as e:
        return {"error": f"can't stat: {e}"}
    try:
        return {"sha256": _sha(p), "bytes": size}
    except OSError as e:
        return {"error": f"can't read: {e}"}


def _signature(paths) -> dict:
    """Size, time and hash of the database and its journal; for the -shm index only whether it
    exists (Nestsweep itself updates it on every read, and it isn't evidence)."""
    out = {}
    for p in paths:
        try:
            st = p.stat()
            out[p.name] = True if p.name.endswith("-shm") else (st.st_size, st.st_mtime_ns, _sha(p))
        except FileNotFoundError:
            out[p.name] = None
    return out


def _settings(db: Path) -> dict:
    side = [db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")]
    try:
        before = _signature(side)
    except OSError as e:
        return {"_db": f"unreadable: {e}"}
    if before[db.name] is None:
        return {"_db": "missing"}
    try:
        with tempfile.TemporaryDirectory(prefix="nslab-state-") as tmp:
            for p in side[:2]:                                  # the database and its WAL journal
                if before[p.name] is not None:
                    shutil.copyfile(p, Path(tmp) / p.name)
            con = sqlite3.connect(str(Path(tmp) / db.name), timeout=5)   # a plain path: no URI parsing
            try:
                rows = dict(con.execute("SELECT key, value FROM settings").fetchall())
            finally:
                con.close()
        values = {k: (json.loads(rows[k]) if k in rows else None) for k in KEYS}
    except (OSError, sqlite3.Error, ValueError, TypeError) as e:
        return {"_db": f"unreadable: {e}"}
    try:
        after = _signature(side)
    except OSError as e:
        return {"_db": f"unreadable: {e}"}
    if after != before:
        return {"_db": "unreadable: state.db changed while it was being read; take the snapshot again"}
    return values


def _manifest(root: Path) -> dict:
    out = {}
    for name in ("manifest.json", "manifest.json.bak"):
        p = root / name
        if not p.exists():
            out[name] = None
            continue
        try:
            data = p.read_bytes()
            out[name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            try:
                out[name]["records"] = len(json.loads(data.decode("utf-8")))
            except (ValueError, TypeError, UnicodeDecodeError):
                out[name]["records"] = "unparseable"
        except OSError as e:
            out[name] = {"error": str(e)}
    try:
        out["slots"] = sorted(c.name for c in root.iterdir() if c.is_dir())
    except OSError as e:
        out["slots"] = {"error": str(e)}
    return out


def _acl(path: Path):
    if os.name != "nt":
        return {"error": "ACLs are only captured on Windows"}
    if not path.exists():
        return None
    cp = subprocess.run(["icacls", str(path)], capture_output=True, text=True)
    return cp.stdout if cp.returncode == 0 else {"error": f"icacls {cp.returncode}: {cp.stderr.strip()}"}


def snapshot(folder: str) -> dict:
    f = Path(folder)
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Nestsweep"
    machine = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Nestsweep" / "Quarantine"
    files: dict = {n: _file(f / n) for n in NAMES}
    try:
        files["downloads"] = sorted(p.name for p in f.iterdir() if p.name.startswith(".nestsweep-update-")
                                    and p.name.endswith(".exe"))
        folder_error = None if f.is_dir() else "not a folder"
    except OSError as e:
        files["downloads"], folder_error = {"error": str(e)}, str(e)
    return {"folder": str(f), "folder_error": folder_error, "files": files,
            "settings": _settings(local / "state.db"),
            "health_file": (local / "update-health.json").exists(),
            "quarantine_user": _manifest(local / "Quarantine"),
            "quarantine_machine": _manifest(machine) if machine.exists() else None,
            "machine_acl": _acl(machine)}


def _has_error(x) -> bool:
    if isinstance(x, dict):
        return "error" in x or "_db" in x or any(_has_error(v) for v in x.values())
    if isinstance(x, list):
        return any(_has_error(v) for v in x)
    return False


def check(s: dict, a) -> list[tuple[bool, str]]:
    files, st = s.get("files") or {}, s.get("settings") or {"_db": "not captured"}
    res: list[tuple[bool, str]] = []
    folder_bad = s.get("folder_error")

    def want(ok, what):
        res.append((bool(ok), what))

    def file(name, what, test):
        e = files.get(name, {"error": "not captured"})
        if folder_bad:
            want(False, f"{what} (the install folder couldn't be read: {folder_bad})")
        elif isinstance(e, dict) and "error" in e:
            want(False, f"{what} ({name} couldn't be read: {e['error']})")
        else:
            want(test(e), what)

    def setting(what, test):
        if "_db" in st:
            want(False, f"{what} (state.db is {st['_db']})")
        else:
            want(test(st), what)
    if a.exe_sha:
        file("Nestsweep.exe", f"Nestsweep.exe is {a.exe_sha[:12]}…", lambda e: e and e["sha256"] == a.exe_sha.lower())
    if a.exe_missing:
        file("Nestsweep.exe", "Nestsweep.exe is missing (broken shortcut)", lambda e: e is None)
    if a.no_old:
        file("Nestsweep.exe.old", "no Nestsweep.exe.old", lambda e: e is None)
    if a.old_sha:
        file("Nestsweep.exe.old", f"Nestsweep.exe.old is {a.old_sha[:12]}…", lambda e: e and e["sha256"] == a.old_sha.lower())
    if a.no_failed:
        file("Nestsweep.exe.failed", "no Nestsweep.exe.failed", lambda e: e is None)
    if a.failed_sha:
        file("Nestsweep.exe.failed", f"Nestsweep.exe.failed is {a.failed_sha[:12]}…",
             lambda e: e and e["sha256"] == a.failed_sha.lower())
    if a.no_pending:
        setting("update_pending is empty", lambda st: st.get("update_pending") is None)
    if a.pending:
        setting("update_pending is kept", lambda st: st.get("update_pending") is not None)
    if a.phase:
        setting(f"update_pending phase is {a.phase}", lambda st: (st.get("update_pending") or {}).get("phase") == a.phase)
    if a.update_failed:
        setting("update_failed is set (the app says the update didn't start)", lambda st: st.get("update_failed") is not None)
    if a.failed_provenance:
        setting("update_failed_file provenance is recorded", lambda st: st.get("update_failed_file") is not None)
    if a.no_downloads:
        d = files.get("downloads", {"error": "not captured"})
        if folder_bad or not isinstance(d, list):
            want(False, f"no leftover .nestsweep-update-*.exe (the install folder couldn't be listed: {folder_bad or d})")
        else:
            want(not d, "no leftover .nestsweep-update-*.exe")
    return res


def _load(path: str) -> dict:
    with open(path, encoding="utf-8-sig") as f:            # tolerate a BOM from other writers
        return json.load(f)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sn = sub.add_parser("snapshot")
    sn.add_argument("--folder", required=True)
    sn.add_argument("--out")
    ck = sub.add_parser("check")
    ck.add_argument("snapshot")
    for flag in ("--exe-sha", "--old-sha", "--failed-sha", "--phase"):
        ck.add_argument(flag)
    for flag in ("--exe-missing", "--no-old", "--no-failed", "--no-pending", "--pending", "--update-failed",
                 "--failed-provenance", "--no-downloads"):
        ck.add_argument(flag, action="store_true")
    sm = sub.add_parser("same")
    sm.add_argument("before")
    sm.add_argument("after")
    sm.add_argument("--part", action="append", required=True,
                    help="machine_acl | quarantine_user | quarantine_machine | files | settings")
    a = ap.parse_args(argv)
    if a.cmd == "snapshot":
        text = json.dumps(snapshot(a.folder), indent=1) + "\n"
        if a.out:
            Path(a.out).write_bytes(text.encode("utf-8"))
        else:
            sys.stdout.write(text)
        return 0
    if a.cmd == "check":
        results = check(_load(a.snapshot), a)
        if not results:
            print("no expectations given", file=sys.stderr)
            return 2
        for ok, what in results:
            print(("PASS  " if ok else "FAIL  ") + what)
        return 0 if all(ok for ok, _ in results) else 1
    before, after = _load(a.before), _load(a.after)
    bad = 0
    for p in a.part:
        b, c = before.get(p), after.get(p)
        if b is None or c is None or _has_error(b) or _has_error(c):
            print(f"FAIL  {p}: not captured readably in both snapshots")
            bad += 1
        elif b != c:
            print(f"FAIL  {p} changed")
            bad += 1
        else:
            print(f"PASS  {p} unchanged")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
