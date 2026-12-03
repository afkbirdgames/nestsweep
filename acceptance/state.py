"""Snapshot and check the on-disk state the checklist's update and quarantine rows grade.

Read-only: files are hashed, state.db is opened read-only, nothing is changed.

  snapshot  python state.py snapshot --folder "C:\\Users\\t\\Downloads" > s.json
            (install folder; %LOCALAPPDATA%\\Nestsweep and %ProgramData%\\Nestsweep are read too)
  check     python state.py check s.json --exe-sha <hex> --no-old --no-pending ...
            prints one PASS/FAIL line per expectation; exit 0 only if all pass
  same      python state.py same before.json after.json --part machine_acl
            (H4/H7: the machine quarantine's ACL is unchanged; also manifest_bak, quarantine)

Expectations map to checklist rows in docs/ACCEPTANCE-PLAN.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

NAMES = ("Nestsweep.exe", "Nestsweep.exe.old", "Nestsweep.exe.failed", "Nestsweep-broken.exe")
KEYS = ("update_pending", "update_failed", "update_failed_file", "update_highest_seen", "update_min_safe")


def _sha(p: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _settings(db: Path) -> dict:
    if not db.exists():
        return {"_db": "missing"}
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            rows = dict(con.execute("SELECT key, value FROM settings").fetchall())
        finally:
            con.close()
    except sqlite3.Error as e:
        return {"_db": f"unreadable: {e}"}
    return {k: (json.loads(rows[k]) if k in rows else None) for k in KEYS}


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
    except OSError:
        out["slots"] = None
    return out


def _acl(path: Path) -> str | None:
    if os.name != "nt" or not path.exists():
        return None
    cp = subprocess.run(["icacls", str(path)], capture_output=True, text=True)
    return cp.stdout if cp.returncode == 0 else f"error {cp.returncode}: {cp.stderr.strip()}"


def snapshot(folder: str) -> dict:
    f = Path(folder)
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Nestsweep"
    machine = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Nestsweep" / "Quarantine"
    files = {n: ({"sha256": _sha(f / n), "bytes": (f / n).stat().st_size} if (f / n).exists() else None)
             for n in NAMES}
    files["downloads"] = sorted(p.name for p in f.glob(".nestsweep-update-*.exe"))
    return {"folder": str(f), "files": files, "settings": _settings(local / "state.db"),
            "health_file": (local / "update-health.json").exists(),
            "quarantine_user": _manifest(local / "Quarantine"),
            "quarantine_machine": _manifest(machine) if machine.exists() else None,
            "machine_acl": _acl(machine)}


def check(s: dict, a) -> list[tuple[bool, str]]:
    files, st = s["files"], s["settings"]
    res = []

    def want(ok, what):
        res.append((bool(ok), what))
    if a.exe_sha:
        want(files["Nestsweep.exe"] and files["Nestsweep.exe"]["sha256"] == a.exe_sha.lower(),
             f"Nestsweep.exe is {a.exe_sha[:12]}…")
    if a.exe_missing:
        want(files["Nestsweep.exe"] is None, "Nestsweep.exe is missing (broken shortcut)")
    if a.no_old:
        want(files["Nestsweep.exe.old"] is None, "no Nestsweep.exe.old")
    if a.old_sha:
        want(files["Nestsweep.exe.old"] and files["Nestsweep.exe.old"]["sha256"] == a.old_sha.lower(),
             f"Nestsweep.exe.old is {a.old_sha[:12]}…")
    if a.no_failed:
        want(files["Nestsweep.exe.failed"] is None, "no Nestsweep.exe.failed")
    if a.failed_sha:
        want(files["Nestsweep.exe.failed"] and files["Nestsweep.exe.failed"]["sha256"] == a.failed_sha.lower(),
             f"Nestsweep.exe.failed is {a.failed_sha[:12]}…")
    if a.no_pending:
        want(st.get("update_pending") is None, "update_pending is empty")
    if a.pending:
        want(st.get("update_pending") is not None, "update_pending is kept")
    if a.phase:
        want((st.get("update_pending") or {}).get("phase") == a.phase, f"update_pending phase is {a.phase}")
    if a.update_failed:
        want(st.get("update_failed") is not None, "update_failed is set (the app says the update didn't start)")
    if a.failed_provenance:
        want(st.get("update_failed_file") is not None, "update_failed_file provenance is recorded")
    if a.no_downloads:
        want(not files["downloads"], "no leftover .nestsweep-update-*.exe")
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sn = sub.add_parser("snapshot")
    sn.add_argument("--folder", required=True)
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
        json.dump(snapshot(a.folder), sys.stdout, indent=1)
        print()
        return 0
    if a.cmd == "check":
        results = check(json.load(open(a.snapshot, encoding="utf-8")), a)
        if not results:
            print("no expectations given", file=sys.stderr)
            return 2
        for ok, what in results:
            print(("PASS  " if ok else "FAIL  ") + what)
        return 0 if all(ok for ok, _ in results) else 1
    before, after = (json.load(open(p, encoding="utf-8")) for p in (a.before, a.after))
    bad = [p for p in a.part if before.get(p) != after.get(p)]
    for p in a.part:
        print(("FAIL  " if p in bad else "PASS  ") + f"{p} unchanged")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
