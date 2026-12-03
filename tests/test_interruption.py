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
        """Every process is gone. The user starts Nestsweep.exe, or exe.old if that is all there is.
        Returns the version that ended up running from the main path."""
        st = updater.State(store)
        if self.cur.exists():
            exe = str(self.cur)
        else:
            self.assertTrue(self.old.exists(), "no Nestsweep left to start")
            exe = str(self.old)
        version = TO if Path(exe).read_bytes() == NEW else FROM
        base = self.common_patches(version, exe) + [mock.patch.object(common, "process_state", return_value="gone")]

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

    def test_moved_install_does_not_block_updates(self):
        store = {"update_pending": {"txn": "t", "from": FROM, "to": TO, "exe": str(self.tmp / "gone" / "Nestsweep.exe"),
                                    "old": str(self.tmp / "gone" / "Nestsweep.exe.old"), "phase": "launched",
                                    "time": 0.0}}
        self.cur.write_bytes(OLD)
        self.assertFalse(self.preflight_blocks(store))

    def test_unrecorded_old_copy_is_kept_and_reported(self):
        self.cur.write_bytes(OLD)
        self.old.write_bytes(b"MZ something we can't identify")
        with self.assertRaises(RuntimeError) as e:
            self.run_patched(self.common_patches(FROM, str(self.cur)),
                             lambda: updater.install(self.info, state=updater.State({})))
        self.assertIn("Nestsweep.exe.old", str(e.exception))
        self.assertTrue(self.old.exists())


