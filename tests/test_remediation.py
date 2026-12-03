"""Regression tests for the v1.0.5 safety remediation (docs/REMEDIATION.md). Each class names the
audit finding it covers. Everything system-facing is mocked; only temp files the tests create are
touched, so these run anywhere CI runs."""
import base64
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
        m = JS.split("function modal(")[1].split("\n  }\n")[0]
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
                mock.patch.object(sm, "set_enabled") as se:
            r = a.sm_set_enabled("i", False)
            self.assertEqual(r["kind"], "PermissionError")
            se.assert_not_called()
            self.assertTrue(a.sm_set_enabled("i", False, True)["ok"])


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
        with mock.patch.object(common, "FROZEN", True), mock.patch.object(sm, "set_enabled"):
            with mock.patch.object(sm, "disabled_by_nestsweep", return_value=False):
                self.assertEqual(a.sm_set_enabled("i", True)["kind"], "UpdateRequired")
            with mock.patch.object(sm, "disabled_by_nestsweep", return_value=True):
                self.assertTrue(a.sm_set_enabled("i", True)["ok"])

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
        cases = [({"code": 0, "helpers_running": True}, "absent"), ({"code": 3010, "helpers_running": False}, "absent"),
                 ({"code": 1, "helpers_running": False}, "absent"), ({"code": 0, "helpers_running": False}, "present"),
                 ({"code": 0, "helpers_running": False}, "unknown")]
        for result, state in cases:
            with mock.patch.object(un, "registration_state", return_value=state):
                self.assertIsNotNone(un.outcome(self.SW, result), (result, state))
        with mock.patch.object(un, "registration_state", return_value="absent"):
            self.assertIsNone(un.outcome(self.SW, {"code": 0, "helpers_running": False}))

    def test_unreadable_registration_is_not_taken_as_removed(self):
        with mock.patch.object(un.winreg, "OpenKey", side_effect=PermissionError(5, "denied")):
            self.assertEqual(common.reg_key_state(un.winreg.HKEY_CURRENT_USER, "x"), "unknown")
        with mock.patch.object(un.winreg, "OpenKey", side_effect=FileNotFoundError(2, "gone")):
            self.assertEqual(common.reg_key_state(un.winreg.HKEY_CURRENT_USER, "x"), "absent")

    def test_replaced_folder_or_changed_service_is_left_alone(self):
        folder = un.Leftover("folder", "C:\\Program Files\\Tool", {"ident": [1, 2], "program": "Tool", "size": 5})
        svc = un.Leftover("service", "ToolSvc", {"loc": "C:\\Program Files\\Tool", "image": "C:\\Program Files\\Tool\\svc.exe"})
        with mock.patch.object(safety, "is_reparse", return_value=False), \
                mock.patch.object(safety, "is_protected_dir", return_value=False), \
                mock.patch.object(safety, "is_inside_windows", return_value=False), \
                mock.patch.object(safety, "file_identity", return_value=(1, 3, 0, 0)), \
                mock.patch.object(safety, "is_critical_service", return_value=False), \
                mock.patch.object(common, "reg_values", return_value={"ImagePath": ("C:\\Evil\\x.exe", 1)}), \
                mock.patch.object(quarantine, "move_in") as move, mock.patch.object(common, "run") as run, \
                mock.patch.object(common, "journal_add"):
            stats = un.remove_leftovers([folder, svc])
        self.assertEqual(stats["removed"], 0)
        self.assertEqual(len(stats["errors"]), 2)
        move.assert_not_called()
        run.assert_not_called()

    def test_only_the_registered_install_folder_is_pre_ticked(self):
        src = Path(un.__file__).read_text(encoding="utf-8")
        found = src.split("def find_leftovers")[1].split("def _maybe_shared")[0]
        self.assertEqual(found.count('"suggested": True'), 0)
        self.assertIn('{"view": 0, "suggested": False}', found)
        self.assertIn('Leftover("shortcut", os.path.join(root, f), {"suggested": False', found)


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
        self.assertEqual([x["id"] for x in quarantine.list_items()], [e["id"]])
        quarantine.restore(e["id"])
        self.assertEqual((self.item / "presets" / "mine.json").read_text(), "precious")
        self.assertEqual(quarantine.list_items(), [])

    def test_restore_never_overwrites(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        self.item.mkdir(parents=True)
        with self.assertRaises(FileExistsError):
            quarantine.restore(e["id"])

    def test_purge_removes_only_its_own_slot(self):
        e = quarantine.move_in(str(self.item), "Tool", "folder")
        keep = quarantine.user_root() / "other.txt"
        keep.write_text("x")
        quarantine.purge(e["id"])
        self.assertFalse(Path(e["stored"]).exists())
        self.assertTrue(keep.exists())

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
        with mock.patch.object(safety, "machine_root_trusted", return_value=False), self.assertRaises(PermissionError):
            du.restore(dev("1"), "b.zip")

    def test_restore_refuses_when_another_device_shares_the_hardware_id(self):
        a, b = dev("1"), dev("2")
        b.hardware_ids = [a.hardware_ids[0]]
        with mock.patch.object(safety, "machine_root_trusted", return_value=True), \
                mock.patch.object(du, "scan_devices", return_value=[a, b]), self.assertRaises(PermissionError):
            du.restore(a, "b.zip")

    def test_restore_refuses_a_digest_mismatch_with_the_admin_side_record(self):
        (self.dir / "b.zip.json").write_text(json.dumps({"sha256": "0" * 64}))
        with mock.patch.object(safety, "machine_root_trusted", return_value=True), self.assertRaises(PermissionError):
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
        self.assertIn("is already published", self.WF)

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
        with mock.patch.object(updater, "PUBLIC_KEYS", keys), \
                mock.patch.object(release_sign.getpass, "getpass", return_value="correct horse battery"):
            self.assertEqual(release_sign.main(["sign", "--exe", str(exe), "--version", "1.0.5", "--key", str(key)]), 0)
            self.assertEqual(release_sign.main(["verify", "--manifest", str(tmp / updater.MANIFEST_ASSET), "--exe", str(exe)]), 0)
            self.assertEqual(release_sign.main(["sign", "--exe", str(exe), "--version", "1.0.5", "--key", str(key),
                                                "--expect-sha256", "0" * 64]), 1)
            exe.write_bytes(exe.read_bytes() + b"x")
            self.assertEqual(release_sign.main(["verify", "--manifest", str(tmp / updater.MANIFEST_ASSET), "--exe", str(exe)]), 1)


if __name__ == "__main__":
    unittest.main()
