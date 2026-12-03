"""Interruption boundaries (round 5): the update and quarantine operations are run for real against
a temporary folder, and the process is "killed" at every single file rename, file delete and
record write in turn. After each crash the machine "restarts" (every process gone) and starts
whatever Nestsweep is there, exactly as a user would. The checks are about outcomes, not code:

  * there is always a runnable Nestsweep.exe afterwards (old or new, never neither),
  * the previous version is never deleted unless a healthy new build has been confirmed,
  * the transaction never blocks future updates once the machine has restarted,
  * a quarantined item is never shown as restorable when part of it has already been deleted.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nestsweep import common, quarantine, safety, updater  # noqa: E402

OLD = b"MZ previous build" + b"\0" * 64
NEW = b"MZ" + b"\1" * 2_000_000
NEW_SHA = hashlib.sha256(NEW).hexdigest()
FROM, TO = "1.0.4", updater.__version__


class Crash(BaseException):
    """A process kill: not an Exception, so no `except Exception` clean-up runs."""


class CrashAt:
    """Raises Crash on the n-th mutating step (rename, delete, record write). n=None: never."""
    def __init__(self, n):
        self.n, self.count = n, 0

    def step(self):
        self.count += 1
        if self.n is not None and self.count == self.n:
            raise Crash(self.count)


class UpdateInterruptionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cur = self.tmp / "Nestsweep.exe"
        self.old = updater.old_path(self.cur)
        self.health = self.tmp / "health.json"
        self.info = {"available": True, "verified": True, "latest": TO, "sha256": NEW_SHA, "size": len(NEW),
                     "exe_url": updater.RELEASE_DOWNLOAD + f"v{TO}/Nestsweep.exe", "page": "x"}

    # ------------------------------------------------------------ the simulated machine

    def instrument(self, crash: CrashAt, store: dict):
        real_replace, real_unlink = os.replace, os.unlink
        real_path_unlink = Path.unlink

        def replace(a, b):
            crash.step()
            return real_replace(a, b)

        def unlink(p, *a, **k):
            crash.step()
            return real_unlink(p, *a, **k)

        def path_unlink(self_, missing_ok=False):
            crash.step()
            return real_path_unlink(self_, missing_ok=missing_ok)

        class CrashingState(updater.State):
            def set(self_, key, value):
                crash.step()
                super().set(key, value)
        return [mock.patch.object(updater.os, "replace", replace), mock.patch.object(updater.os, "unlink", unlink),
                mock.patch.object(Path, "unlink", path_unlink),
                mock.patch.object(updater, "State", lambda store_=None: CrashingState(store))]

    def common_patches(self, version, exe):
        return [mock.patch.object(common, "FROZEN", True), mock.patch.object(common, "is_admin", return_value=False),
                mock.patch.object(updater, "__version__", version), mock.patch.object(updater.sys, "executable", exe),
                mock.patch.object(updater, "_signer", lambda p: ("NotSigned", "")),
                mock.patch.object(updater, "_get", return_value=NEW),
                mock.patch.object(updater, "health_file", lambda: self.health),
                mock.patch.object(common, "acquire_instance_lock", return_value=True),
                mock.patch.object(common, "instance_lock_handle", return_value=None),
                mock.patch.object(common, "process_created", return_value=1),
                mock.patch.object(common, "run")]

    def run_patched(self, patches, fn):
        for p in patches:
            p.start()
        try:
            return fn()
        finally:
            for p in reversed(patches):
                p.stop()

    def update_run(self, crash, store, healthy_ack: bool):
        """The old process installs, starts the new copy, which acknowledges (or not), and the old
        process watches. Every process involved is alive (process_state 'alive') until the crash."""
        proc = mock.Mock(pid=os.getpid())     # the acknowledgement names this process
        proc.poll.return_value = None
        patches = self.common_patches(FROM, str(self.cur)) + self.instrument(crash, store) + \
            [mock.patch.object(common, "process_state", return_value="alive"),
             mock.patch.object(updater, "relaunch", return_value=proc)]

        def go():
            exe = updater.install(self.info)
            record = dict(updater.State().get("update_pending"))
            updater.start_new_version(exe)
            if healthy_ack:
                with mock.patch.object(updater, "__version__", TO), \
                        mock.patch.dict(os.environ, {updater.TXN_ENV: record["txn"]}):
                    self.assertTrue(updater.acknowledge(exe=str(self.cur)))
                ticks = iter(range(0, 100_000, 1))
                clock = lambda: next(ticks)                   # noqa: E731
            else:
                ticks = iter(range(0, 100_000, 30))
                clock = lambda: next(ticks)                   # noqa: E731
            updater.watch_new_version(proc, pending=record, sleep=lambda s: None, now=clock)
        self.run_patched(patches, go)

    def restart(self, store, healthy=True):
        """Every process is gone. The user starts Nestsweep.exe. If the shortcut is broken (no
        Nestsweep.exe), they follow docs/RECOVERY.md: rename Nestsweep.exe.old to Nestsweep.exe in
        Explorer, then start it. The started copy holds the instance lock, as app.main does.
        Returns the version that ended up running from the main path."""
        st = updater.State(store)
        if not self.cur.exists():
            self.assertTrue(self.old.exists(), "no Nestsweep left to start")
            os.rename(self.old, self.cur)             # the manual recovery step
        exe = str(self.cur)
        version = TO if Path(exe).read_bytes() == NEW else FROM
        base = self.common_patches(version, exe) + [mock.patch.object(common, "process_state", return_value="gone"),
                                                    mock.patch.object(common, "instance_lock_handle", return_value=1)]

        def go():
            if version == TO and not healthy:
                updater.recover_unhealthy(st, exe=exe, version=version, launch=False)
            else:
                updater.recover(st, healthy=True, exe=exe, version=version)
        self.run_patched(base, go)
        return TO if self.cur.read_bytes() == NEW else FROM

    def preflight_blocks(self, store) -> bool:
        """Would a new update be refused right now (without restarting)?"""
        version = TO if self.cur.read_bytes() == NEW else FROM
        patches = self.common_patches(version, str(self.cur)) + \
            [mock.patch.object(common, "process_state", return_value="gone")]
        return self.run_patched(patches, lambda: updater.recover(updater.State(store), healthy=False,
                                                                 exe=str(self.cur), version=version)) is not None

    def fresh(self):
        for p in self.tmp.iterdir():
            p.unlink()
        self.cur.write_bytes(OLD)
        return {}

    # ------------------------------------------------------------ the checks

    def sweep(self, healthy_ack: bool, healthy_restart: bool):
        n, outcomes = 1, set()
        while True:
            store = self.fresh()
            crash = CrashAt(n)
            try:
                self.update_run(crash, store, healthy_ack)
                crashed = False
            except Crash:
                crashed = True
            label = f"crash at step {n}" if crashed else "no crash"
            # Before restarting, the last working copy is still on disk.
            self.assertTrue(OLD in (self.cur.read_bytes() if self.cur.exists() else b"",
                                    self.old.read_bytes() if self.old.exists() else b"",
                                    updater.failed_path(self.cur).read_bytes()
                                    if updater.failed_path(self.cur).exists() else b"")
                            or (self.cur.exists() and self.cur.read_bytes() == NEW and
                                (store.get("update_pending") or {}).get("phase") == "committed")
                            or (self.cur.exists() and self.cur.read_bytes() == NEW and
                                not store.get("update_pending")), label)
            running = self.restart(store, healthy=healthy_restart)
            if running == TO and not healthy_restart and store.get("update_pending"):
                running = self.restart(store, healthy=True)           # the restored build starts next
            # After a restart, nothing is left half-done and updates are not blocked.
            self.assertTrue(self.cur.exists(), label)
            self.assertIsNone(store.get("update_pending"), label)
            self.assertFalse(self.preflight_blocks(store), label)
            if running == TO:
                self.assertFalse(self.old.exists(), label + ": a finished update leaves no exe.old")
            outcomes.add(running)
            if not crashed:
                return n, outcomes
            n += 1

    def test_every_crash_point_of_a_successful_update(self):
        steps, outcomes = self.sweep(healthy_ack=True, healthy_restart=True)
        self.assertGreater(steps, 6)
        self.assertEqual(outcomes, {FROM, TO})

    def test_every_crash_point_of_a_failed_update(self):
        steps, outcomes = self.sweep(healthy_ack=False, healthy_restart=True)
        self.assertGreater(steps, 6)

    def test_every_crash_point_followed_by_an_unhealthy_new_build(self):
        # The new build is broken: after any crash before the watcher confirmed it, the previous
        # version comes back by itself.
        n = 1
        while True:
            store = self.fresh()
            try:
                self.update_run(CrashAt(n), store, healthy_ack=False)
                crashed = False
            except Crash:
                crashed = True
            committed = (store.get("update_pending") or {}).get("phase") == "committed"
            running = self.restart(store, healthy=False)
            if not committed:
                self.assertEqual(running, FROM, f"crash at step {n}")
            if not crashed:
                break
            n += 1

    # ------------------------------------------------------------ specific findings

    def test_r4_01_interrupted_preparation_does_not_block_updates(self):
        store = self.fresh()
        # Crash right after the record is written, before anything is renamed.
        real_swap = updater.swap
        with mock.patch.object(updater, "swap", side_effect=Crash):
            with self.assertRaises(Crash):
                self.run_patched(self.common_patches(FROM, str(self.cur)) +
                                 [mock.patch.object(common, "process_state", return_value="alive")],
                                 lambda: updater.install(self.info, state=updater.State(store)))
        self.assertEqual(store["update_pending"]["phase"], "staged")
        self.assertTrue(any(p.name.startswith(".nestsweep-update-") for p in self.tmp.iterdir()))
        # No restart needed: the very next install attempt resolves it (the old build is running).
        with mock.patch.object(updater, "swap", real_swap):
            self.run_patched(self.common_patches(FROM, str(self.cur)) +
                             [mock.patch.object(common, "process_state", return_value="alive")],
                             lambda: updater.install(self.info, state=updater.State(store)))
        self.assertEqual(self.cur.read_bytes(), NEW)
        self.assertEqual(len([p for p in self.tmp.iterdir() if p.name.startswith(".nestsweep-update-")]), 0)

    def test_r4_02_install_preflight_never_removes_the_previous_copy(self):
        self.cur.write_bytes(NEW)
        self.old.write_bytes(OLD)
        store = {"update_pending": {"txn": "t", "from": FROM, "to": TO, "exe": str(self.cur), "old": str(self.old),
                                    "phase": "launched", "time": 0.0, "watcher": {"pid": 9, "created": 1}}}
        with self.assertRaises(RuntimeError):
            self.run_patched(self.common_patches(TO, str(self.cur)) +
                             [mock.patch.object(common, "process_state", return_value="gone")],
                             lambda: updater.install(dict(self.info, latest="9.9.9"), state=updater.State(store)))
        self.assertEqual(self.old.read_bytes(), OLD)
        self.assertIsNotNone(store["update_pending"])

    def test_moved_install_is_cleared_only_by_a_self_checked_copy(self):
        store = {"update_pending": {"txn": "t", "from": FROM, "to": TO, "exe": str(self.tmp / "gone" / "Nestsweep.exe"),
                                    "old": str(self.tmp / "gone" / "Nestsweep.exe.old"), "phase": "launched",
                                    "time": 0.0}}
        self.cur.write_bytes(OLD)
        self.assertTrue(self.preflight_blocks(store))                   # not before the self-check
        self.restart(store)                                             # self-checked start
        self.assertIsNone(store.get("update_pending"))

    def test_starting_exe_old_directly_restores_the_name(self):
        """For someone who starts Nestsweep.exe.old some other way (e.g. from a command line)."""
        self.old.write_bytes(OLD)
        store = {"update_pending": {"txn": "t", "from": FROM, "to": TO, "exe": str(self.cur), "old": str(self.old),
                                    "phase": "staged", "time": 0.0, "from_sha256": hashlib.sha256(OLD).hexdigest()}}
        st = updater.State(store)
        with mock.patch.object(common, "instance_lock_handle", return_value=None):
            self.assertIsNotNone(updater.recover(st, healthy=True, exe=str(self.old), version=FROM))  # no lock: wait
        self.assertFalse(self.cur.exists())
        with mock.patch.object(common, "instance_lock_handle", return_value=1):
            self.assertIsNone(updater.recover(st, healthy=True, exe=str(self.old), version=FROM))
        self.assertEqual(self.cur.read_bytes(), OLD)

    def test_unrecorded_old_copy_is_kept_and_reported(self):
        self.cur.write_bytes(OLD)
        self.old.write_bytes(b"MZ something we can't identify")
        with self.assertRaises(RuntimeError) as e:
            self.run_patched(self.common_patches(FROM, str(self.cur)),
                             lambda: updater.install(self.info, state=updater.State({})))
        self.assertIn("Nestsweep.exe.old", str(e.exception))
        self.assertIn("Move it to another folder", str(e.exception))
        self.assertTrue(self.old.exists())


class QuarantineTestBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.appdir = self.home / "AppData" / "Local" / "Nestsweep"
        self.appdir.mkdir(parents=True)
        for p in (mock.patch.dict(os.environ, {"USERPROFILE": str(self.home)}),
                  mock.patch.object(common, "APP_DIR", self.appdir), mock.patch.object(common, "journal_add")):
            p.start()
            self.addCleanup(p.stop)
        self.folder = self.home / "AppData" / "Roaming" / "Vendor"
        self.lnk = self.home / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Vendor.lnk"

    def make_folder(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        for i in range(3):
            (self.folder / f"f{i}.dat").write_bytes(b"x" * 10)
        return quarantine.move_in(str(self.folder), "Vendor", "folder")

    def make_shortcut(self):
        """A real shortcut on Windows (WScript.Shell), a stand-in file elsewhere. Moved in the way
        the uninstaller does it: with the four-part identity it reviewed."""
        self.lnk.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            common.powershell("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:NS_LNK);"
                              " $s.TargetPath = $env:NS_TARGET; $s.Save()",
                              args={"lnk": str(self.lnk), "target": os.environ.get("COMSPEC", "cmd.exe")}, strict=True)
        else:
            self.lnk.write_bytes(b"L\0\0\0 shortcut")
        reviewed = list(safety.file_identity(str(self.lnk)))
        return quarantine.move_in(str(self.lnk), "Vendor", "shortcut", expect=reviewed)

    def listed(self, ident):
        return next((i for i in quarantine.list_items()["items"] if i["id"] == ident), None)

    def manifest(self):
        return quarantine.user_root() / quarantine.MANIFEST


class QuarantineShortcutTest(QuarantineTestBase):
    """Codex round 5, blocker 3: a quarantined shortcut must be restorable and deletable. On Windows
    this runs the native path (handle rename, handle delete) on a real .lnk."""
    def test_shortcut_put_back(self):
        e = self.make_shortcut()
        self.assertFalse(self.lnk.exists())
        item = self.listed(e["id"])
        self.assertEqual((item["state"], item["restorable"], item["deletable"]), ("intact", True, True))
        quarantine.restore(e["id"])
        self.assertTrue(self.lnk.exists())
        self.assertIsNone(self.listed(e["id"]))

    def test_shortcut_delete_for_good(self):
        e = self.make_shortcut()
        quarantine.purge(e["id"])
        self.assertFalse(Path(e["stored"]).exists())
        self.assertIsNone(self.listed(e["id"]))

    def test_existing_two_part_records_still_work(self):
        """Records written by earlier 1.0.5 builds hold [volume, index] only."""
        e = self.make_shortcut()
        recs = json.loads(self.manifest().read_text())
        self.assertEqual(len(recs[0]["ident"]), 2)
        quarantine.restore(e["id"])
        self.assertTrue(self.lnk.exists())

    @unittest.skipUnless(os.name == "nt", "Windows sharing rules")
    def test_open_file_blocks_delete_and_nothing_changes(self):
        e = self.make_shortcut()
        with open(e["stored"], "rb"):                 # Python opens without delete sharing on Windows
            with self.assertRaises(OSError):
                quarantine.purge(e["id"])
        item = self.listed(e["id"])
        self.assertEqual((item["state"], item["restorable"]), ("intact", True))
        quarantine.purge(e["id"])
        self.assertIsNone(self.listed(e["id"]))

    def test_replaced_item_is_never_deleted_or_restored(self):
        e = self.make_shortcut()
        stored = Path(e["stored"])
        imposter = stored.with_name("imposter.tmp")
        imposter.write_bytes(b"something else entirely")      # created while the original still exists
        os.replace(imposter, stored)
        item = self.listed(e["id"])
        self.assertEqual((item["state"], item["restorable"], item["deletable"], item["showable"]),
                         ("changed", False, False, True))
        for op in (quarantine.purge, quarantine.restore, quarantine.forget):
            with self.assertRaises(OSError):
                op(e["id"])
        self.assertEqual(stored.read_bytes(), b"something else entirely")

    def test_unstable_file_ids_refuse_the_move(self):
        """Invariant 5: never quarantine what can't be recognised afterwards."""
        self.lnk.parent.mkdir(parents=True, exist_ok=True)
        self.lnk.write_bytes(b"L")
        with mock.patch.object(safety, "ntfs_volume", return_value=False), self.assertRaises(OSError):
            quarantine.move_in(str(self.lnk), "Vendor", "shortcut")
        self.assertTrue(self.lnk.exists())
        self.assertEqual(quarantine.list_items()["items"], [])