class QuarantineInterruptionTest(unittest.TestCase):
    """Delete for good, killed at every step; and the states a record can be in."""
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.appdir = self.home / "AppData" / "Local" / "Nestsweep"
        self.appdir.mkdir(parents=True)
        for p in (mock.patch.dict(os.environ, {"USERPROFILE": str(self.home)}),
                  mock.patch.object(common, "APP_DIR", self.appdir), mock.patch.object(common, "journal_add")):
            p.start()
            self.addCleanup(p.stop)
        self.item = self.home / "AppData" / "Roaming" / "Vendor"

    def make_entry(self):
        self.item.mkdir(parents=True, exist_ok=True)
        for i in range(4):
            (self.item / f"f{i}.dat").write_bytes(b"x" * 10)
        (self.item / "sub").mkdir(exist_ok=True)
        (self.item / "sub" / "deep.dat").write_bytes(b"y")
        return quarantine.move_in(str(self.item), "Vendor", "folder")

    def listed(self, ident):
        return next((i for i in quarantine.list_items() if i["id"] == ident), None)

    def reset(self):
        root = quarantine.user_root()
        if root.exists():
            shutil.rmtree(root)
        if self.item.exists():
            shutil.rmtree(self.item)

    def test_every_crash_point_of_a_purge(self):
        n = 1
        while True:
            self.reset()
            ident = self.make_entry()["id"]
            crash = CrashAt(n)

            def counted(fn):
                def inner(*a, **k):
                    crash.step()
                    return fn(*a, **k)
                return inner
            real_unlink = os.unlink
            patches = [mock.patch.object(quarantine.os, "remove", counted(os.remove)),
                       mock.patch.object(quarantine.os, "replace", counted(os.replace)),
                       mock.patch.object(safety.os, "rename", counted(os.rename)),
                       mock.patch.object(shutil.os, "unlink", counted(real_unlink)),
                       mock.patch.object(shutil.os, "rmdir", counted(os.rmdir))]
            for p in patches:
                p.start()
            try:
                quarantine.purge(ident)
                crashed = False
            except Crash:
                crashed = True
            finally:
                for p in patches:
                    p.stop()
            label = f"purge crash at step {n}"
            item = self.listed(ident)
            if item is not None:
                if item["state"] == "intact":
                    self.assertTrue(item["restorable"], label)       # nothing deleted yet
                    stored = quarantine.user_root() / ident / "Vendor"
                    self.assertEqual(len(list(stored.rglob("*.dat"))), 5, label)
                else:
                    self.assertEqual(item["state"], "purging", label)
                    self.assertFalse(item["restorable"], label)       # never offered as Put back
                    with self.assertRaises(PermissionError):
                        quarantine.restore(ident)
                quarantine.purge(ident)                               # a retry always finishes
                self.assertIsNone(self.listed(ident), label)
            root = quarantine.user_root()
            self.assertEqual(sorted(p.name for p in root.iterdir() if p.name != quarantine.MANIFEST), [], label)
            self.assertFalse(self.item.exists(), label)               # never put back by accident
            if not crashed:
                break
            n += 1
        self.assertGreater(n, 5)

    def test_purge_deletes_the_stored_object_not_whatever_is_at_its_path(self):
        """R4-03: the stored item is replaced by something else after it was checked."""
        entry = self.make_entry()
        stored = Path(entry["stored"])
        imposter = self.home / "imposter"
        imposter.mkdir()
        (imposter / "keep.txt").write_text("mine")
        real_check, calls = quarantine._checked_stored, []

        def swap_after_check(root, e):
            r = real_check(root, e)
            calls.append(1)
            if len(calls) == 2:                    # between the last check and the move
                shutil.move(str(stored), str(self.home / "moved-away"))
                shutil.move(str(imposter), str(stored))
            return r
        with mock.patch.object(quarantine, "_checked_stored", swap_after_check), self.assertRaises(OSError):
            quarantine.purge(entry["id"])
        self.assertEqual((stored / "keep.txt").read_text(), "mine")
        self.assertEqual(len(list((self.home / "moved-away").rglob("*.dat"))), 5)

    def test_partly_purged_item_is_never_offered_as_put_back(self):
        """R4-05"""
        entry = self.make_entry()
        real_rmtree = shutil.rmtree

        def half(path, *a, **k):
            next(iter(sorted(Path(path).rglob("*.dat")))).unlink()
            raise PermissionError("one file is in use")
        with mock.patch.object(quarantine.shutil, "rmtree", half), self.assertRaises(PermissionError):
            quarantine.purge(entry["id"])
        item = self.listed(entry["id"])
        self.assertEqual((item["state"], item["restorable"]), ("purging", False))
        with self.assertRaises(PermissionError):
            quarantine.restore(entry["id"])
        with self.assertRaises(PermissionError):
            quarantine.forget(entry["id"])
        with mock.patch.object(quarantine.shutil, "rmtree", real_rmtree):
            quarantine.purge(entry["id"])
        self.assertIsNone(self.listed(entry["id"]))

    def test_pending_and_missing_records_are_labelled_and_can_only_be_forgotten(self):
        entry = self.make_entry()
        quarantine.restore(entry["id"])
        root = quarantine.user_root()
        rec = dict(entry)
        (root / entry["id"]).mkdir()
        quarantine._save(root, [rec])                     # a record whose move never happened
        self.assertEqual(self.listed(entry["id"])["state"], "pending")
        with self.assertRaises(PermissionError):
            quarantine.restore(entry["id"])
        quarantine.forget(entry["id"])
        self.assertIsNone(self.listed(entry["id"]))
        self.assertTrue(self.item.exists())               # forgetting deletes nothing
        entry = self.make_entry()
        shutil.rmtree(entry["stored"])                    # removed outside Nestsweep
        self.assertEqual(self.listed(entry["id"])["state"], "missing")
        quarantine.forget(entry["id"])

    def test_intact_items_cannot_be_forgotten(self):
        entry = self.make_entry()
        with self.assertRaises(PermissionError):
            quarantine.forget(entry["id"])

    def test_moved_but_unverified_keeps_the_record(self):
        """R4-04: an item that left its place is never silently untracked."""
        real = safety.move_by_handle

        def moved_then_unverified(path, dest, expect=None, is_dir=False):
            real(path, dest, expect, is_dir)
            raise safety.MovedButUnverified(path, dest)
        self.item.mkdir(parents=True)
        with mock.patch.object(safety, "move_by_handle", moved_then_unverified), \
                self.assertRaises(safety.MovedButUnverified):
            quarantine.move_in(str(self.item), "Vendor", "folder")
        items = quarantine.list_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["state"], "intact")


if __name__ == "__main__":
    unittest.main()
