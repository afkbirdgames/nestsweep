"""Regression tests for state.py: reading evidence never changes Nestsweep's files, and missing or
unreadable evidence never passes a check. Run: python -m unittest acceptance/test_state.py"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import state  # noqa: E402

FLAGS = dict(exe_sha=None, old_sha=None, failed_sha=None, phase=None, exe_missing=False, no_old=False,
             no_failed=False, no_pending=False, pending=False, update_failed=False, failed_provenance=False,
             no_downloads=False)


def args(**kw):
    return argparse.Namespace(**dict(FLAGS, **kw))


def listing(d: Path) -> dict:
    return {p.name: (p.stat().st_size, state._sha(p)) for p in d.iterdir()}


class StateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="state # test "))     # '#' and spaces, as Codex hit
        self.addCleanup(shutil.rmtree, self.root, True)
        self.local = self.root / "Local"
        self.app = self.local / "Nestsweep"
        self.app.mkdir(parents=True)
        self.install = self.root / "Apps"
        self.install.mkdir()
        (self.install / "Nestsweep.exe").write_bytes(b"MZ new")
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local), "ProgramData": str(self.root / "PD")})
        env.start()
        self.addCleanup(env.stop)

    def make_wal_db(self, pending):
        """A WAL-mode state.db whose latest row is only in the -wal journal (connection kept open,
        as while Nestsweep is running)."""
        con = sqlite3.connect(str(self.app / "state.db"))
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.commit()
        con.execute("INSERT INTO settings VALUES ('update_pending', ?)", (json.dumps(pending),))
        con.commit()
        self.addCleanup(con.close)
        return con

    def test_snapshot_reads_wal_data_and_changes_nothing(self):
        self.make_wal_db({"txn": "t1", "phase": "launched"})
        self.assertTrue((self.app / "state.db-wal").exists())
        before = listing(self.app)
        s = state.snapshot(str(self.install))
        self.assertEqual(s["settings"]["update_pending"], {"txn": "t1", "phase": "launched"})
        after = listing(self.app)
        self.assertEqual(before.keys(), after.keys())                    # no new -wal/-shm files
        for name in ("state.db", "state.db-wal"):
            self.assertEqual(before[name], after[name], name)             # nothing checkpointed or written

    def test_unreadable_database_never_passes(self):
        (self.app / "state.db").write_bytes(b"this is not a database" * 100)
        s = state.snapshot(str(self.install))
        self.assertIn("unreadable", s["settings"]["_db"])
        for flags in (dict(no_pending=True), dict(pending=True), dict(phase="launched"), dict(update_failed=True)):
            res = state.check(s, args(**flags))
            self.assertFalse(res[0][0], flags)

    def test_missing_database_never_passes(self):
        s = state.snapshot(str(self.install))
        self.assertEqual(s["settings"]["_db"], "missing")
        self.assertFalse(state.check(s, args(no_pending=True))[0][0])

    def test_unreadable_install_folder_never_passes(self):
        s = state.snapshot(str(self.root / "does-not-exist"))
        for flags in (dict(no_downloads=True), dict(no_old=True), dict(exe_missing=True), dict(no_failed=True)):
            self.assertFalse(state.check(s, args(**flags))[0][0], flags)

    def test_unreadable_file_never_passes(self):
        s = state.snapshot(str(self.install))
        s["files"]["Nestsweep.exe.old"] = {"error": "can't read: denied"}
        self.assertFalse(state.check(s, args(no_old=True))[0][0])

    def test_good_evidence_passes(self):
        self.make_wal_db({"txn": "t1", "phase": "launched"})
        s = state.snapshot(str(self.install))
        sha = state._sha(self.install / "Nestsweep.exe")
        res = state.check(s, args(exe_sha=sha, no_old=True, pending=True, phase="launched", no_downloads=True))
        self.assertTrue(all(ok for ok, _ in res), res)

    def test_snapshot_file_is_utf8_without_bom_and_bom_files_still_load(self):
        out = self.root / "s.json"
        self.assertEqual(state.main(["snapshot", "--folder", str(self.install), "--out", str(out)]), 0)
        self.assertNotEqual(out.read_bytes()[:3], b"\xef\xbb\xbf")
        bom = self.root / "bom.json"
        bom.write_bytes(b"\xef\xbb\xbf" + out.read_bytes())
        self.assertEqual(state._load(str(bom))["folder"], str(self.install))

    def test_same_needs_readable_evidence_on_both_sides(self):
        a, b = self.root / "a.json", self.root / "b.json"
        good = {"quarantine_user": {"manifest.json": {"sha256": "x", "bytes": 1}, "slots": []}}
        for before, after, expect in ((good, good, 0),
                                      ({"machine_acl": {"error": "x"}}, {"machine_acl": {"error": "x"}}, 1),
                                      ({"machine_acl": None}, {"machine_acl": None}, 1)):
            a.write_text(json.dumps(before))
            b.write_text(json.dumps(after))
            part = "quarantine_user" if before is good else "machine_acl"
            self.assertEqual(state.main(["same", str(a), str(b), "--part", part]), expect, before)


if __name__ == "__main__":
    unittest.main()