class QuarantineFolderTest(QuarantineTestBase):
    def test_folder_put_back(self):
        e = self.make_folder()
        quarantine.restore(e["id"])
        self.assertEqual(len(list(self.folder.glob("*.dat"))), 3)

    def test_folders_are_not_deleted_permanently(self):
        """Restricted in round 6: no recursive permanent delete."""
        e = self.make_folder()
        with self.assertRaises(PermissionError):
            quarantine.purge(e["id"])
        self.assertEqual(len(list(Path(e["stored"]).glob("*.dat"))), 3)
        item = self.listed(e["id"])
        self.assertEqual((item["restorable"], item["deletable"], item["showable"]), (True, False, True))
        self.assertEqual(quarantine.location(e["id"]), e["stored"])

    def test_deleted_in_explorer_then_forgotten(self):
        e = self.make_folder()
        shutil.rmtree(e["stored"])                    # the user deleted it with Show in folder
        item = self.listed(e["id"])
        self.assertEqual((item["state"], item["forgettable"]), ("missing", True))
        quarantine.forget(e["id"])
        self.assertIsNone(self.listed(e["id"]))

    def test_purging_records_from_round_5_builds_are_never_restorable(self):
        e = self.make_folder()
        root = quarantine.user_root()
        staging = root / f"{e['id']}.purging"
        os.rename(e["stored"], staging)
        recs = json.loads(self.manifest().read_text())
        recs[0]["state"] = "purging"
        quarantine._save(root, recs)
        item = self.listed(e["id"])
        self.assertEqual((item["state"], item["restorable"], item["deletable"], item["showable"], item["forgettable"]),
                         ("purging", False, False, True, False))
        self.assertEqual(quarantine.location(e["id"]), str(staging))
        with self.assertRaises(PermissionError):
            quarantine.restore(e["id"])
        shutil.rmtree(staging)
        quarantine.forget(e["id"])
        self.assertIsNone(self.listed(e["id"]))

    def test_moved_but_unverified_keeps_the_record_and_where(self):
        """R4-04: the reported location is saved for recovery."""
        real = safety.move_by_handle

        def moved_then_unverified(path, dest, expect=None, is_dir=False):
            real(path, dest, expect, is_dir)
            raise safety.MovedButUnverified(path, dest, where="X:\\somewhere")
        self.folder.mkdir(parents=True)
        with mock.patch.object(safety, "move_by_handle", moved_then_unverified), \
                self.assertRaises(safety.MovedButUnverified):
            quarantine.move_in(str(self.folder), "Vendor", "folder")
        items = quarantine.list_items()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["where"], "X:\\somewhere")


