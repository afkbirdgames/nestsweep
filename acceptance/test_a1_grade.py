"""Tests for the A1 grader: it passes exactly what A1 allows and fails everything else, including
the false passes Codex reproduced (incomplete logs, skips for unrelated reasons).
Run: python -m unittest acceptance/test_a1_grade.py (kept out of tests/ so the audited suite is
unchanged)."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import a1_grade as g  # noqa: E402

CAND = "049d745a836683aa43a644962765544facabd9d1"
MOD = {"AreaTrustTest": "test_remediation", "QuarantineTrustTest": "test_remediation",
       "QuarantineRound3Test": "test_remediation", "SafetyTest": "test_safe_ops",
       "DeleteInsideWindowsTest": "test_safety_pass", "ProcessStateTest": "test_updater"}
PRIV = "skipped \"can't create a link here: [WinError 1314] A required privilege is not held by the client: 'a' -> 'b'\""
JUNCTION_SKIPS = {"SafetyTest.test_cleanup_never_follows_junctions":
                  "skipped \"junctions not supported here: [WinError 5] Access is denied\"",
                  "DeleteInsideWindowsTest.test_folder_swapped_for_a_junction_is_refused":
                  "skipped \"couldn't create a junction here\"",
                  "DeleteInsideWindowsTest.test_rule_folder_swapped_after_the_scan_is_refused":
                  "skipped \"couldn't create a junction here\""}


def tid(short):
    cls, name = short.split(".")
    return f"{MOD.get(cls, 'test_mod')}.{cls}.{name}"


def base_rows():
    rows = {k: "ok" for k in g.LINK_TESTS}
    rows.update({k: "ok" for k in g.MUST_PASS})
    rows.update({f"{c}.test_something": "ok" for c in g.NEVER_SKIPPED_CLASSES})
    rows.update({f"OtherTest.test_{i}": "ok" for i in range(20)})
    rows["QuarantineRound9Test.test_items_with_ambiguous_names_are_never_quarantined"] = \
        "skipped \"Windows itself won't create these names, so there is nothing to refuse\""
    return rows


def run1_rows():
    rows = base_rows()
    rows.update({k: PRIV for k in g.SYMLINK_TESTS})
    return rows


def entry(short, status, doc=None, noise=None):
    name = short.split(".")[1]
    head = f"{name} ({tid(short)})"
    if doc:
        head += f"\n{doc}"
    return f"{head} ... {noise}\n{status}" if noise else f"{head} ... {status}"


def log_text(rows, ran=None, summary=None, entries=None):
    body = entries if entries is not None else [entry(k, v) for k, v in rows.items()]
    skipped = sum(v.startswith("skipped") for v in rows.values())
    bad = any(v in ("FAIL", "ERROR") for v in rows.values())
    summary = summary or (f"FAILED (failures=1, skipped={skipped})" if bad else f"OK (skipped={skipped})")
    return "\n".join(body) + f"\n\n{'-' * 70}\nRan {len(rows) if ran is None else ran} tests in 1.0s\n\n{summary}\n"


IDENT1 = {"IS_ADMIN": "0", "LINK_PRIV": "0", "LINK_ERR": "1314", "JUNCTION_PRIV": "1", "JUNCTION_ERR": "", "CANDIDATE": CAND}
IDENT2 = {"IS_ADMIN": "0", "LINK_PRIV": "1", "LINK_ERR": "", "JUNCTION_PRIV": "1", "JUNCTION_ERR": "", "CANDIDATE": CAND}


class GraderTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def write(self, n, rows, log=None, exit_code="0 ", ident=None, inventory=None, inv_cand=CAND):
        d = self.dir
        (d / f"run{n}.log").write_text(log if log is not None else log_text(rows), encoding="utf-8")
        if exit_code is not None:
            (d / f"run{n}.exit").write_text(exit_code, encoding="ascii")
        ident = dict(IDENT1 if n == 1 else IDENT2, **(ident or {}))
        (d / f"run{n}-identity.txt").write_text("".join(f"{k}={v}\n" for k, v in ident.items()) + "whoami ...\n",
                                                encoding="utf-8")
        inv = inventory if inventory is not None else sorted(tid(k) for k in rows)
        if inv is not False:
            (d / f"run{n}-inventory.txt").write_text(f"# candidate {inv_cand}\n" + "\n".join(inv) + "\n",
                                                     encoding="utf-8")

    def grade(self, r1=None, r2=None, **kw1):
        if r1 is not False:
            self.write(1, r1 if r1 is not None else run1_rows(), **kw1)
        if r2 is not False:
            self.write(2, r2 if r2 is not None else base_rows())
        run1, run2 = g.load("run 1", self.dir, "1"), g.load("run 2", self.dir, "2")
        return g.grade(run1, run2)

    def assertFails(self, result, needle=None):
        passed, problems = result
        self.assertFalse(passed, "should fail")
        if needle:
            self.assertTrue(any(needle in p for p in problems), problems)

    # ---- what A1 allows
    def test_a_correct_pair_passes(self):
        passed, problems = self.grade()
        self.assertTrue(passed, problems)

    def test_junction_skips_pass_only_with_a_failed_junction_probe(self):
        rows = run1_rows()
        rows.update(JUNCTION_SKIPS)
        passed, problems = self.grade(rows, ident={"JUNCTION_PRIV": "0", "JUNCTION_ERR": "5"})
        self.assertTrue(passed, problems)
        self.assertFails(self.grade(rows), "junction probe")          # the probe made a junction fine

    def test_docstrings_and_interleaved_output_are_parsed(self):
        rows = run1_rows()
        rows["OtherTest.test_doc"] = "ok"
        rows["OtherTest.test_noisy"] = "ok"
        ents = [entry(k, v) for k, v in rows.items() if k not in ("OtherTest.test_doc", "OtherTest.test_noisy")]
        ents += [entry("OtherTest.test_doc", "ok", doc="A docstring line."),
                 entry("OtherTest.test_noisy", "ok", noise="Traceback (most recent call last):\n  File x\nValueError")]
        r2 = dict(base_rows(), **{"OtherTest.test_doc": "ok", "OtherTest.test_noisy": "ok"})
        passed, problems = self.grade(rows, r2, log=log_text(rows, entries=ents))
        self.assertTrue(passed, problems)

    # ---- Codex's reproduced false passes
    def test_incomplete_log_claiming_the_full_count_fails(self):
        rows = run1_rows()
        kept = {k: v for k, v in rows.items() if not k.startswith("OtherTest")}   # one result per mandatory class
        self.assertFails(self.grade(rows, log=log_text(kept, ran=len(rows))), "no result in the log")

    def test_link_skip_for_an_unrelated_reason_fails(self):
        key = sorted(g.SYMLINK_TESTS)[0]
        for reason in ("skipped \"can't create a link here: [Errno 28] No space left on device\"",
                       "skipped 'link target is flaky'",
                       "skipped \"can't create a link here: [WinError 3] The system cannot find the path\""):
            rows = run1_rows()
            rows[key] = reason
            self.assertFails(self.grade(rows), key)

    def test_bare_link_skip_needs_the_privilege_probe(self):
        rows = run1_rows()
        key = "QuarantineTrustTest.test_restore_refuses_a_linked_folder_on_the_way"
        rows[key] = "skipped \"can't create a link here\""
        self.assertTrue(self.grade(rows)[0])                             # probe: WinError 1314
        self.assertFails(self.grade(rows, ident={"LINK_ERR": "3"}), "probe")
        self.assertFails(self.grade(rows, ident={"LINK_PRIV": "1"}), "probe")

    # ---- completeness and consistency
    def test_nonzero_or_missing_exit_code_fails(self):
        self.assertFails(self.grade(exit_code="1"), "exit code 1")
        (self.dir / "run1.exit").unlink()
        self.assertFails(self.grade(exit_code=None), "run1.exit")
        self.assertFails(self.grade(exit_code="garbage"), "run1.exit")

    def test_missing_or_unreadable_log_fails(self):
        self.assertFails(self.grade(log=""), "no result in the log")
        self.write(1, run1_rows())
        (self.dir / "run1.log").write_bytes(b"\xff\xfe\x00\xd8\x00\x00garbage")
        self.assertFails(self.grade(False), "run1.log")
        (self.dir / "run1.log").unlink()
        self.assertFails(self.grade(False), "run1.log")

    def test_missing_inventory_fails(self):
        self.assertFails(self.grade(inventory=False), "inventory")

    def test_result_outside_the_inventory_fails(self):
        rows = run1_rows()
        inv = sorted(tid(k) for k in rows if k != "OtherTest.test_3")
        self.assertFails(self.grade(rows, inventory=inv), "aren't in the inventory")

    def test_duplicate_result_fails(self):
        rows = run1_rows()
        ents = [entry(k, v) for k, v in rows.items()] + [entry("OtherTest.test_1", "ok")]
        self.assertFails(self.grade(rows, log=log_text(rows, entries=ents)), "more than once")

    def test_summary_count_must_match(self):
        rows = run1_rows()
        self.assertFails(self.grade(rows, log=log_text(rows, ran=len(rows) + 5)), "summary says")

    def test_two_logs_glued_together_fail(self):
        rows = run1_rows()
        self.assertFails(self.grade(rows, log=log_text(rows) + log_text(rows)))

    def test_candidate_must_match_everywhere(self):
        self.assertFails(self.grade(ident={"CANDIDATE": "0" * 40}), "candidate")
        self.assertFails(self.grade(inv_cand="1" * 40), "candidate")

    def test_inventories_must_agree(self):
        self.write(2, base_rows(), inventory=sorted(tid(k) for k in base_rows()) + ["test_mod.OtherTest.test_new"])
        self.write(1, run1_rows())
        self.assertFails(g.grade(g.load("run 1", self.dir, "1"), g.load("run 2", self.dir, "2")), "differ")

    # ---- the checklist's own rules
    def test_any_failure_fails(self):
        rows = base_rows()
        rows["PositiveProofTest.test_something"] = "FAIL"
        self.write(2, rows)
        self.write(1, run1_rows())
        self.assertFails(g.grade(g.load("run 1", self.dir, "1"), g.load("run 2", self.dir, "2")), "FAIL")

    def test_ok_summary_with_failed_line_fails(self):
        rows = run1_rows()
        self.assertFails(self.grade(rows, log=log_text(rows, summary="OK\nFAILED (errors=1)")), "summary line")

    def test_unlisted_skip_fails(self):
        rows = run1_rows()
        rows["OtherTest.test_1"] = "skipped 'no reason'"
        self.assertFails(self.grade(rows), "OtherTest.test_1")

    def test_never_skipped_classes_may_not_skip(self):
        rows = run1_rows()
        rows["TaskBackupTest.test_something"] = "skipped \"couldn't register a test task\""
        self.assertFails(self.grade(rows), "TaskBackupTest")

    def test_link_tests_must_run_in_run_2(self):
        key = sorted(g.LINK_TESTS)[0]
        rows = base_rows()
        rows[key] = PRIV
        self.write(2, rows)
        self.write(1, run1_rows())
        self.assertFails(g.grade(g.load("run 1", self.dir, "1"), g.load("run 2", self.dir, "2")), "run 2")

    def test_by_design_skip_needs_its_own_reason(self):
        rows = run1_rows()
        rows["QuarantineRound9Test.test_items_with_ambiguous_names_are_never_quarantined"] = "skipped 'other'"
        self.assertFails(self.grade(rows), "by-design")

    def test_identity_is_enforced(self):
        self.assertFails(self.grade(ident={"IS_ADMIN": "1"}), "standard user")
        self.assertFails(self.grade(ident={"IS_ADMIN": ""}), "standard user")
        self.write(2, base_rows(), ident={"LINK_PRIV": "0"})
        self.write(1, run1_rows())
        self.assertFails(g.grade(g.load("run 1", self.dir, "1"), g.load("run 2", self.dir, "2")), "symbolic links")

    def test_missing_class_fails(self):
        rows = {k: v for k, v in run1_rows().items() if not k.startswith("Round9RecheckTest")}
        self.write(2, {k: v for k, v in base_rows().items() if not k.startswith("Round9RecheckTest")})
        self.write(1, rows)
        self.assertFails(g.grade(g.load("run 1", self.dir, "1"), g.load("run 2", self.dir, "2")), "Round9RecheckTest")

    def test_must_pass_tests_must_pass(self):
        rows = run1_rows()
        rows["ProcessStateTest.test_real_processes"] = "skipped 'Windows process API'"
        self.assertFails(self.grade(rows), "ProcessStateTest")


if __name__ == "__main__":
    unittest.main()
