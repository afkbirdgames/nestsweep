"""Regression tests for the v1.0.5 safety remediation (docs/REMEDIATION.md). Each class names the
audit finding it covers. Everything system-facing is mocked; only temp files the tests create are
touched, so these run anywhere CI runs."""
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nestsweep import api, common, custom_clean as cc, driver_updater as du, performance_optimizer as po, \
    quarantine, safety, software_updater as su, startup_manager as sm, uninstaller as un, updater, \
    windows_update  # noqa: E402

JS = (ROOT / "nestsweep" / "ui" / "app.js").read_text(encoding="utf-8")


class FakeWin32:
    """objects: opened path -> (real location, attributes, identity)."""
    def __init__(self, objects):
        self.objects, self.deleted, self.closed = objects, [], 0

    def open(self, path, is_dir):
        if path not in self.objects:
            raise FileNotFoundError(2, "gone")
        return path
    open_meta = open

    def open_folder(self, path):
        return self.open(path, True)

    def attributes(self, h):
        return self.objects[h][1]

    def final_path(self, h):
        return self.objects[h][0]

    def identity(self, h):
        return self.objects[h][2]

    def mark_delete(self, h):
        self.deleted.append(h)

    def close(self, h):
        self.closed += 1


# ---------------------------------------------------------------- NS-03: cleanup plan binding

class CleanupPlanTest(unittest.TestCase):
    B = os.path.normcase(os.path.join(os.sep + "Device", "HarddiskVolume3", "Users", "x", "AppData", "Local", "Temp"))

    def setUp(self):
        self.base = os.path.abspath(os.path.join(tempfile.mkdtemp(), "Temp"))

    def f(self, name, ident, kind="file"):
        return cc.Finding("t", kind, os.path.join(self.base, name), ident[2], self.base, self.B, ident)

    def run_clean(self, fake, findings):
        with mock.patch.object(safety, "_win32", lambda: fake), mock.patch.object(cc, "_still_safe", lambda f: True), \
                mock.patch.object(common, "journal_add"):
            return cc.clean(findings)

    def test_only_unchanged_approved_files_are_deleted(self):
        same, grew, replaced, touched = (1, 10, 5, 100), (1, 11, 9, 100), (1, 99, 5, 100), (1, 12, 5, 200)
        objs = {os.path.abspath(self.base): (self.B, safety.FILE_ATTRIBUTE_DIRECTORY, (1, 1, 0, 0))}
        for name, ident in (("a.tmp", same), ("b.tmp", grew), ("c.tmp", replaced), ("d.tmp", touched)):
            objs[os.path.join(self.base, name)] = (os.path.join(self.B, name), 0, ident)
        planned = [self.f("a.tmp", same), self.f("b.tmp", (1, 11, 5, 100)), self.f("c.tmp", (1, 13, 5, 100)),
                   self.f("d.tmp", (1, 12, 5, 100))]
        fake = FakeWin32(objs)
        stats = self.run_clean(fake, planned)
        self.assertEqual(fake.deleted, [os.path.join(self.base, "a.tmp")])
        self.assertEqual((stats["files"], stats["changed"]), (1, 3))

    def test_unidentified_items_are_never_deleted(self):
        objs = {os.path.join(self.base, "a.tmp"): (os.path.join(self.B, "a.tmp"), 0, (1, 1, 5, 1))}
        f = cc.Finding("t", "file", os.path.join(self.base, "a.tmp"), 5, self.base, self.B, None)
        fake = FakeWin32(objs)
        stats = self.run_clean(fake, [f])
        self.assertEqual((fake.deleted, stats["errors"]), ([], 1))

    def test_folder_identity_ignores_its_last_write_time(self):
        self.assertTrue(safety.same_identity((1, 5, 0, 100), (1, 5, 0, 999), is_dir=True))
        self.assertFalse(safety.same_identity((1, 5, 0, 100), (1, 6, 0, 100), is_dir=True))
        self.assertFalse(safety.same_identity((1, 5, 0, 100), (1, 5, 0, 999), is_dir=False))
        self.assertFalse(safety.same_identity(None, (1, 5, 0, 100), is_dir=False))

    def test_clean_uses_the_approved_plan_and_never_rescans(self):
        a = api.Api()
        f1 = cc.Finding("r1", "file", "x", 1, "b", "B", (1, 1, 1, 1))
        f2 = cc.Finding("r2", "file", "y", 1, "b", "B", (1, 2, 1, 1))
        with mock.patch.object(cc, "analyse", return_value=[f1, f2]), mock.patch.object(cc, "running_blockers", return_value={}), \
                mock.patch.object(common, "setting_set"):
            plan = a.cc_analyse(["r1", "r2"])["data"]["plan"]
        got = {}
        with mock.patch.object(cc, "analyse", side_effect=AssertionError("re-scanned")), \
                mock.patch.object(cc, "running_blockers", return_value={}), mock.patch.object(common, "setting_set"), \
                mock.patch.object(cc, "clean", side_effect=lambda fs, progress=None: got.setdefault("fs", fs) and {"files": 0}):
            r = a.cc_clean(plan, ["r1", "r9"])           # r9 was never analysed: ignored
            self.assertTrue(r["ok"], r)
            self.assertEqual(got["fs"], [f1])
            again = a.cc_clean(plan, ["r1"])             # a plan is used once
        self.assertEqual(again["kind"], "ChangedError")

    def test_expired_plan_is_refused(self):
        a = api.Api()
        a._plans["p"] = {"findings": [], "ids": ["r1"], "time": time.time() - api.PLAN_LIFETIME - 1}
        with mock.patch.object(cc, "clean", side_effect=AssertionError("cleaned")):
            self.assertEqual(a.cc_clean("p", ["r1"])["kind"], "ChangedError")

    def test_custom_temp_folders_are_never_bulk_cleaned(self):
        local = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
            self.assertTrue(cc._temp_base_ok("%TEMP%", os.path.join(local, "Temp")))
            for other in (os.path.join(tempfile.mkdtemp(), "Temp"), os.path.join(local, "Documents", "Temp"), local):
                self.assertFalse(cc._temp_base_ok("%TEMP%", other), other)
            self.assertTrue(cc._temp_base_ok("%WinDir%\\Temp", "anything"))      # not a %TEMP% rule
        if os.name == "nt":
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}):
                self.assertTrue(cc._temp_base_ok("%TMP%", os.path.join(local, "Temp", "2")))   # RDP session

    @unittest.skipUnless(os.name == "nt", "Windows profile layout")
    def test_temp_redirected_into_documents_is_refused(self):
        docs = os.path.join(os.environ["USERPROFILE"], "Documents", "Project", "Temp")
        self.assertFalse(safety.cleanup_base_ok(docs))
        self.assertTrue(safety.cleanup_base_ok(os.path.join(os.environ["LOCALAPPDATA"], "Temp")))


# ---------------------------------------------------------------- NS-04, NS-15: Recycle Bin and honest results

class RecycleBinTest(unittest.TestCase):
    def fake_shell(self, hr=0):
        shell = mock.Mock()
        shell.SHEmptyRecycleBinW.return_value = hr
        return mock.patch.object(cc, "ctypes", mock.Mock(windll=mock.Mock(shell32=shell))), shell

    def test_only_the_contents_the_user_saw_are_emptied(self):
        p, shell = self.fake_shell()
        with p, mock.patch.object(cc, "recycle_bin_info", return_value={"items": 5, "bytes": 900}), \
                mock.patch.object(common, "journal_add"):
            with self.assertRaises(cc.ChangedError):
                cc.empty_recycle_bin(4, 900)               # one more item was deleted since
            shell.SHEmptyRecycleBinW.assert_not_called()
            self.assertEqual(cc.empty_recycle_bin(5, 900), {"items": 5, "bytes": 900})
            shell.SHEmptyRecycleBinW.assert_called_once()

    def test_windows_failure_is_reported_not_counted(self):
        p, _ = self.fake_shell(hr=-2147418113)            # E_UNEXPECTED
        with p, mock.patch.object(cc, "recycle_bin_info", return_value={"items": 5, "bytes": 900}), \
                mock.patch.object(common, "journal_add") as j, self.assertRaises(OSError):
            cc.empty_recycle_bin(5, 900)
        j.assert_not_called()

    def test_failed_actions_raise(self):
        with mock.patch.object(common, "run", return_value=mock.Mock(returncode=1, stdout="denied", stderr="")), \
                self.assertRaises(OSError):
            cc._run_action("CleanDNSCache")
        user32 = mock.Mock()
        user32.OpenClipboard.return_value = 0
        with mock.patch.object(cc, "ctypes", mock.Mock(windll=mock.Mock(user32=user32))), self.assertRaises(OSError):
            cc._run_action("CleanClipboard")
        with self.assertRaises(NotImplementedError):
            cc._run_action("EmptyRecycleBin")                   # never available as a rule action

    def test_no_bulk_selector_can_reach_it(self):
        self.assertNotIn("windows.recyclebin", (ROOT / "nestsweep" / "rules.ini").read_text(encoding="utf-8"))
        self.assertIn('"rb-empty": rbEmpty', JS)
        body = JS.split("async function rbEmpty()")[1].split("\n  }\n")[0]
        self.assertIn('call("rb_empty", rb.items, rb.bytes)', body)


# ---------------------------------------------------------------- NS-16: dialogs

class DialogTest(unittest.TestCase):
    def test_dialogs_open_on_the_safe_button_and_hold_focus(self):
        m = JS.split("function openModal(")[1].split("\n  }\n")[0]
        self.assertIn("$(cancel ? '[data-r=\"0\"]' : '[data-r=\"1\"]', scrim).focus()", m)
        self.assertIn('aria-labelledby="${hid}"', m)
        self.assertIn('e.key === "Tab"', m)
        self.assertIn("before.focus", m)
        self.assertNotIn("focusCancel", JS)

    def test_destructive_confirmations_are_marked_danger(self):
        clean = JS.split("async function ccClean()")[1].split("\n  }\n")[0]
        self.assertIn('confirm: "Clean", danger: true', clean)

    def test_sensitive_startup_items_need_explicit_confirmation(self):
        item = sm.StartupItem("i", "windows_service", "Realtek Audio Service", "ra.exe", "Realtek", "", True)
        a = api.Api()
        a._cache["sm"] = {"i": item}
        with mock.patch.object(sm, "disabled_by_nestsweep", return_value=False), \
                mock.patch.object(sm, "live", return_value=item), \
                mock.patch.object(sm, "set_enabled") as se:
            r = a.sm_set_enabled("i", False)
            self.assertEqual(r["kind"], "PermissionError")
            se.assert_not_called()
            self.assertTrue(a.sm_set_enabled("i", False, True)["ok"])

    def test_sensitivity_is_judged_on_the_live_entry(self):
        """R2-05 remainder: the list said "Updater", Windows now says it's the audio service."""
        listed = sm.StartupItem("i", "windows_service", "Vendor Updater", "ra.exe", "Vendor", "", True)
        now = sm.StartupItem("i", "windows_service", "Realtek Audio Service", "ra.exe", "Realtek", "", True)
        a = api.Api()
        a._cache["sm"] = {"i": listed}
        with mock.patch.object(sm, "disabled_by_nestsweep", return_value=False), \
                mock.patch.object(sm, "live", return_value=now), mock.patch.object(sm, "set_enabled") as se:
            self.assertEqual(a.sm_set_enabled("i", False)["kind"], "PermissionError")
        se.assert_not_called()