class QuarantineManifestTest(QuarantineTestBase):
    """Codex round 5, blocker 4 / invariant 7."""
    def test_damaged_manifest_is_never_treated_as_empty(self):
        e = self.make_folder()
        damaged = self.manifest().read_bytes()[:10]       # truncated, as after a bad write
        self.manifest().write_bytes(damaged)
        listing = quarantine.list_items()
        self.assertEqual(listing["items"], [])
        self.assertEqual(len(listing["damaged"]), 1)
        other = self.home / "AppData" / "Roaming" / "Other"
        other.mkdir(parents=True)
        for op in (lambda: quarantine.move_in(str(other), "Other", "folder"), lambda: quarantine.restore(e["id"]),
                   lambda: quarantine.purge(e["id"]), lambda: quarantine.forget(e["id"])):
            with self.assertRaises(quarantine.QuarantineDamaged):
                op()
        self.assertEqual(self.manifest().read_bytes(), damaged)   # never overwritten
        self.assertTrue(other.exists())                           # nothing moved
        self.assertTrue(Path(e["stored"]).exists())

    def test_previous_records_are_kept_as_a_backup(self):
        first = self.make_folder()
        self.lnk.parent.mkdir(parents=True, exist_ok=True)
        self.lnk.write_bytes(b"L")
        quarantine.move_in(str(self.lnk), "Vendor", "shortcut")
        bak = json.loads((quarantine.user_root() / (quarantine.MANIFEST + ".bak")).read_text())
        self.assertEqual([r["id"] for r in bak], [first["id"]])

    def test_records_are_flushed_before_they_replace_the_manifest(self):
        order = []
        real_fsync, real_replace = os.fsync, os.replace
        with mock.patch.object(quarantine.os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))), \
                mock.patch.object(quarantine.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))):
            self.make_folder()
        self.assertEqual(order[:2], ["fsync", "replace"])
        self.assertNotIn(["replace", "replace"], [order[i:i + 2] for i in range(len(order) - 1)])

    def test_unreadable_other_area_is_skipped_not_damaged(self):
        with mock.patch.object(quarantine, "_load", side_effect=lambda root: (_ for _ in ()).throw(
                PermissionError("admin only")) if root == quarantine.machine_root() else []):
            self.assertEqual(quarantine.list_items(), {"items": [], "damaged": []})


class QuarantineRound7Test(QuarantineTestBase):
    """Codex's review of 98f859b, blockers 2-4, each reproduced, with a negative control."""
    def two_items(self):
        first = self.make_folder()
        self.lnk.parent.mkdir(parents=True, exist_ok=True)
        self.lnk.write_bytes(b"L")
        second = quarantine.move_in(str(self.lnk), "Vendor", "shortcut")
        return first, second

    # ---- blocker 2: missing manifest with a backup or payload is a recovery state
    def test_missing_manifest_with_backup_is_not_an_empty_quarantine(self):
        """Reproduction: RECOVERY.md's first rename left .bak beside a missing manifest; two later
        moves replaced the backup with records from an empty history."""
        first, second = self.two_items()
        root = quarantine.user_root()
        bak = root / (quarantine.MANIFEST + ".bak")
        bak_before = bak.read_bytes()
        os.rename(self.manifest(), root / "manifest.json.damaged")
        listing = quarantine.list_items()
        self.assertEqual(listing["items"], [])
        self.assertEqual(len(listing["damaged"]), 1)
        self.assertIn(".bak", listing["damaged"][0])                    # mentions the backup: it exists
        other = self.home / "AppData" / "Roaming" / "Other"
        other.mkdir(parents=True)
        with self.assertRaises(quarantine.QuarantineDamaged):
            quarantine.move_in(str(other), "Other", "folder")
        self.assertTrue(other.exists())
        self.assertEqual(bak.read_bytes(), bak_before)                  # the backup was not replaced
        self.assertFalse(self.manifest().exists())

    def test_missing_manifest_with_payload_only(self):
        first, _ = self.two_items()
        root = quarantine.user_root()
        self.manifest().unlink()
        (root / (quarantine.MANIFEST + ".bak")).unlink()
        listing = quarantine.list_items()
        self.assertEqual(len(listing["damaged"]), 1)
        self.assertNotIn(".bak", listing["damaged"][0])                 # no backup: none mentioned
        self.assertTrue(Path(first["stored"]).exists())

    def test_empty_area_is_still_empty(self):
        """Negative control: no manifest, no backup, no items: a normal empty quarantine."""
        self.assertEqual(quarantine.list_items(), {"items": [], "damaged": []})
        e = self.make_folder()
        self.assertEqual([i["id"] for i in quarantine.list_items()["items"]], [e["id"]])

    def test_unreadable_own_manifest_is_reported(self):
        """Reproduction: a sharing denial on the user's own manifest gave an empty list, no warning."""
        e = self.make_folder()
        real = quarantine._load

        def denied(root):
            if root == quarantine.user_root():
                raise PermissionError(32, "being used by another process")
            return real(root)
        with mock.patch.object(quarantine, "_load", denied):
            listing = quarantine.list_items()
            self.assertEqual(len(listing["damaged"]), 1)
            with self.assertRaises(quarantine.QuarantineDamaged):
                quarantine.restore(e["id"])

    def test_machine_area_denied_without_admin_is_skipped_but_reported_with_admin(self):
        def denied(root):
            if root == quarantine.machine_root():
                raise PermissionError(5, "Access is denied")
            return []
        with mock.patch.object(quarantine, "_load", denied):
            with mock.patch.object(common, "is_admin", return_value=False):
                self.assertEqual(quarantine.list_items()["damaged"], [])
            with mock.patch.object(common, "is_admin", return_value=True):
                self.assertEqual(len(quarantine.list_items()["damaged"]), 1)

    # ---- blocker 3: what restore would refuse is refused before it is moved in
    def test_original_reached_through_a_link_is_refused_before_the_move(self):
        real_parent = self.home / "AppData" / "Roaming" / "RealVendor"
        real_parent.mkdir(parents=True)
        (real_parent / "Tool").mkdir()
        linked = self.home / "AppData" / "Roaming" / "LinkedVendor"
        try:
            os.symlink(real_parent, linked, target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"can't create a link here: {e}")
        with self.assertRaises(PermissionError):
            quarantine.move_in(str(linked / "Tool"), "Vendor", "folder")
        self.assertTrue((real_parent / "Tool").exists())
        self.assertEqual(quarantine.list_items()["items"], [])
        # Negative control: the same folder through its real path is accepted, and restores.
        e = quarantine.move_in(str(real_parent / "Tool"), "Vendor", "folder")
        quarantine.restore(e["id"])
        self.assertTrue((real_parent / "Tool").exists())

    def test_only_ntfs_qualifies(self):
        with mock.patch.object(safety.os, "name", "nt"):
            for fs, ok in (("NTFS", True), ("ntfs", True), ("ReFS", False), ("FAT32", False), ("exFAT", False),
                           ("", False)):
                with mock.patch.object(safety, "fs_name", return_value=fs):
                    self.assertEqual(safety.ntfs_volume("C:\\x"), ok, fs)

    @unittest.skipUnless(os.name == "nt", "Windows volume query")
    def test_real_system_volume_is_ntfs(self):
        self.assertEqual(safety.fs_name(os.environ.get("SystemRoot", "C:\\Windows")).upper(), "NTFS")
        self.assertTrue(safety.ntfs_volume(str(quarantine.user_root().parent)))

    # ---- blocker 4: Show in folder only for this record's own slot, personal area only
    def test_show_never_follows_the_records_stored_text(self):
        """Reproduction: restore rejected the record, but location() returned an unrelated folder."""
        e = self.make_folder()
        unrelated = self.home / "Documents"
        unrelated.mkdir()
        recs = json.loads(self.manifest().read_text())
        recs[0]["stored"] = str(unrelated)
        quarantine._save(quarantine.user_root(), recs)
        with self.assertRaises(PermissionError):
            quarantine.restore(e["id"])
        target = quarantine.location(e["id"])
        self.assertNotEqual(os.path.normcase(target), os.path.normcase(str(unrelated)))
        self.assertTrue(target.startswith(str(quarantine.user_root() / e["id"])))
        shutil.rmtree(quarantine.user_root() / e["id"])                  # slot gone: nothing to show
        self.assertFalse(self.listed(e["id"])["showable"])
        with self.assertRaises(FileNotFoundError):
            quarantine.location(e["id"])

    def test_no_explorer_access_to_the_machine_area(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        rec = {"id": "0123456789ab", "original": "C:\\Program Files\\Vendor", "kind": "folder", "ident": [1, 2],
               "stored": ""}
        slot_item = quarantine._slot_path(root, rec)
        slot_item.mkdir(parents=True)
        rec["stored"] = str(slot_item)
        with mock.patch.object(quarantine, "machine_root", return_value=root):
            self.assertIsNone(quarantine._show_target(root, rec))
            self.assertFalse(quarantine._actions(root, rec, "intact")["showable"])
            with mock.patch.object(quarantine, "_find", return_value=(root, [rec], rec)), \
                    self.assertRaises(PermissionError):
                quarantine.location(rec["id"])
        # Negative control: the same record, with its slot in the personal area, can be shown.
        mine = quarantine._slot_path(quarantine.user_root(), rec)
        mine.mkdir(parents=True)
        self.assertEqual(quarantine._show_target(quarantine.user_root(), dict(rec, stored=str(mine))), str(mine))

    def test_explorer_is_started_by_absolute_path(self):
        from nestsweep import api
        e = self.make_folder()
        a = api.Api()
        with mock.patch.object(api, "_explorer", return_value="C:\\Windows\\explorer.exe"), \
                mock.patch.object(api.subprocess, "Popen") as popen:
            self.assertTrue(a.qu_show(e["id"])["ok"])
        args = popen.call_args[0][0]
        self.assertEqual(args[0], "C:\\Windows\\explorer.exe")
        self.assertEqual(args[1:], ["/select,", e["stored"]])

    @unittest.skipUnless(os.name == "nt", "Windows folders")
    def test_real_explorer_path(self):
        from nestsweep import api
        exe = api._explorer()
        self.assertTrue(os.path.isabs(exe) and exe.lower().endswith("\\explorer.exe") and os.path.isfile(exe))
        self.assertEqual(os.path.normcase(os.path.dirname(exe)),
                         os.path.normcase(os.environ.get("SystemRoot", os.path.dirname(exe))))


class QuarantineRound8Test(QuarantineTestBase):
    """Codex's review of 8011190, blockers 2 and 3."""
    def records(self):
        return json.loads(self.manifest().read_text())

    def test_parseable_but_invalid_manifest_is_a_recovery_state(self):
        """Reproduction: a JSON list with one empty record listed as empty, and the next move copied
        it over the backup."""
        e = self.make_folder()
        self.lnk.parent.mkdir(parents=True, exist_ok=True)
        self.lnk.write_bytes(b"L")
        quarantine.move_in(str(self.lnk), "Vendor", "shortcut")           # now there is a backup
        bak = quarantine.user_root() / (quarantine.MANIFEST + ".bak")
        bak_before = bak.read_bytes()
        self.manifest().write_text("[{}]")
        listing = quarantine.list_items()
        self.assertEqual((listing["items"], len(listing["damaged"])), ([], 1))
        other = self.home / "AppData" / "Roaming" / "Other"
        other.mkdir(parents=True)
        with self.assertRaises(quarantine.QuarantineDamaged):
            quarantine.move_in(str(other), "Other", "folder")
        self.assertEqual(bak.read_bytes(), bak_before)
        self.assertEqual(self.manifest().read_text(), "[{}]")
        self.assertTrue(other.exists() and Path(e["stored"]).exists())

    def test_each_malformed_record_is_refused(self):
        e = self.make_folder()
        good = self.records()[0]
        bad = [dict(good, id="../../x"), {k: v for k, v in good.items() if k != "original"},
               dict(good, stored=""), dict(good, kind="registry"), dict(good, ident=[1]),
               dict(good, ident=["a", "b"]), dict(good, state="deleted"),
               dict(good, original=os.path.splitdrive(os.path.abspath("x"))[0] + os.sep)]   # a drive root: no name
        for rec in bad:
            self.manifest().write_text(json.dumps([rec]))
            self.assertEqual(len(quarantine.list_items()["damaged"]), 1, rec)
        self.manifest().write_text(json.dumps([good, good]))                # duplicate id
        self.assertEqual(len(quarantine.list_items()["damaged"]), 1)
        self.manifest().write_text(json.dumps([good]))                      # control
        self.assertEqual([x["id"] for x in quarantine.list_items()["items"]], [e["id"]])

    def test_legacy_records_without_identity_are_still_accepted(self):
        """Control: earlier builds wrote records without an identity; they show as unverifiable."""
        e = self.make_folder()
        legacy = {k: v for k, v in self.records()[0].items() if k != "ident"}
        self.manifest().write_text(json.dumps([legacy]))
        item = quarantine.list_items()["items"][0]
        self.assertEqual((item["state"], item["restorable"], item["deletable"]), ("unverifiable", False, False))
        self.assertEqual(quarantine.list_items()["damaged"], [])
        with self.assertRaises(PermissionError):
            quarantine.restore(e["id"])

    def test_invalid_primary_is_never_copied_over_the_backup(self):
        self.make_folder()
        root = quarantine.user_root()
        quarantine._save(root, self.records())                             # creates a valid backup
        bak = root / (quarantine.MANIFEST + ".bak")
        bak_before = bak.read_bytes()
        self.manifest().write_text('[{"id": "0123456789ab"}]')
        with self.assertRaises(quarantine.QuarantineDamaged):
            quarantine._save(root, [])
        self.assertEqual(bak.read_bytes(), bak_before)
        self.assertEqual(self.manifest().read_text(), '[{"id": "0123456789ab"}]')

    def test_show_refuses_a_link_above_the_quarantine_root(self):
        """Reproduction: the quarantine resolved through a junction above its root; location()
        returned the redirected path."""
        e = self.make_folder()
        self.assertTrue(quarantine.location(e["id"]))                      # control: plain path
        linked = self.home / "LinkedLocal"
        try:
            os.symlink(self.appdir, linked, target_is_directory=True)
        except (OSError, NotImplementedError) as err:
            self.skipTest(f"can't create a link here: {err}")
        with mock.patch.object(common, "APP_DIR", linked):
            self.assertFalse(self.listed(e["id"])["showable"])
            with self.assertRaises(FileNotFoundError):
                quarantine.location(e["id"])

    def test_show_uses_the_same_plain_path_rule_as_intake_and_put_back(self):
        calls = []
        real = quarantine._plain_path
        with mock.patch.object(quarantine, "_plain_path", lambda p: (calls.append(p), real(p))[1]):
            e = self.make_folder()                                          # intake
            quarantine.location(e["id"])                                    # show
            quarantine.restore(e["id"])                                     # put back
        self.assertGreaterEqual(len(calls), 3)


class QuarantineRound9Test(QuarantineTestBase):
    """Codex's review of daefc47, blocker 2: one Windows file-name rule for records, intake and
    slots; Show and every operation target exactly the record's own item."""
    def test_name_rule(self):
        bad = ["", ".", "..", "CON", "con", "con.txt", "NUL", "AUX.log", "COM1", "lpt9.dat", "COM\u00b9",
               "CONIN$", "a:b", "a<b", "a>b", 'a"b', "a|b", "a?b", "a*b", "a/b", "a\\b", "x\x01y",
               "trailing.", "trailing ", "CON .txt", "x" * 256]
        good = ["Vendor", "Tool.lnk", "My App", ".config", "..foo", "CONSOLE", "COM10", "LPT0", "nul-free",
                "x" * 255, "Ünïcødé"]
        for name in bad:
            self.assertFalse(safety.valid_name(name), repr(name))
        for name in good:
            self.assertTrue(safety.valid_name(name), repr(name))
        self.assertEqual(safety.leaf("C:\\Apps\\Tool\\"), "Tool")
        self.assertEqual(safety.leaf("/home/u/Tool"), "Tool")
        self.assertEqual(safety.leaf("C:\\Apps\\.."), "..")

    def test_records_ending_in_an_invalid_name_are_a_recovery_state(self):
        """Reproduction: an original ending in a dot segment made Show select the quarantine root."""
        e = self.make_folder()
        good = json.loads(self.manifest().read_text())[0]
        for original in (good["original"] + os.sep + "..", good["original"] + os.sep + ".",
                         os.path.join(os.path.dirname(good["original"]), "CON"),
                         os.path.join(os.path.dirname(good["original"]), "trail.")):
            self.manifest().write_text(json.dumps([dict(good, original=original)]))
            listing = quarantine.list_items()
            self.assertEqual((listing["items"], len(listing["damaged"])), ([], 1), original)
            with self.assertRaises(quarantine.QuarantineDamaged):
                quarantine.location(e["id"])
        self.manifest().write_text(json.dumps([good]))                   # control
        self.assertEqual(quarantine.location(e["id"]), e["stored"])

    def test_show_and_operations_need_the_exact_child_of_the_slot(self):
        """Defence in depth: even if a slot path were built from a dot segment, nothing resolves to
        the root or the slot itself."""
        e = self.make_folder()
        root = quarantine.user_root()
        for sneaky in (root / e["id"] / "..", root / e["id"] / ".", root / e["id"]):
            with mock.patch.object(quarantine, "_slot_path", return_value=sneaky):
                self.assertFalse(quarantine._in_its_slot(root, quarantine._find(e["id"])[2], sneaky), str(sneaky))
                rec = quarantine._find(e["id"])[2]
                self.assertNotIn(quarantine._show_target(root, dict(rec, stored=str(sneaky))),
                                 (str(sneaky), str(root), str(root / e["id"])))
                # Even with an identity that matches what the sneaky path resolves to, only the
                # exact-child rule stands between the operation and the root or slot folder.
                ident = list(safety.file_identity(str(sneaky), is_dir=True)[:2])
                with self.assertRaises(PermissionError):
                    quarantine._checked_stored(root, dict(rec, stored=str(sneaky), ident=ident))
        self.assertTrue(quarantine._in_its_slot(root, quarantine._find(e["id"])[2], Path(e["stored"])))   # control
        staging = quarantine._staging(root, e["id"])
        self.assertTrue(quarantine._in_its_slot(root, {"id": e["id"]}, staging))         # the one legacy path
        self.assertFalse(quarantine._in_its_slot(root, {"id": e["id"]}, root / (e["id"] + ".purging") / ".."))

    def test_items_with_ambiguous_names_are_never_quarantined(self):
        if os.name == "nt":
            self.skipTest("Windows itself won't create these names, so there is nothing to refuse")
        for name in ("CON", "trail.", "a:b"):
            item = self.home / "AppData" / "Roaming" / name
            item.mkdir(parents=True)
            with self.assertRaises(PermissionError):
                quarantine.move_in(str(item), "Vendor", "folder")
            self.assertTrue(item.exists())
        self.assertEqual(quarantine.list_items()["items"], [])
        e = self.make_folder()                                           # control
        self.assertEqual(len(quarantine.list_items()["items"]), 1)
        quarantine.restore(e["id"])


class QuarantineInterruptionTest(QuarantineTestBase):
    """A crash at every mutating step of move-in, put back and delete. On Windows the counted
    steps are the native handle rename and handle delete themselves; elsewhere their stand-ins.
    These are process interruptions, not power loss (see RELEASE-CHECKLIST G for hard resets)."""
    def counted_patches(self, crash):
        def counted(fn):
            def inner(*a, **k):
                crash.step()
                return fn(*a, **k)
            return inner
        ps = [mock.patch.object(quarantine.os, "replace", counted(os.replace))]
        if os.name == "nt":
            ps += [mock.patch.object(safety._Win32, "rename", counted(safety._Win32.rename)),
                   mock.patch.object(safety._Win32, "mark_delete", counted(safety._Win32.mark_delete))]
        else:
            ps += [mock.patch.object(safety.os, "rename", counted(os.rename)),
                   mock.patch.object(quarantine.os, "remove", counted(os.remove))]
        return ps

    def crash_sweep(self, setup, operation, kind):
        n = 1
        while True:
            for p in (quarantine.user_root(), self.folder, self.lnk):
                if p.is_dir():
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()
            ident = setup()
            crash = CrashAt(n)
            ps = self.counted_patches(crash)
            for p in ps:
                p.start()
            try:
                operation(ident)
                crashed = False
            except Crash:
                crashed = True
            finally:
                for p in reversed(ps):
                    p.stop()
            label = f"{kind}: crash at step {n}"
            listing = quarantine.list_items()
            self.assertEqual(listing["damaged"], [], label)          # a crash never damages the manifest
            original = self.folder if kind.startswith("folder") else self.lnk
            in_place = original.exists()
            stored = [i for i in listing["items"] if i["state"] == "intact"]
            # The item is never lost: it is at its original place, or recorded and restorable.
            self.assertTrue(in_place or len(stored) == 1, label)
            self.assertFalse(in_place and stored, label)
            for i in listing["items"]:
                self.assertIn(i["state"], ("intact", "pending", "missing"), label)
            if not crashed:
                return n
            n += 1

    def test_move_in_crash_points(self):
        n = self.crash_sweep(lambda: None, lambda _: self.make_folder(), "folder move-in")
        self.assertGreaterEqual(n - 1, 2)                 # record write, rename

    def test_put_back_crash_points(self):
        n = self.crash_sweep(lambda: self.make_folder()["id"], quarantine.restore, "folder put back")
        self.assertGreaterEqual(n - 1, 3)                 # rename, backup, record write

    def test_shortcut_delete_crash_points(self):
        n = 1
        while True:
            for p in (quarantine.user_root(), self.lnk):
                if p.is_dir():
                    shutil.rmtree(p)
                elif p.exists():
                    p.unlink()
            ident = self.make_shortcut()["id"]
            crash = CrashAt(n)
            ps = self.counted_patches(crash)
            for p in ps:
                p.start()
            try:
                quarantine.purge(ident)
                crashed = False
            except Crash:
                crashed = True
            finally:
                for p in reversed(ps):
                    p.stop()
            listing = quarantine.list_items()
            self.assertEqual(listing["damaged"], [])
            item = next((i for i in listing["items"] if i["id"] == ident), None)
            # Either untouched (still restorable) or gone with at most a "missing" record to forget.
            self.assertTrue(item is None or item["state"] in ("intact", "missing"), f"step {n}: {item}")
            if item and item["state"] == "missing":
                quarantine.forget(ident)
            if not crashed:
                break
            n += 1
        self.assertGreaterEqual(n, 3)


if __name__ == "__main__":
    unittest.main()