# ---------------------------------------------------------------- NS-12: the backend gate

class PolicyGateTest(unittest.TestCase):
    def api(self, info):
        a = api.Api()
        a._update = info
        return a

    def test_required_update_blocks_changes_in_the_backend(self):
        a = self.api({"required": True, "latest": "1.0.6"})
        with mock.patch.object(common, "FROZEN", True), mock.patch.object(po, "sleep") as sl, \
                mock.patch.object(un, "remove_leftovers") as rl:
            self.assertEqual(a.po_sleep(["x"])["kind"], "UpdateRequired")
            self.assertEqual(a.un_remove_leftovers([])["kind"], "UpdateRequired")
            self.assertEqual(a.rb_empty(1, 1)["kind"], "UpdateRequired")
            self.assertEqual(a.cc_clean("p", ["x"])["kind"], "UpdateRequired")
        sl.assert_not_called()
        rl.assert_not_called()

    def test_recovery_stays_available(self):
        a = self.api({"required": True, "latest": "1.0.6"})
        with mock.patch.object(common, "FROZEN", True), mock.patch.object(po, "wake", return_value={"restored": 1, "failed": []}), \
                mock.patch.object(quarantine, "restore", return_value="C:\\x"):
            self.assertTrue(a.po_wake(["p"])["ok"])
            self.assertTrue(a.qu_restore("q")["ok"])

    def test_switching_on_only_counts_as_undo_if_nestsweep_switched_it_off(self):
        a = self.api({"required": True})
        item = sm.StartupItem("i", "startup_app", "Tool", "t.exe", "", "", False)
        a._cache["sm"] = {"i": item}
        live = sm.StartupItem("i", "startup_app", "Tool", "t.exe", "", "", False)
        with mock.patch.object(common, "FROZEN", True), mock.patch.object(sm, "set_enabled"), \
                mock.patch.object(sm, "live", return_value=live):
            with mock.patch.object(sm, "disabled_by_nestsweep", return_value=False):
                self.assertEqual(a.sm_set_enabled("i", True)["kind"], "UpdateRequired")
            with mock.patch.object(sm, "disabled_by_nestsweep", return_value=True):
                self.assertTrue(a.sm_set_enabled("i", True)["ok"])

    def test_undo_is_checked_against_the_live_entry(self):
        # NS-12/NS-16: the cached scan isn't enough; the entry read now must still match and be off.
        a = self.api({"required": True})
        a._cache["sm"] = {"i": sm.StartupItem("i", "startup_app", "Tool", "t.exe", "", "", False)}
        for now, kind in ((None, "RuntimeError"), (sm.StartupItem("i", "startup_app", "Tool", "other.exe", "", "", False), "RuntimeError"),
                          (sm.StartupItem("i", "startup_app", "Tool", "t.exe", "", "", True), "UpdateRequired")):
            with mock.patch.object(common, "FROZEN", True), mock.patch.object(sm, "set_enabled") as se, \
                    mock.patch.object(sm, "live", return_value=now), \
                    mock.patch.object(sm, "disabled_by_nestsweep", return_value=True):
                self.assertEqual(a.sm_set_enabled("i", True)["kind"], kind, now)
            se.assert_not_called()

    def test_entry_is_rechecked_right_before_writing(self):
        """R2-05 (round 4): a replacement between the check and the write is refused."""
        item = sm.StartupItem("i", "startup_app", "Tool", "t.exe", "", "", True, True,
                              {"kind": "reg", "hive": 1, "key": "k", "view": 0, "approved": "Run", "value": "Tool"})
        swapped = sm.StartupItem("i", "startup_app", "Tool", "evil.exe", "", "", True)
        with mock.patch.object(sm, "live", return_value=swapped), mock.patch.object(sm, "_set_approved") as w, \
                mock.patch.object(common, "journal_add") as j, self.assertRaises(RuntimeError):
            sm.set_enabled(item, False, expect_command="t.exe")
        w.assert_not_called()
        j.assert_not_called()

    def test_first_change_waits_for_the_update_check(self):
        a = api.Api()
        with mock.patch.object(common, "FROZEN", True), \
                mock.patch.object(updater, "check", return_value={"required": True}) as chk:
            self.assertEqual(a.po_sleep([])["kind"], "UpdateRequired")
        chk.assert_called_once()

    def test_one_change_at_a_time(self):
        a = self.api({"required": False})
        a._change_lock.acquire()
        try:
            self.assertEqual(a.po_sleep([])["kind"], "BusyError")
        finally:
            a._change_lock.release()

    def test_every_changing_endpoint_is_gated(self):
        changing = {"cc_clean", "rb_empty", "un_uninstall", "un_remove_leftovers", "qu_purge", "po_sleep", "su_update",
                    "du_update"}
        recovery = {"qu_restore", "po_wake", "po_wake_all", "du_backup", "du_restore"}
        for name in changing:
            self.assertEqual(getattr(getattr(api.Api, name), "__wrapped__")._changes, "change", name)
        for name in recovery:
            self.assertEqual(getattr(getattr(api.Api, name), "__wrapped__")._changes, "recovery", name)

    def test_failed_install_does_not_unlock_the_ui(self):
        self.assertNotIn("S.update.required = false", JS)


# ---------------------------------------------------------------- NS-02, NS-05, NS-14: uninstaller

class UninstallerTest(unittest.TestCase):
    SW = un.Software("HKCU:0:x", "Tool", "1", "Acme", "", "", 0, "uninstall.exe", "", False, "HKCU\\Software\\x", 0)

    def test_per_user_uninstallers_never_run_elevated(self):
        for sw in (self.SW, un.Software("appx:p", "App", "1", "MS", "", "", 0, "", "", True)):
            with mock.patch.object(common, "is_admin", return_value=True), \
                    mock.patch.object(un.subprocess, "Popen") as popen, mock.patch.object(common, "powershell") as ps, \
                    self.assertRaises(PermissionError):
                un.run_uninstaller(sw)
            popen.assert_not_called()
            ps.assert_not_called()

    def test_leftovers_need_success_and_verified_removal(self):
        ok = {"tracked": True, "helpers_unknown": False}
        cases = [({"code": 0, "helpers_running": True, **ok}, "absent"), ({"code": 3010, "helpers_running": False, **ok}, "absent"),
                 ({"code": 1, "helpers_running": False, **ok}, "absent"), ({"code": 0, "helpers_running": False, **ok}, "present"),
                 ({"code": 0, "helpers_running": False, **ok}, "unknown")]
        for result, state in cases:
            with mock.patch.object(un, "registration_state", return_value=state):
                self.assertIsNotNone(un.outcome(self.SW, result), (result, state))
        with mock.patch.object(un, "registration_state", return_value="absent"):
            self.assertIsNone(un.outcome(self.SW, {"code": 0, "helpers_running": False, **ok}))

    def test_unreadable_registration_is_not_taken_as_removed(self):
        with mock.patch.object(un.winreg, "OpenKey", side_effect=PermissionError(5, "denied")):
            self.assertEqual(common.reg_key_state(un.winreg.HKEY_CURRENT_USER, "x"), "unknown")
        with mock.patch.object(un.winreg, "OpenKey", side_effect=FileNotFoundError(2, "gone")):
            self.assertEqual(common.reg_key_state(un.winreg.HKEY_CURRENT_USER, "x"), "absent")

    def test_folders_move_only_as_the_reviewed_object(self):
        folder = un.Leftover("folder", "C:\\Program Files\\Tool", {"ident": [1, 2], "program": "Tool", "size": 5})
        unknown = un.Leftover("folder", "C:\\Program Files\\Other", {"program": "Other"})
        lnk = un.Leftover("shortcut", "C:\\x\\Tool.lnk", {"ident": [1, 3, 9, 9], "program": "Tool"})
        with mock.patch.object(safety, "is_reparse", return_value=False), \
                mock.patch.object(safety, "is_protected_dir", return_value=False), \
                mock.patch.object(safety, "is_inside_windows", return_value=False), \
                mock.patch.object(quarantine, "move_in") as move, mock.patch.object(common, "journal_add"):
            stats = un.remove_leftovers([folder, unknown, lnk])
        self.assertEqual(stats["removed"], 2)
        self.assertEqual(len(stats["errors"]), 1)                 # never identified: left alone
        self.assertEqual([c.kwargs["expect"] for c in move.call_args_list], [[1, 3, 9, 9], [1, 2]])

    def test_replaced_folder_or_changed_service_is_left_alone(self):
        folder = un.Leftover("folder", "C:\\Program Files\\Tool", {"ident": [1, 2], "program": "Tool", "size": 5})
        svc = un.Leftover("service", "ToolSvc", {"loc": "C:\\Program Files\\Tool", "image": "C:\\Program Files\\Tool\\svc.exe"})
        with mock.patch.object(safety, "is_reparse", return_value=False), \
                mock.patch.object(safety, "is_protected_dir", return_value=False), \
                mock.patch.object(safety, "is_inside_windows", return_value=False), \
                mock.patch.object(safety, "is_critical_service", return_value=False), \
                mock.patch.object(common, "reg_values", return_value={"ImagePath": ("C:\\Evil\\x.exe", 1)}), \
                mock.patch.object(safety, "move_by_handle", side_effect=safety.ChangedSinceScan("replaced")), \
                mock.patch.object(quarantine, "_root_for", return_value=Path(tempfile.mkdtemp())), \
                mock.patch.object(quarantine, "_drive", return_value="c:"), \
                mock.patch.object(common, "run") as run, mock.patch.object(common, "journal_add"):
            stats = un.remove_leftovers([folder, svc])
        self.assertEqual(stats["removed"], 0)
        self.assertEqual(len(stats["errors"]), 2)
        run.assert_not_called()

    def test_only_the_registered_install_folder_is_pre_ticked(self):
        src = Path(un.__file__).read_text(encoding="utf-8")
        found = src.split("def find_leftovers")[1].split("def _maybe_shared")[0]
        self.assertEqual(found.count('"suggested": True'), 0)
        self.assertIn('{"view": 0, "suggested": False}', found)
        self.assertIn('Leftover("shortcut", lnk, {"suggested": False', found)


class QuarantineTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.app = self.home / "AppData" / "Local" / "Nestsweep"
        self.app.mkdir(parents=True)
        for p in (mock.patch.dict(os.environ, {"USERPROFILE": str(self.home)}), mock.patch.object(common, "APP_DIR", self.app),
                  mock.patch.object(common, "journal_add")):
            p.start()
            self.addCleanup(p.stop)
        self.item = self.home / "AppData" / "Roaming" / "Tool"
        (self.item / "presets").mkdir(parents=True)
        (self.item / "presets" / "mine.json").write_text("precious")

    def test_moved_aside_then_put_back_intact(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder", 8)
        self.assertFalse(self.item.exists())
        self.assertEqual([x["id"] for x in quarantine.list_items()["items"]], [e["id"]])
        quarantine.restore(e["id"])
        self.assertEqual((self.item / "presets" / "mine.json").read_text(), "precious")
        self.assertEqual(quarantine.list_items()["items"], [])

    def test_restore_never_overwrites(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        self.item.mkdir(parents=True)
        with self.assertRaises(FileExistsError):
            quarantine.restore(e["id"])

    def test_purge_removes_only_its_own_slot(self):
        f = self.item / "presets" / "mine.json"
        e = quarantine.move_in(str(f), "Tool", "shortcut", expect=list(safety.file_identity(str(f))))
        keep = quarantine.user_root() / "other.txt"
        keep.write_text("x")
        quarantine.purge(e["id"])
        self.assertFalse(Path(e["stored"]).exists())
        self.assertTrue(keep.exists())

    def test_folders_are_never_purged(self):
        """Round 6: recursive permanent deletion is not offered in 1.0.5."""
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        with self.assertRaises(PermissionError):
            quarantine.purge(e["id"])
        self.assertEqual((Path(e["stored"]) / "presets" / "mine.json").read_text(), "precious")
        item = quarantine.list_items()["items"][0]
        self.assertEqual((item["restorable"], item["deletable"], item["showable"]), (True, False, True))

    def test_tampered_record_cant_point_outside(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        root = quarantine.user_root()
        entries = json.loads((root / quarantine.MANIFEST).read_text())
        victim = self.home / "victim"
        victim.mkdir()
        entries[0]["stored"] = str(victim)
        (root / quarantine.MANIFEST).write_text(json.dumps(entries))
        with self.assertRaises(PermissionError):
            quarantine.purge(e["id"])
        self.assertTrue(victim.exists())

    def test_machine_items_need_admin(self):
        outside = Path(tempfile.mkdtemp()) / "Tool"
        outside.mkdir()
        with mock.patch.object(common, "is_admin", return_value=False), self.assertRaises(PermissionError):
            quarantine.move_in(str(outside), "Tool", "folder")
        self.assertTrue(outside.exists())


# ---------------------------------------------------------------- NS-06: Sleep and Startup recovery

class SleepRecoveryTest(unittest.TestCase):
    def prog(self):
        e1 = po.Entry("service:A", "service", "A", "C:\\P\\a.exe", {"start": 2})
        e2 = po.Entry("service:B", "service", "B", "C:\\P\\b.exe", {"start": 2})
        return po.Program("p", "Prog", "C:\\P", "found", "high", [e1, e2], [])

    def test_recovery_record_is_written_before_anything_changes(self):
        order = []
        with mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(po, "_capture", return_value={"origStartType": 2, "origRunning": False}), \
                mock.patch.object(common, "journal_add", side_effect=lambda *a: order.append("journal") or 7), \
                mock.patch.object(common, "journal_note"), \
                mock.patch.object(po, "_disable_entry", side_effect=lambda e, o: order.append("disable " + e.name)):
            r = po.sleep(self.prog())
        self.assertEqual(order, ["journal", "disable A", "disable B"])
        self.assertEqual(r["disabled"], 2)

    def test_failed_service_start_keeps_the_record_open(self):
        e = po.Entry("service:A", "service", "A", "C:\\P\\a.exe", {"start": 2})
        row = {"id": 1, "data": json.dumps({"orig": [{"entry": e.__dict__, "orig": {"origStartType": 2, "origRunning": True}}]})}
        with mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(common, "journal_open", return_value=[row]), \
                mock.patch.object(common, "reg_key_state", return_value="present"), \
                mock.patch.object(common, "reg_values", return_value={"Start": (4, 4), "ImagePath": ("x", 1)}), \
                mock.patch.object(safety, "is_critical_service", return_value=False), \
                mock.patch.object(po.winreg, "OpenKey", mock.MagicMock()), mock.patch.object(po.winreg, "SetValueEx"), \
                mock.patch.object(po, "_service_start", return_value=2), \
                mock.patch.object(common, "run", return_value=mock.Mock(returncode=1058)), \
                mock.patch.object(common, "journal_mark_reverted") as mark:
            r = po.wake("p")
        self.assertEqual(r["restored"], 0)
        self.assertEqual(len(r["failed"]), 1)
        mark.assert_not_called()

    def test_startup_record_is_closed_only_after_the_change_sticks(self):
        item = sm.StartupItem("s", "windows_service", "Svc", "x", "", "", False, True, {"kind": "service", "service": "Svc", "start": 2})
        with mock.patch.object(common, "reg_values", return_value={"Start": (3, 4)}), \
                mock.patch.object(safety, "is_critical_service", return_value=False), \
                mock.patch.object(common, "journal_open", return_value=[{"id": 9, "data": json.dumps({"start": 2})}]), \
                mock.patch.object(sm.winreg, "OpenKey", side_effect=PermissionError(5, "denied")), \
                mock.patch.object(common, "journal_mark_reverted") as mark, self.assertRaises(PermissionError):
            sm.set_enabled(item, True)
        mark.assert_not_called()


# ---------------------------------------------------------------- NS-13: WinGet

class WingetTest(unittest.TestCase):
    TABLE = ("Name      Id            Version Available Source\n"
             "-------------------------------------------------\n"
             "Some App  Acme.SomeApp  1.0     1.2       winget\n")

    def test_english_table_parses(self):
        rows = su._parse_winget_table(self.TABLE)
        self.assertEqual((rows[0]["Id"], rows[0]["Available"]), ("Acme.SomeApp", "1.2"))

    def test_translated_table_is_an_error_not_no_updates(self):
        de = self.TABLE.replace("Version Available Source", "Version Verfügbar Quelle")
        with self.assertRaises(su.UnreadableOutput):
            su._parse_winget_table(de)

    def test_install_pins_the_reviewed_version_and_source(self):
        p = su.Product("Acme.SomeApp", "Some App", "1.0", "1.2", "winget")
        with mock.patch.object(su, "winget_path", return_value="winget.exe"), \
                mock.patch.object(common, "run", return_value=mock.Mock(returncode=0, stdout="ok")) as run, \
                mock.patch.object(common, "journal_add"):
            su.update([p])
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("--version") + 1], "1.2")
        self.assertEqual(cmd[cmd.index("--source") + 1], "winget")

    def test_elevated_winget_never_uses_the_user_writable_alias(self):
        pf = tempfile.mkdtemp()
        pkg = os.path.join(pf, "WindowsApps", "Microsoft.DesktopAppInstaller_1")
        os.makedirs(pkg)
        Path(pkg, "winget.exe").write_bytes(b"MZ")
        with mock.patch.dict(os.environ, {"ProgramW6432": pf, "ProgramFiles": pf}), \
                mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(common, "powershell_json", return_value=[{"InstallLocation": pkg}]):
            self.assertEqual(su.winget_path(), os.path.join(pkg, "winget.exe"))
        with mock.patch.dict(os.environ, {"ProgramW6432": pf, "ProgramFiles": pf}), \
                mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(common, "powershell_json", return_value=[{"InstallLocation": tempfile.mkdtemp()}]):
            self.assertIsNone(su.winget_path())


# ---------------------------------------------------------------- NS-07, NS-08, NS-09, NS-15: drivers

def dev(i, cls="Display", inf="oem5.inf", hw="PCI\\VEN_1&DEV_2", date="2025-01-01"):
    return du.Device(f"PCI\\{i}", f"Device {i}", cls, "Vendor", "1.0", date, inf, [hw + "&SUBSYS_" + i, hw])


UPD = {"Id": "11111111-2222-3333-4444-555555555555", "Rev": 3, "DriverHardwareID": "PCI\\VEN_1&DEV_2",
       "DriverVerDate": "2026-01-01", "DriverClass": "Display", "Title": "Vendor display driver"}


class DriverScopeTest(unittest.TestCase):
    def test_unknown_dates_are_never_newer(self):
        self.assertFalse(du._is_newer("2026-01-01", ""))
        self.assertFalse(du._is_newer("", "2020-01-01"))
        self.assertTrue(du._is_newer("2026-01-01", "2025-12-31"))

    def test_package_touching_any_ineligible_device_is_not_offered(self):
        devs = [dev("1"), dev("2", cls="USB")]
        with mock.patch.object(du, "scan_devices", return_value=devs), \
                mock.patch.object(windows_update, "search", return_value=[UPD]), mock.patch.object(du, "_attach_backups"):
            got = du.scan()
        self.assertTrue(all(d.update is None for d in got))

    def test_every_affected_device_is_listed(self):
        devs = [dev("1"), dev("2")]
        with mock.patch.object(du, "scan_devices", return_value=devs), \
                mock.patch.object(windows_update, "search", return_value=[UPD]), mock.patch.object(du, "_attach_backups"):
            got = du.scan()
        self.assertEqual(sorted(got[0].affected), ["PCI\\1", "PCI\\2"])

    def test_scan_failure_is_reported(self):
        notes = []
        with mock.patch.object(du, "scan_devices", return_value=[dev("1")]), \
                mock.patch.object(windows_update, "search", side_effect=RuntimeError("0x8024402C")):
            du.scan(notes=notes)
        self.assertTrue(notes and "0x8024402C" in notes[0])

    def picked(self, *devs):
        d = devs[0]
        d.update, d.affected = UPD, [x.id for x in devs]
        return d

    def run_update(self, picked, live, restore_point=True, backup=None):
        with mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(du, "scan_devices", return_value=live), \
                mock.patch.object(du, "create_restore_point"), \
                mock.patch.object(du, "backup", side_effect=backup or (lambda d, r: d.name)), \
                mock.patch.object(windows_update, "install", return_value=[{"Id": UPD["Id"], "Rev": 3}]) as inst, \
                mock.patch.object(common, "journal_add"):
            return du.update([picked], restore_point), inst

    def test_exact_revision_installed_after_backing_up_every_affected_device(self):
        a, b = dev("1"), dev("2")
        backed = []
        res, inst = self.run_update(self.picked(a, b), [a, b], backup=lambda d, r: backed.append(d.id))
        inst.assert_called_once_with([(UPD["Id"], 3)])
        self.assertEqual(sorted(backed), ["PCI\\1", "PCI\\2"])

    def test_device_set_changed_since_scan_is_skipped(self):
        a, b, c = dev("1"), dev("2"), dev("3")
        res, inst = self.run_update(self.picked(a, b), [a, b, c])
        inst.assert_not_called()
        self.assertTrue(res["skipped"])

    def test_one_failed_backup_blocks_the_shared_package(self):
        a, b = dev("1"), dev("2")

        def backup(d, r):
            if d.id == "PCI\\2":
                raise RuntimeError("export failed")
        res, inst = self.run_update(self.picked(a, b), [a, b], backup=backup)
        inst.assert_not_called()

    def test_built_in_driver_needs_the_restore_point(self):
        a = dev("1", inf="display.inf")
        res, inst = self.run_update(self.picked(a), [a], restore_point=False)
        inst.assert_not_called()
        res, inst = self.run_update(self.picked(a), [a], restore_point=True)
        inst.assert_called_once()

    def test_install_validates_ids_and_revisions(self):
        with mock.patch.object(common, "is_admin", return_value=True):
            for bad in ([("not-a-guid", 1)], [(UPD["Id"], -1)], [(UPD["Id"], "1")], []):
                with self.assertRaises(ValueError):
                    windows_update.install(bad)


class DriverRestoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.zip = self.dir / "b.zip"
        self.zip.write_bytes(b"PK backup")
        sha = du._sha256(self.zip)
        self.info = {"file": "b.zip", "device_id": "PCI\\1", "sha256": sha, "driver_version": "1.0", "inf_file": "x.inf"}
        for p in (mock.patch.object(du, "BACKUP_DIR", self.dir), mock.patch.object(common, "is_admin", return_value=True),
                  mock.patch.object(du, "_known_backups", return_value={"b.zip": self.info}),
                  mock.patch.object(du, "_force_install", side_effect=AssertionError("installed"))):
            p.start()
            self.addCleanup(p.stop)

    def test_restore_refuses_without_trusted_permissions(self):
        with mock.patch.object(safety, "driver_area_trusted", return_value=False), self.assertRaises(PermissionError):
            du.restore(dev("1"), "b.zip")

    def test_restore_refuses_when_another_device_shares_the_hardware_id(self):
        a, b = dev("1"), dev("2")
        b.hardware_ids = [a.hardware_ids[0]]
        (self.dir / "b.zip.json").write_text(json.dumps({"sha256": self.info["sha256"]}))
        with mock.patch.object(safety, "driver_area_trusted", return_value=True), \
                mock.patch.object(safety, "admin_only", return_value=True), \
                mock.patch.object(du, "scan_devices", return_value=[a, b]), \
                self.assertRaisesRegex(PermissionError, "share this"):
            du.restore(a, "b.zip")

    def test_restore_refuses_a_digest_mismatch_with_the_admin_side_record(self):
        (self.dir / "b.zip.json").write_text(json.dumps({"sha256": "0" * 64}))
        with mock.patch.object(safety, "driver_area_trusted", return_value=True), \
                mock.patch.object(safety, "admin_only", return_value=True), \
                mock.patch.object(du, "scan_devices", return_value=[dev("1")]), \
                self.assertRaisesRegex(PermissionError, "changed since it was made"):
            du.restore(dev("1"), "b.zip")

    def test_restore_refuses_backup_files_others_can_change(self):
        # NS-09: the archive and its record are checked themselves, not just their folders.
        (self.dir / "b.zip.json").write_text(json.dumps({"sha256": self.info["sha256"]}))
        weak = {str(self.zip): True, str(self.dir / "b.zip.json"): False}
        with mock.patch.object(safety, "driver_area_trusted", return_value=True), \
                mock.patch.object(safety, "admin_only", side_effect=lambda p: weak.get(p, True)), \
                mock.patch.object(du, "scan_devices", return_value=[dev("1")]), \
                self.assertRaisesRegex(PermissionError, "record can be changed"):
            du.restore(dev("1"), "b.zip")

    def test_restore_needs_an_explicit_choice(self):
        with self.assertRaises(ValueError):
            du.restore(dev("1"), "")
        self.assertIn('call("du_restore", d.id, file)', JS)
        self.assertIn('id="duBackup"', JS)


# ---------------------------------------------------------------- NS-11, NS-18, NS-19: release pipeline

class ReleasePipelineTest(unittest.TestCase):
    WF = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")

    def test_published_releases_are_never_rebuilt_or_replaced(self):
        on = self.WF.split("\non:")[1].split("\nconcurrency:")[0]
        self.assertNotIn("release:", on)
        self.assertNotIn("workflow_dispatch", on)
        self.assertNotIn("softprops/action-gh-release", self.WF)
        self.assertIn("--draft", self.WF)
        # NEW-04: never upload into an existing release, so there is no check-then-replace race
        self.assertNotIn("--clobber", self.WF)
        self.assertNotIn("gh release upload", self.WF)
        self.assertIn("already exists", self.WF)

    def test_build_inputs_are_hash_checked_and_attested(self):
        self.assertIn("--require-hashes", self.WF)
        self.assertIn("attest-build-provenance", self.WF)
        lock = (ROOT / "requirements-build.lock").read_text(encoding="utf-8")
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            m = re.match(r"([A-Za-z0-9_.-]+)==([\w.]+)", line)
            if m:
                name = re.sub(r"[-_.]+", "-", m.group(1).lower())
                self.assertRegex(lock, rf"(?m)^{re.escape(name)}=={re.escape(m.group(2))} \\$", name)

    def test_no_signing_key_material_in_ci_or_repo(self):
        self.assertNotIn("PRIVATE KEY", self.WF)
        for p in ROOT.rglob("*"):
            if p.is_file() and ".git" not in p.parts and p.suffix in (".pem", ".key"):
                self.fail(f"key file in repo: {p}")

    def test_notices_cover_every_bundled_package(self):
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8").lower()
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            m = re.match(r"([A-Za-z0-9_.-]+)==", line)
            if m:
                self.assertIn(m.group(1).lower().replace("-", "_"), notices.replace("-", "_"), m.group(1))
        spec = (ROOT / "nestsweep.spec").read_text(encoding="utf-8")
        for name in ('"LICENSE"', '"THIRD_PARTY_NOTICES.md"', "THIRD_PARTY_LICENSES.txt"):
            self.assertIn(name, spec)
        self.assertTrue((ROOT / "third_party_licenses" / "proxy_tools.txt").is_file())

    def test_notices_are_actually_generated_from_the_installed_packages(self):
        try:
            import importlib.metadata as md
            md.distribution("pywebview")
            md.distribution("pyinstaller")
        except Exception:
            self.skipTest("bundled packages aren't installed here (CI installs them)")
        from tools import gen_notices
        out = Path(tempfile.mkdtemp()) / "THIRD_PARTY_LICENSES.txt"
        with mock.patch.object(gen_notices, "OUT", out):
            self.assertEqual(gen_notices.main(), 0)
        text = out.read_text(encoding="utf-8")
        for name in ("pywebview", "cryptography", "proxy_tools", "pyinstaller"):
            self.assertIn(name.lower(), text.lower())

    def test_local_build_cannot_checksum_a_stale_exe(self):
        ps = (ROOT / "build.ps1").read_text(encoding="utf-8")
        self.assertIn("$LASTEXITCODE -ne 0", ps)
        self.assertIn("Remove-Item -Recurse -Force dist", ps)
        self.assertLess(ps.index("check_release.py"), ps.index("Get-FileHash"))

    def test_release_gate(self):
        from tools import check_release
        with mock.patch.object(updater, "PUBLIC_KEYS", {}):
            self.assertTrue(any("PUBLIC_KEYS" in p for p in check_release.problems("v" + updater.__version__)))
            self.assertTrue(any("doesn't match" in p for p in check_release.problems("v9.9.9")))
            self.assertEqual(check_release.problems(""), [])        # version files agree
        exe = Path(tempfile.mkdtemp()) / "Nestsweep.exe"
        exe.write_bytes(b"MZ")
        old = time.time() - 3600
        os.utime(exe, (old, old))
        with mock.patch.object(check_release, "_file_version", return_value=updater.__version__):
            self.assertTrue(any("stale" in p for p in check_release.problems("", str(exe), time.time())))

    def test_signing_tool_round_trip(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from tools import release_sign
        tmp = Path(tempfile.mkdtemp())
        priv = Ed25519PrivateKey.generate()
        key = tmp / "k.pem"
        key.write_bytes(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.BestAvailableEncryption(b"correct horse battery")))
        raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        exe = tmp / "Nestsweep.exe"
        exe.write_bytes(b"MZ" + os.urandom(1_500_000))
        keys = {updater.key_id(raw): base64.b64encode(raw).decode()}
        sha = __import__("hashlib").sha256(exe.read_bytes()).hexdigest()
        commit = "a" * 40
        sign = ["sign", "--exe", str(exe), "--version", "1.0.5", "--key", str(key), "--commit", commit,
                "--expect-sha256", sha]
        checked = []

        def attest(path, version, c):
            checked.append((Path(path), Path(path).read_bytes(), c))
            return True, ""
        with mock.patch.object(updater, "PUBLIC_KEYS", keys), \
                mock.patch.object(release_sign.getpass, "getpass", return_value="correct horse battery") as pw, \
                mock.patch.object(release_sign, "exe_version", return_value="1.0.5"), \
                mock.patch.object(release_sign, "attestation_ok", side_effect=attest):
            self.assertEqual(release_sign.main(sign), 0)
            # R2-06: attestation ran on a private copy of exactly the signed bytes, pinned to the commit
            self.assertNotEqual(checked[0][0], exe)
            self.assertEqual((checked[0][1], checked[0][2]), (exe.read_bytes(), commit))
            self.assertEqual(release_sign.main(sign[:-4] + ["--commit", "v1.0.5"] + sign[-2:]), 1)
            self.assertEqual(release_sign.main(["verify", "--manifest", str(tmp / updater.MANIFEST_ASSET), "--exe", str(exe)]), 0)
            # NEW-10: every provenance check fails closed, before the key's passphrase is even asked
            pw.reset_mock()
            self.assertEqual(release_sign.main(sign[:-1] + ["0" * 64]), 1)
            with mock.patch.object(release_sign, "exe_version", return_value="1.0.4"):
                self.assertEqual(release_sign.main(sign), 1)
            with mock.patch.object(release_sign, "attestation_ok", return_value=(False, "wrong commit")):
                self.assertEqual(release_sign.main(sign), 1)
            pw.assert_not_called()
            with self.assertRaises(SystemExit):
                release_sign.main(sign[:-2])                 # --expect-sha256 is mandatory
            exe.write_bytes(exe.read_bytes() + b"x")
            self.assertEqual(release_sign.main(["verify", "--manifest", str(tmp / updater.MANIFEST_ASSET), "--exe", str(exe)]), 1)


# ---------------------------------------------------------------- round 2 (re-audit NEW-01..NEW-11)

class QuarantineTrustTest(unittest.TestCase):
    """NEW-01: records are trusted only as far as they can be checked."""
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.app = self.home / "AppData" / "Local" / "Nestsweep"
        self.app.mkdir(parents=True)
        for p in (mock.patch.dict(os.environ, {"USERPROFILE": str(self.home)}), mock.patch.object(common, "APP_DIR", self.app),
                  mock.patch.object(common, "journal_add")):
            p.start()
            self.addCleanup(p.stop)
        self.item = self.home / "AppData" / "Roaming" / "Tool"
        self.item.mkdir(parents=True)
        (self.item / "a.txt").write_text("mine")

    def edit(self, **changes):
        root = quarantine.user_root()
        entries = json.loads((root / quarantine.MANIFEST).read_text())
        entries[0].update(changes)
        (root / quarantine.MANIFEST).write_text(json.dumps(entries))

    def test_record_must_name_its_own_slot(self):
        a = quarantine.move_in(str(self.item), "Tool", "folder")
        other = self.home / "AppData" / "Roaming" / "Other"
        other.mkdir()
        b = quarantine.move_in(str(other), "Other", "folder")
        self.edit(stored=b["stored"])                      # a's record now points at b's item
        with self.assertRaises(PermissionError):
            quarantine.purge(a["id"])
        self.assertTrue(Path(b["stored"]).exists())

    def test_replaced_item_is_neither_restored_nor_purged(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        stored = Path(e["stored"])
        imposter = stored.parent / "imposter"
        imposter.mkdir()                                   # exists alongside, so a different object
        __import__("shutil").rmtree(stored)
        imposter.rename(stored)                            # same path, different object
        for op in (quarantine.restore, quarantine.purge):
            with self.assertRaises(PermissionError):
                op(e["id"])
        self.assertTrue(stored.exists())

    def test_restore_destination_must_belong_to_this_quarantine(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        outside = Path(tempfile.mkdtemp()) / "Tool"
        self.edit(original=str(outside))                   # a user record pointing outside the profile
        with mock.patch.object(quarantine, "_checked_stored", return_value=Path(e["stored"])), \
                self.assertRaises(PermissionError):
            quarantine.restore(e["id"])
        self.assertFalse(outside.exists())

    def test_restore_refuses_a_linked_folder_on_the_way(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        roaming = self.home / "AppData" / "Roaming"
        target = Path(tempfile.mkdtemp())
        roaming.rename(self.home / "AppData" / "RoamingReal")
        try:
            os.symlink(target, roaming, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("can't create a link here")
        with self.assertRaises(PermissionError):
            quarantine.restore(e["id"])
        self.assertEqual(list(target.iterdir()), [])

    def test_bad_ids_and_untrusted_machine_quarantine_are_refused(self):
        with self.assertRaises(FileNotFoundError):
            quarantine.restore("../../x")
        mroot = Path(tempfile.mkdtemp())
        (mroot / quarantine.MANIFEST).write_text(json.dumps([{"id": "0123456789ab", "original": "x", "stored": "y",
                                                              "kind": "folder"}]))
        with mock.patch.object(quarantine, "machine_root", return_value=mroot), \
                mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(safety, "quarantine_area_trusted", return_value=False), \
                self.assertRaises(PermissionError):
            quarantine.purge("0123456789ab")


class AreaTrustTest(unittest.TestCase):
    """NEW-05: a quarantined folder containing a link can't strand driver backups."""
    def setUp(self):
        self.pd = Path(tempfile.mkdtemp())
        for p in (mock.patch.dict(os.environ, {"ProgramData": str(self.pd)}),
                  mock.patch.object(safety, "admin_only", return_value=True)):
            p.start()
            self.addCleanup(p.stop)
        self.root = self.pd / "Nestsweep"
        (self.root / "DriverBackups").mkdir(parents=True)
        (self.root / "Quarantine" / "0123456789ab" / "App").mkdir(parents=True)

    def link(self, at):
        try:
            os.symlink(tempfile.mkdtemp(), at, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("can't create a link here")

    def test_link_inside_quarantine_payload_leaves_drivers_trusted(self):
        self.link(self.root / "Quarantine" / "0123456789ab" / "App" / "cache")
        self.assertTrue(safety.driver_area_trusted())
        self.assertTrue(safety.quarantine_area_trusted())

    def test_link_inside_driver_backups_is_refused(self):
        self.link(self.root / "DriverBackups" / "x")
        self.assertFalse(safety.driver_area_trusted())

    def test_our_folder_with_loosened_permissions_is_not_hidden(self):
        with mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(safety, "_acl_facts", return_value={"owner": "S-1-5-32-544", "writers": ["S-1-5-32-545"]}), \
                mock.patch.object(safety, "admin_only", return_value=False), self.assertRaises(PermissionError):
            safety.secure_machine_root()
        self.assertTrue(self.root.exists())                # left where it is, backups included

    def test_folder_that_isnt_ours_is_moved_aside(self):
        with mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(safety, "_acl_facts", return_value={"owner": "S-1-5-21-1-2-3-1001", "writers": []}), \
                mock.patch.object(common, "run", return_value=mock.Mock(returncode=0, stdout="")):
            safety.secure_machine_root()
        self.assertTrue(any(p.name.startswith("Nestsweep.untrusted-") for p in self.pd.iterdir()))


class DriverRound2Test(unittest.TestCase):
    def test_identical_devices_are_each_listed(self):
        """NEW-06: same-name devices are all shown, by instance."""
        a, b = dev("1"), dev("2")
        b.name = a.name
        a.affected = [a.id, b.id]
        x = api.Api()
        x._cache["du"] = {a.id: a, b.id: b}
        got = x._affected_json(a)
        self.assertEqual(len(got), 2)
        self.assertTrue(all(g["label"] for g in got))
        self.assertNotIn("n !== d.name", JS)

    def test_devices_rechecked_after_backups(self):
        a, b = dev("1"), dev("2")
        a.update, a.affected = UPD, [a.id, b.id]
        changed = dev("2")
        changed.driver_version = "9.9"
        with mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(du, "scan_devices", side_effect=[[a, b], [a, changed]]), \
                mock.patch.object(du, "create_restore_point"), mock.patch.object(du, "backup"), \
                mock.patch.object(windows_update, "install") as inst, mock.patch.object(common, "journal_add"):
            res = du.update([a])
        inst.assert_not_called()
        self.assertTrue(any("changed during the backup" in m for m in res["skipped"]))

    def test_restore_needs_the_device_connected_now(self):
        d = Path(tempfile.mkdtemp())
        z = d / "b.zip"
        z.write_bytes(b"PK")
        info = {"file": "b.zip", "device_id": "PCI\\1", "sha256": du._sha256(z), "driver_version": "1.0"}
        (d / "b.zip.json").write_text(json.dumps({"sha256": info["sha256"]}))
        with mock.patch.object(du, "BACKUP_DIR", d), mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(du, "_known_backups", return_value={"b.zip": info}), \
                mock.patch.object(safety, "driver_area_trusted", return_value=True), \
                mock.patch.object(safety, "admin_only", return_value=True), \
                mock.patch.object(du, "_force_install", side_effect=AssertionError("installed")):
            absent = dev("1")
            absent.present = False
            for live in ([dev("2")], [absent]):              # not listed, or listed but not connected
                with mock.patch.object(du, "scan_devices", return_value=live), self.assertRaises(FileNotFoundError):
                    du.restore(dev("1"), "b.zip")

    def test_old_backup_without_admin_record_needs_admin_only_file(self):
        d = Path(tempfile.mkdtemp())
        z = d / "b.zip"
        z.write_bytes(b"PK")
        info = {"file": "b.zip", "device_id": "PCI\\1", "sha256": du._sha256(z), "driver_version": "1.0"}
        with mock.patch.object(du, "BACKUP_DIR", d), mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(du, "_known_backups", return_value={"b.zip": info}), \
                mock.patch.object(safety, "driver_area_trusted", return_value=True), \
                mock.patch.object(safety, "admin_only", return_value=False), \
                mock.patch.object(du, "_force_install", side_effect=AssertionError("installed")), \
                self.assertRaises(PermissionError):
            du.restore(dev("1"), "b.zip")

    def test_partial_results_are_not_green(self):
        self.assertIn("const asked = res.requested || 0;", JS)
        self.assertIn("ok === asked", JS)


class CleanupRound2Test(unittest.TestCase):
    def test_registry_target_changed_after_analysis_is_left_alone(self):
        """NEW-08: registry findings carry a fingerprint too."""
        f = cc.Finding("r", "reg", "HKCU\\Software\\X", ident=("reg", "before"))
        with mock.patch.object(common, "reg_export", return_value=Path("x.reg")), \
                mock.patch.object(cc, "reg_fingerprint", return_value="after"), \
                mock.patch.object(common, "reg_delete_tree") as rm, mock.patch.object(common, "journal_add"):
            stats = cc.clean([f])
        rm.assert_not_called()
        self.assertEqual(stats["changed"], 1)

    def fake_registry(self, tree):
        """tree: path -> {"vals": {name: data}, "subs": [names]}; returns patches for winreg calls."""
        log = {"deleted_vals": [], "deleted_keys": []}

        class Key:
            def __init__(self, path):
                if path not in tree:
                    raise FileNotFoundError(path)
                self.path = path

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass
        w = cc.winreg
        return log, [
            mock.patch.object(w, "OpenKey", side_effect=lambda root, path, *a: Key(path)),
            mock.patch.object(w, "QueryInfoKey", side_effect=lambda k: (len(tree[k.path]["subs"]), len(tree[k.path]["vals"]), 0)),
            mock.patch.object(w, "EnumValue", side_effect=lambda k, i: (lambda n: (n, tree[k.path]["vals"][n], 1))(sorted(tree[k.path]["vals"])[i])),
            mock.patch.object(w, "EnumKey", side_effect=lambda k, i: sorted(tree[k.path]["subs"])[i]),
            mock.patch.object(w, "QueryValueEx", side_effect=lambda k, n: (tree[k.path]["vals"][n], 1) if n in tree[k.path]["vals"] else (_ for _ in ()).throw(FileNotFoundError(n))),
            mock.patch.object(w, "DeleteValue", side_effect=lambda k, n: (log["deleted_vals"].append((k.path, n)), tree[k.path]["vals"].pop(n))),
            mock.patch.object(w, "DeleteKey", side_effect=lambda root, path: log["deleted_keys"].append(path)),
        ]

    def run_patches(self, patches, fn):
        for p in patches:
            p.start()
        try:
            return fn()
        finally:
            for p in patches:
                p.stop()

    def test_only_approved_unchanged_values_are_deleted(self):
        """NEW-08 (round 4): added *and rewritten* values survive, and so does their key."""
        tree = {"K": {"vals": {"a": 1}, "subs": ["S"]}, "K\\S": {"vals": {"b": 2, "c": 3}, "subs": []}}
        log, patches = self.fake_registry(tree)

        def go():
            snap = cc.reg_snapshot(0, "K")
            tree["K\\S"]["vals"]["late"] = 9              # added after approval
            tree["K\\S"]["vals"]["c"] = 4                 # rewritten after approval
            return cc._delete_snapshot(0, "K", snap)
        kept = self.run_patches(patches, go)
        self.assertEqual(sorted(log["deleted_vals"]), [("K", "a"), ("K\\S", "b")])
        self.assertEqual(log["deleted_keys"], [])
        self.assertEqual(kept, 1)

    def test_fingerprint_comes_from_the_same_read_and_sees_changes(self):
        tree = {"K": {"vals": {"a": 1}, "subs": ["S"]}, "K\\S": {"vals": {"b": "x"}, "subs": []}}
        log, patches = self.fake_registry(tree)

        def go():
            before = cc.reg_fingerprint(cc.reg_snapshot(0, "K"))
            tree["K\\S"]["vals"]["b"] = "y"
            return before, cc.reg_fingerprint(cc.reg_snapshot(0, "K"))
        before, after = self.run_patches(patches, go)
        self.assertNotEqual(before, after)

    def test_keys_are_never_deleted_even_when_emptied(self):
        """Round 5: an emptied key stays (a value added between the check and DeleteKey would be lost)."""
        tree = {"K": {"vals": {"a": 1}, "subs": ["S"]}, "K\\S": {"vals": {"b": 2}, "subs": []}}
        log, patches = self.fake_registry(tree)
        self.run_patches(patches, lambda: cc._delete_snapshot(0, "K", self.run_patches(
            self.fake_registry(tree)[1], lambda: cc.reg_snapshot(0, "K"))))
        self.assertEqual(sorted(log["deleted_vals"]), [("K", "a"), ("K\\S", "b")])
        self.assertEqual(log["deleted_keys"], [])
        self.assertNotIn("DeleteKey", Path(cc.__file__).read_text(encoding="utf-8"))

    def test_file_delete_handle_shuts_out_writers(self):
        w = object.__new__(safety._Win32)
        calls = []
        w._open = lambda path, access, share, flags: calls.append(share) or 1
        w.open("x", False)
        w.open("d", True)
        self.assertFalse(calls[0] & safety._Win32.SHARE_WRITE)     # file: no concurrent writers
        self.assertTrue(calls[1] & safety._Win32.SHARE_WRITE)

    def test_recycle_bin_wording_promises_only_what_is_checked(self):
        body = JS.split("async function rbEmpty()")[1].split("\n  }\n")[0]
        self.assertIn("deletes everything in it at that moment", body)


class StartupRound2Test(unittest.TestCase):
    def item(self, cmd="tool.exe"):
        return sm.StartupItem("i", "startup_app", "Tool", cmd, "", "", False, True,
                              {"kind": "reg", "hive": 1, "key": "k", "view": 0, "approved": "Run", "value": "Tool"})

    def test_record_is_written_before_the_change(self):
        order = []
        with mock.patch.object(common, "journal_add", side_effect=lambda *a: order.append("journal") or 1), \
                mock.patch.object(common, "journal_note", side_effect=lambda *a: order.append("done")), \
                mock.patch.object(sm, "_set_approved", side_effect=lambda *a: order.append("change")):
            sm.set_enabled(self.item(), False)
        self.assertEqual(order, ["journal", "change", "done"])

    def rows(self, *rows):
        db = mock.MagicMock()
        db.__enter__.return_value.execute.return_value.fetchall.return_value = [
            {"action": a, "data": json.dumps(d)} for a, d in rows]
        return mock.patch.object(common, "db", return_value=db)

    def test_undo_is_bound_to_the_same_entry(self):
        was = {"name": "Tool", "command": "tool.exe", "detail": {"kind": "reg"}}
        with self.rows(("disable", was)):
            self.assertTrue(sm.disabled_by_nestsweep(self.item()))
            self.assertFalse(sm.disabled_by_nestsweep(self.item("evil.exe")))   # same name, other program

    def test_a_failed_undo_can_be_retried(self):
        was = {"name": "Tool", "command": "tool.exe", "detail": {"kind": "reg"}}
        with self.rows(("enable", dict(was, v=2)), ("disable", was)):         # newest first; enable never finished
            self.assertTrue(sm.disabled_by_nestsweep(self.item()))
        with self.rows(("enable", dict(was, v=2, done=True)), ("disable", was)):
            self.assertFalse(sm.disabled_by_nestsweep(self.item()))

    def test_legacy_enable_rows_count_as_finished(self):
        # R2-05: rows from before 1.0.5 were written only after a successful change.
        was = {"name": "Tool", "command": "tool.exe", "detail": {"kind": "reg"}}
        with self.rows(("enable", was), ("disable", was)):
            self.assertFalse(sm.disabled_by_nestsweep(self.item()))

    def test_unreadable_service_is_not_counted_restored(self):
        e = po.Entry("service:A", "service", "A", "x", {"start": 2})
        with mock.patch.object(common, "reg_key_state", return_value="unknown"), self.assertRaises(RuntimeError):
            po._restore_entry(e, {"origStartType": 2, "origRunning": False})

    def test_service_that_stops_right_after_starting_is_not_restored(self):
        e = po.Entry("service:A", "service", "A", "x", {"start": 2})
        with mock.patch.object(common, "reg_key_state", return_value="present"), \
                mock.patch.object(common, "reg_values", return_value={"Start": (4, 4)}), \
                mock.patch.object(safety, "is_critical_service", return_value=False), \
                mock.patch.object(po.winreg, "OpenKey", mock.MagicMock()), mock.patch.object(po.winreg, "SetValueEx"), \
                mock.patch.object(po, "_service_start", return_value=2), \
                mock.patch.object(common, "run", return_value=mock.Mock(returncode=0)), \
                mock.patch.object(po, "_service_running", return_value=False), mock.patch.object(po, "_sleep"), \
                self.assertRaises(RuntimeError):
            po._restore_entry(e, {"origStartType": 2, "origRunning": True})


class UninstallRound2Test(unittest.TestCase):
    def test_unlistable_processes_are_unknown_not_empty(self):
        with mock.patch.object(common, "run", return_value=mock.Mock(returncode=1, stdout="")):
            self.assertIsNone(un._helpers())

    def test_untracked_or_unlistable_uninstall_never_leads_to_leftovers(self):
        # R2-04: both sides failing can't cancel out into "finished".
        with mock.patch.object(un, "registration_state", return_value="absent"):
            for result in ({"code": 0, "helpers_running": False, "tracked": False, "helpers_unknown": False},
                           {"code": 0, "helpers_running": False, "tracked": True, "helpers_unknown": True},
                           {"code": 0, "helpers_running": False}):
                self.assertIsNotNone(un.outcome(UninstallerTest.SW, result), result)

    def test_job_handles_are_closed(self):
        src = Path(un.__file__).read_text(encoding="utf-8")
        run = src.split("def run_uninstaller")[1].split("def outcome")[0]
        self.assertIn("job.close()", run.split("finally:")[-1])
        self.assertIn("k.CloseHandle(h)", src.split("def track")[1].split("def ")[0])

    def test_uninstaller_children_are_tracked_from_the_start(self):
        src = Path(un.__file__).read_text(encoding="utf-8").split("def run_uninstaller")[1].split("def outcome")[0]
        self.assertIn("creationflags=0x00000004", src)                  # suspended until it's in the job
        self.assertLess(src.index("_Job.track(proc)"), src.index("_resume(proc)"))
        self.assertIn("job.active()", src)


class WingetRound2Test(unittest.TestCase):
    def test_no_source_means_no_install(self):
        p = su.Product("Acme.App", "App", "1.0", "1.2", "")
        with mock.patch.object(su, "winget_path", return_value="winget.exe"), \
                mock.patch.object(common, "run") as run, mock.patch.object(common, "journal_add"):
            su.update([p])
        run.assert_not_called()
        self.assertEqual(p.status, "failed")

    def test_failed_scan_is_an_error_even_with_a_table(self):
        out = WingetTest.TABLE
        with mock.patch.object(su, "winget_available", return_value=True), mock.patch.object(su, "winget_path", return_value="w"), \
                mock.patch.object(common, "run", return_value=mock.Mock(returncode=2, stdout=out, stderr="")), \
                mock.patch.object(common, "setting_get", return_value={}), self.assertRaises(RuntimeError):
            su.scan_apps()

    def test_same_id_from_two_sources_is_left_out(self):
        out = WingetTest.TABLE + "Some App  Acme.SomeApp  1.0     1.3       msstore\n"
        notes = []
        with mock.patch.object(su, "winget_available", return_value=True), mock.patch.object(su, "winget_path", return_value="w"), \
                mock.patch.object(common, "run", return_value=mock.Mock(returncode=0, stdout=out, stderr="")), \
                mock.patch.object(common, "setting_get", return_value={}):
            self.assertEqual(su.scan_apps(notes), [])
        self.assertTrue(notes)


class UpdateUiRound2Test(unittest.TestCase):
    def test_known_required_update_stays_visible_with_a_real_retry(self):
        """NEW-07"""
        bar = JS.split("function renderUpdateBar()")[1].split("\n  }\n")[0]
        self.assertIn("u.required && !u.available", bar)
        self.assertIn("data-update-check", bar)
        self.assertIn('call("update_status", true)', JS.split("data-update-check]")[1])

    def test_failed_check_is_retried_by_the_backend(self):
        a = api.Api()
        a._update = {"required": True, "available": False, "error": "offline", "_at": time.time() - 120}
        with mock.patch.object(updater, "check", return_value={"required": True, "available": True}) as chk:
            self.assertTrue(a._update_info()["available"])
        chk.assert_called_once()

    def test_healthy_only_after_a_successful_start(self):
        """NEW-02"""
        boot = JS.split("async function boot()")[1].split("\n  }\n")[0]
        self.assertIn('started.every((r) => r.status === "fulfilled")', boot)
        self.assertLess(boot.index("started.every"), boot.index('call("app_ready")'))

    def test_one_dialog_at_a_time(self):
        """NEW-11"""
        self.assertIn("const run = modalQueue.then(() => openModal(opts));", JS)

    def test_no_update_attempt_while_elevated(self):
        self.assertIn("S.info.admin ? \" Open Nestsweep normally", JS)


# ---------------------------------------------------------------- round 3 (re-audit R2-01..R2-07)

class RulesHealthTest(unittest.TestCase):
    def test_missing_or_empty_rules_are_an_error(self):
        """R2-01: an empty list must never look like a working Cleanup page."""
        tmp = Path(tempfile.mkdtemp())
        with self.assertRaises(FileNotFoundError):
            cc.load_rules(tmp / "missing.ini")
        (tmp / "empty.ini").write_text("[Rule Vars]\nX=y\n")
        with self.assertRaises(ValueError):
            cc.load_rules(tmp / "empty.ini")

    def test_a_build_missing_its_rules_never_acknowledges(self):
        a = api.Api()
        with mock.patch.object(cc, "RULES_FILE", Path(tempfile.mkdtemp()) / "rules.ini"), \
                mock.patch.object(updater, "acknowledge") as ack, mock.patch.object(updater, "recover") as rec, \
                mock.patch.object(updater, "recover_unhealthy", return_value=False):
            r = a.app_ready()
            self.assertFalse(r["ok"])
            self.assertFalse(a.cc_rules()["ok"])
        ack.assert_not_called()
        rec.assert_not_called()

    def test_healthy_build_acknowledges(self):
        a = api.Api()
        with mock.patch.object(updater, "acknowledge") as ack, mock.patch.object(updater, "recover"), \
                mock.patch.object(updater, "retire_legacy_old"):
            self.assertTrue(a.app_ready()["ok"])
        ack.assert_called_once()


class QuarantineRound3Test(unittest.TestCase):
    """R2-03 and NEW-01 (round 3): the record, with identity, exists before anything moves."""
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.app = self.home / "AppData" / "Local" / "Nestsweep"
        self.app.mkdir(parents=True)
        for p in (mock.patch.dict(os.environ, {"USERPROFILE": str(self.home)}), mock.patch.object(common, "APP_DIR", self.app),
                  mock.patch.object(common, "journal_add")):
            p.start()
            self.addCleanup(p.stop)
        self.item = self.home / "AppData" / "Roaming" / "Tool"
        self.item.mkdir(parents=True)

    def test_identity_is_recorded_before_the_move(self):
        seen = {}
        real = safety.move_by_handle

        def spy(path, dest, expect=None, is_dir=False):
            seen["records"] = json.loads((quarantine.user_root() / quarantine.MANIFEST).read_text())
            return real(path, dest, expect, is_dir)
        with mock.patch.object(safety, "move_by_handle", spy):
            e = quarantine.move_in(str(self.item), "Tool", "folder")
        self.assertEqual(seen["records"][0]["ident"], e["ident"])
        self.assertTrue(e["ident"])
        quarantine.restore(e["id"])                       # usable straight away
        self.assertTrue(self.item.exists())

    def test_failed_move_leaves_no_record_and_reports_failure(self):
        with mock.patch.object(safety, "move_by_handle", side_effect=OSError("in use")), self.assertRaises(OSError):
            quarantine.move_in(str(self.item), "Tool", "folder")
        self.assertEqual(json.loads((quarantine.user_root() / quarantine.MANIFEST).read_text()), [])
        self.assertTrue(self.item.exists())

    def test_records_of_moves_that_never_happened_are_pruned(self):
        root = quarantine.user_root()
        root.mkdir(parents=True)
        (root / "0123456789ab").mkdir()
        still_there = self.home / "AppData" / "Roaming" / "X"       # the move never happened
        still_there.mkdir(parents=True)
        (root / quarantine.MANIFEST).write_text(json.dumps([{"id": "0123456789ab", "original": str(still_there),
                                                             "kind": "folder", "stored": str(root / "0123456789ab" / "X")}]))
        quarantine.move_in(str(self.item), "Tool", "folder")
        ids = [x["id"] for x in json.loads((root / quarantine.MANIFEST).read_text())]
        self.assertNotIn("0123456789ab", ids)
        self.assertFalse((root / "0123456789ab").exists())

    def test_destination_through_a_link_is_refused(self):
        real = Path(tempfile.mkdtemp())
        link = self.home / "linked"
        try:
            os.symlink(real, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("can't create a link here")
        f = self.home / "a.txt"
        f.write_text("x")
        with self.assertRaises(safety.ChangedSinceScan):
            safety.move_by_handle(str(f), str(link / "a.txt"))
        self.assertEqual(list(real.iterdir()), [])

    def test_interrupted_purge_keeps_the_item_listed(self):
        """R3-05: a purge that fails leaves the item where it was, intact and listed."""
        f = self.item / "Tool.lnk"
        f.write_bytes(b"L\0\0\0 shortcut")
        e = quarantine.move_in(str(f), "Tool", "shortcut", expect=list(safety.file_identity(str(f))))
        with mock.patch.object(quarantine, "_delete_file_bound", side_effect=PermissionError(32, "in use")), \
                self.assertRaises(PermissionError):
            quarantine.purge(e["id"])
        items = quarantine.list_items()["items"]
        self.assertEqual([(x["id"], x["state"], x["restorable"]) for x in items], [(e["id"], "intact", True)])
        quarantine.purge(e["id"])                          # retry works
        self.assertEqual(quarantine.list_items()["items"], [])

    def test_pruning_only_ever_removes_the_records_own_slot(self):
        """R3-02: a stale record can't make Nestsweep remove a folder elsewhere."""
        root = quarantine.user_root()
        root.mkdir(parents=True, exist_ok=True)
        victim = Path(tempfile.mkdtemp()) / "Empty"
        victim.mkdir()
        (root / "0123456789ab").mkdir()
        # Malformed records (no original, no kind, an id that isn't one): the manifest is damaged,
        # nothing is moved and nothing is removed (round 8).
        (root / quarantine.MANIFEST).write_text(json.dumps([
            {"id": "0123456789ab", "stored": str(victim / "gone")},
            {"id": "../../escape", "stored": str(victim / "gone2")}]))
        with self.assertRaises(quarantine.QuarantineDamaged):
            quarantine.move_in(str(self.item), "Tool", "folder")
        self.assertTrue(victim.exists() and self.item.exists() and (root / "0123456789ab").exists())
        # A well-formed record whose stored path points outside: pruned, and only its own slot goes.
        still_there = self.home / "AppData" / "Roaming" / "Y"
        still_there.mkdir(parents=True)
        (root / quarantine.MANIFEST).write_text(json.dumps([
            {"id": "0123456789ab", "original": str(still_there), "kind": "folder", "stored": str(victim / "gone")}]))
        quarantine.move_in(str(self.item), "Tool", "folder")
        self.assertTrue(victim.exists())
        self.assertFalse((root / "0123456789ab").exists())


class Round3MiscTest(unittest.TestCase):
    def test_unreadable_owner_never_moves_our_folder_aside(self):
        """NEW-05 (round 3)"""
        pd = Path(tempfile.mkdtemp())
        (pd / "Nestsweep" / "DriverBackups").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"ProgramData": str(pd)}), mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(safety, "_acl_facts", side_effect=RuntimeError("access denied")), \
                self.assertRaises(PermissionError):
            safety.secure_machine_root()
        self.assertEqual([p.name for p in pd.iterdir()], ["Nestsweep"])

    def test_service_that_runs_briefly_then_exits_is_not_restored(self):
        """NS-06 (round 3)"""
        e = po.Entry("service:A", "service", "A", "x", {"start": 2})
        with mock.patch.object(common, "reg_key_state", return_value="present"), \
                mock.patch.object(common, "reg_values", return_value={"Start": (4, 4)}), \
                mock.patch.object(safety, "is_critical_service", return_value=False), \
                mock.patch.object(po.winreg, "OpenKey", mock.MagicMock()), mock.patch.object(po.winreg, "SetValueEx"), \
                mock.patch.object(po, "_service_start", return_value=2), \
                mock.patch.object(common, "run", return_value=mock.Mock(returncode=0)), \
                mock.patch.object(po, "_service_running", side_effect=[True, False]), mock.patch.object(po, "_sleep"), \
                self.assertRaisesRegex(RuntimeError, "stopped again"):
            po._restore_entry(e, {"origStartType": 2, "origRunning": True})

    def test_whole_task_definition_is_compared(self):
        """NS-05 (round 3): extra actions, triggers or account changes are caught, not just the program."""
        src = Path(un.__file__).read_text(encoding="utf-8")
        removal = src.split('if lo.kind == "task":')[1].split('elif lo.kind == "service":')[0]
        self.assertIn("Export-ScheduledTask", removal.split("NS_DIGEST")[0])
        self.assertIn('"digest": lo.detail.get("digest", "")', removal)
        # NS-05 (round 4): ownership and digest come from one read of the same exported XML
        self.assertIn("powershell_json(_TASK_READ)", src.split("def find_leftovers")[1])
        self.assertIn("GetBytes($x)", un._TASK_READ)

    def test_every_task_action_must_belong_to_the_program(self):
        """R4-06: a task is a candidate only if all of its actions are programs inside the install folder."""
        loc = os.path.abspath("/apps/Tool")
        inside, outside = os.path.join(loc, "upd.exe"), os.path.abspath("/elsewhere/other.exe")
        ok = un.task_commands({"Actions": 2, "Exec": f'"{inside}"\n{os.path.join(loc, "b.exe")}'}, loc)
        self.assertEqual(len(ok), 2)
        for t in ({"Actions": 2, "Exec": inside},                         # + a mail/message/COM action
                  {"Actions": 2, "Exec": f"{inside}\n{outside}"},          # one program lives elsewhere
                  {"Actions": -1, "Exec": ""},                             # actions couldn't be read
                  {"Actions": 1, "Exec": ""},                              # a COM handler only
                  {"Actions": 1, "Exec": outside}):
            self.assertIsNone(un.task_commands(t, loc), t)

    def test_store_absence_needs_an_explicit_answer(self):
        """R4-07"""
        sw = un.Software(id="appx:Pkg_1.0_x64__abc", name="Pkg", version="", publisher="", install_location="",
                         install_date="", size_bytes=0, uninstall_string="", quiet_uninstall_string="",
                         is_store_app=True)
        for out, want in (("present\r\n", "present"), ("absent", "absent"), ("", "unknown"),
                          ("WARNING: something\nabsent", "unknown"), ("[]", "unknown")):
            with mock.patch.object(common, "powershell", return_value=out):
                self.assertEqual(un.registration_state(sw), want, repr(out))
        with mock.patch.object(common, "powershell", side_effect=RuntimeError("access denied")):
            self.assertEqual(un.registration_state(sw), "unknown")
            self.assertTrue(un.still_installed(sw))

    def test_rename_structure_is_laid_out_by_ctypes(self):
        src = Path(safety.__file__).read_text(encoding="utf-8")
        self.assertIn("class FILE_RENAME_INFO(ctypes.Structure)", src)
        self.assertNotIn('struct.pack("<I4xQI"', src)

    def test_instance_labels_are_unambiguous(self):
        a, b = dev("1"), dev("2")
        b.name = a.name
        a.affected = [a.id, b.id]
        x = api.Api()
        x._cache["du"] = {a.id: a, b.id: b}
        self.assertEqual([g["label"] for g in x._affected_json(a)], [a.id, b.id])

    def test_rerunning_a_tag_build_refuses_instead_of_updating(self):
        vm = (ROOT / "docs" / "VM-TESTING.md").read_text(encoding="utf-8")
        self.assertNotIn("push again: the draft is updated", vm)


# ---------------------------------------------------------------- round 4 (re-audit R3-01..R3-07)

class RenameRound4Test(unittest.TestCase):
    """R3-01: the rename uses an absolute destination (no root handle) and is checked afterwards."""
    def test_windows_path_renames_absolutely_and_verifies(self):
        calls = {}
        src, dst = os.path.abspath("/x/a"), os.path.abspath("/y/b")

        class W:
            def open_for_move(self, p, d): return "h"
            def open_target_folder(self, p): return "hd"
            def open_meta(self, p, d): return "hr"
            def attributes(self, h): return safety.FILE_ATTRIBUTE_DIRECTORY if h == "hd" else 0
            def identity(self, h): return (1, 2, 3, 4)
            def dos_path(self, h): return os.path.dirname(dst) if h == "hd" else dst
            def rename(self, h, *args, **kw): calls["rename"] = (args, kw)
            def close(self, h): pass
        with mock.patch.object(safety.os, "name", "nt"), mock.patch.object(safety, "_win32", lambda: W()), \
                mock.patch.object(safety, "long_path", lambda p: p):
            safety.move_by_handle(src, dst)
        args, kw = calls["rename"]
        self.assertEqual(kw, {})                             # no RootDirectory
        self.assertTrue(args[0].endswith(os.path.basename(dst)) and os.path.isabs(args[0].replace("\\??\\", "")))

    def test_arrival_is_checked(self):
        """R4-04: after the rename, the held handle says where the object is; a mismatch is reported as
        moved-but-unverified, never as an ordinary failure that would suggest nothing moved."""
        class W:
            def open_for_move(self, p, d): return "h"
            def open_target_folder(self, p): return "hd"
            def attributes(self, h): return safety.FILE_ATTRIBUTE_DIRECTORY if h == "hd" else 0
            def identity(self, h): return (1, 2, 3, 4)
            def dos_path(self, h): return os.path.abspath("/y") if h == "hd" else os.path.abspath("/somewhere/else")
            def rename(self, h, *a, **k): pass
            def close(self, h): pass
        with mock.patch.object(safety.os, "name", "nt"), mock.patch.object(safety, "_win32", lambda: W()), \
                mock.patch.object(safety, "long_path", lambda p: p), self.assertRaises(safety.MovedButUnverified) as e:
            safety.move_by_handle(os.path.abspath("/x/a"), os.path.abspath("/y/b"))
        self.assertEqual(e.exception.where, os.path.abspath("/somewhere/else"))

    def test_problems_before_the_rename_are_ordinary_refusals(self):
        class W:
            def open_for_move(self, p, d): return "h"
            def open_target_folder(self, p): return "hd"
            def attributes(self, h): return safety.FILE_ATTRIBUTE_DIRECTORY if h == "hd" else 0
            def identity(self, h): return (9, 9, 9, 9)
            def dos_path(self, h): return os.path.abspath("/y")
            def rename(self, h, *a, **k): raise AssertionError("must not rename")
            def close(self, h): pass
        with mock.patch.object(safety.os, "name", "nt"), mock.patch.object(safety, "_win32", lambda: W()), \
                mock.patch.object(safety, "long_path", lambda p: p), self.assertRaises(safety.ChangedSinceScan):
            safety.move_by_handle(os.path.abspath("/x/a"), os.path.abspath("/y/b"), expect=(1, 2, 3, 4))

    def test_handle_relative_rename_is_no_longer_used(self):
        src = Path(safety.__file__).read_text(encoding="utf-8")
        self.assertNotIn("root=hd", src)


class UpdateOwnershipRound4Test(unittest.TestCase):
    """R3-03: one transaction can never touch another's files."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cur = self.tmp / "Nestsweep.exe"
        self.cur.write_bytes(b"new")
        updater.old_path(self.cur).write_bytes(b"old")
        self.first = {"txn": "first", "from": "1.0.4", "to": updater.__version__, "exe": str(self.cur),
                      "old": str(updater.old_path(self.cur)), "time": 0.0, "phase": "launched",
                      "from_sha256": hashlib.sha256(b"old").hexdigest()}

    def test_commit_and_rollback_check_ownership_before_any_file(self):
        st = updater.State({"update_pending": dict(self.first, txn="second")})
        updater.commit(self.first, st)
        updater.rollback(self.first, None, st, launch=False)
        self.assertTrue(updater.old_path(self.cur).exists())
        self.assertEqual(self.cur.read_bytes(), b"new")
        self.assertEqual(st.get("update_pending")["txn"], "second")

    def test_watcher_acts_on_its_own_copy_of_the_transaction(self):
        st = updater.State({"update_pending": dict(self.first, txn="second")})
        hf = self.tmp / "h.json"
        hf.write_text(json.dumps({"txn": "first", "version": updater.__version__, "pid": 1, "ppid": 1}))
        with mock.patch.object(updater, "health_file", lambda: hf):
            self.assertEqual(updater.watch_new_version(None, st, timeout=5, sleep=lambda s: None, pending=self.first), "ok")
        self.assertTrue(updater.old_path(self.cur).exists())          # "second" owns it now

    def test_no_second_update_while_one_is_unfinished(self):
        st = updater.State({"update_pending": dict(self.first, time=time.time())})
        info = {"available": True, "verified": True, "latest": "9.0.0", "sha256": "a" * 64, "size": 2_000_000,
                "exe_url": updater.RELEASE_DOWNLOAD + "v9.0.0/Nestsweep.exe"}
        with mock.patch.object(common, "FROZEN", True), mock.patch.object(common, "is_admin", return_value=False), \
                mock.patch.object(updater, "_get") as get, self.assertRaises(RuntimeError):
            updater.install(info, state=st)
        get.assert_not_called()

    def test_stale_record_needs_the_watcher_to_be_gone(self):
        rec = dict(self.first, watcher={"pid": 4242, "created": 1})
        st = updater.State({"update_pending": rec})
        with mock.patch.object(common, "process_state", return_value="alive"):
            self.assertIsNotNone(updater.recover(st, healthy=True, exe=str(self.cur), now=lambda: 1e9))
        self.assertTrue(updater.old_path(self.cur).exists())
        with mock.patch.object(common, "process_state", return_value="gone"):
            self.assertIsNone(updater.recover(st, healthy=True, exe=str(self.cur), now=lambda: 1e9))
        self.assertFalse(updater.old_path(self.cur).exists())

    def test_legacy_old_copy_is_retired_only_with_proof(self):
        """R3-07 / R4-08: no transaction AND byte-identical to a published 1.0.3/1.0.4 exe."""
        old = updater.old_path(self.cur)
        legacy = hashlib.sha256(b"old").hexdigest()
        with mock.patch.object(common, "FROZEN", True):
            self.assertFalse(updater.retire_legacy_old(updater.State({}), exe=str(self.cur)))      # unknown file
            with mock.patch.object(updater, "LEGACY_OLD_SHA256", {legacy}):
                self.assertFalse(updater.retire_legacy_old(updater.State({"update_pending": self.first}),
                                                           exe=str(self.cur)))
                self.assertTrue(old.exists())
                self.assertTrue(updater.retire_legacy_old(updater.State({}), exe=str(self.cur)))
        self.assertFalse(old.exists())


class UninstallRound4Test(unittest.TestCase):
    def run_with(self, helpers, job=None, resume=None):
        proc = mock.Mock(returncode=0)
        with mock.patch.object(common, "is_admin", return_value=False), mock.patch.object(un, "_remember_location"), \
                mock.patch.object(un.subprocess, "Popen", return_value=proc), \
                mock.patch.object(un._Job, "track", return_value=job), \
                mock.patch.object(un, "_resume", side_effect=resume), \
                mock.patch.object(un, "_helpers", side_effect=helpers), mock.patch.object(common, "sys32", return_value="cmd"):
            return un.run_uninstaller(UninstallerTest.SW)

    def test_one_snapshot_decides_both_answers(self):
        """R3-04: a list that fails at the end is "unknown", never "finished"."""
        job = mock.Mock()
        job.active.return_value = False
        r = self.run_with([set(), None], job=job)
        self.assertTrue(r["helpers_unknown"])
        with mock.patch.object(un, "registration_state", return_value="absent"):
            self.assertIsNotNone(un.outcome(UninstallerTest.SW, r))
        job.close.assert_called_once()

    def test_job_is_closed_even_if_resuming_fails(self):
        """R2-07 (round 4)"""
        job = mock.Mock()
        with self.assertRaises(OSError):
            self.run_with([set()], job=job, resume=OSError("couldn't resume"))
        job.close.assert_called_once()

    def test_store_removal_reports_a_tracked_result(self):
        store = un.Software("appx:p", "App", "1", "MS", "", "", 0, "", "", True)
        with mock.patch.object(common, "is_admin", return_value=False), mock.patch.object(un, "_remember_location"), \
                mock.patch.object(common, "powershell"):
            r = un.run_uninstaller(store)
        with mock.patch.object(un, "registration_state", return_value="absent"):
            self.assertIsNone(un.outcome(store, r))


class OwnerRound4Test(unittest.TestCase):
    def test_empty_owner_answer_is_refused_not_treated_as_foreign(self):
        pd = Path(tempfile.mkdtemp())
        (pd / "Nestsweep").mkdir()
        with mock.patch.dict(os.environ, {"ProgramData": str(pd)}), mock.patch.object(common, "is_admin", return_value=True), \
                mock.patch.object(safety, "_acl_facts", return_value={"owner": "", "writers": []}), \
                self.assertRaises(PermissionError):
            safety.secure_machine_root()
        self.assertEqual([p.name for p in pd.iterdir()], ["Nestsweep"])


if __name__ == "__main__":
    unittest.main()
