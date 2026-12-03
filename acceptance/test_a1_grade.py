"""Tests for the A1 grader: it must pass exactly what A1 allows and fail everything else.
Run: python -m unittest acceptance/test_a1_grade.py (kept out of tests/ so the audited suite is
unchanged)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import a1_grade as g  # noqa: E402

MOD = {"TaskBackupTest": "test_safety_pass", "QuarantineShortcutTest": "test_interruption",
       "QuarantineInterruptionTest": "test_interruption", "QuarantineRound7Test": "test_interruption",
       "QuarantineRound8Test": "test_interruption", "QuarantineRound9Test": "test_interruption",
       "PositiveProofTest": "test_updater", "Round8OldVerificationTest": "test_updater",
       "Round9RecheckTest": "test_updater", "ProcessStateTest": "test_updater"}


def line(key, status, doc=None, noise=None):
    cls, name = key.split(".")
    head = f"{name} ({MOD.get(cls, 'test_mod')}.{cls}.{name})"
    if doc:
        head += f"\n{doc}"
    if noise:                                   # output a test wrote between the header and its result
        return f"{head} ... {noise}\n{status}"
    return f"{head} ... {status}"


def log(overrides=None, extra=()):
    rows = {k: "ok" for k in g.LINK_TESTS}
    rows.update({k: "ok" for k in g.MUST_PASS})
    rows.update({f"{c}.test_something": "ok" for c in g.NEVER_SKIPPED_CLASSES})
    rows["QuarantineRound9Test.test_items_with_ambiguous_names_are_never_quarantined"] = \
        "skipped \"Windows itself won't create these names, so there is nothing to refuse\""
    rows.update(overrides or {})
    body = [line(k, v) for k, v in rows.items()] + list(extra)
    n = len(rows) + len(extra)
    bad = any(v in ("FAIL", "ERROR") for v in rows.values())
    skipped = sum(v.startswith("skipped") for v in rows.values())
    return "\n".join(body) + f"\n\n{'-' * 70}\nRan {n} tests in 1.0s\n\n" + \
        (f"FAILED (failures=1, skipped={skipped})" if bad else f"OK (skipped={skipped})") + "\n"


def run1_log(**kw):
    over = {k: "skipped \"can't create a link here: [WinError 1314] A required privilege is not held\""
            for k in g.LINK_TESTS}
    over.update(kw.pop("overrides", {}))
    return log(over, **kw)


def grade(r1, r2, admin1=False, link2=True):
    return g.grade(g.parse(r1), g.parse(r2), admin1, link2)


class GraderTest(unittest.TestCase):
    def test_a_correct_pair_passes(self):
        passed, problems, _ = grade(run1_log(), log())
        self.assertTrue(passed, problems)

    def test_docstrings_and_interleaved_output_are_parsed(self):
        extra = [line("OtherTest.test_doc", "ok", doc="A docstring line."),
                 line("OtherTest.test_noisy", "ok", noise="Traceback (most recent call last):\n  File x\nValueError")]
        passed, problems, _ = grade(run1_log(extra=extra), log(extra=extra))
        self.assertTrue(passed, problems)

    def test_any_failure_fails(self):
        passed, problems, _ = grade(run1_log(), log({"PositiveProofTest.test_something": "FAIL"}))
        self.assertFalse(passed)
        self.assertTrue(any("FAIL" in p for p in problems))

    def test_unlisted_skip_fails_in_either_run(self):
        for r1, r2 in ((run1_log(overrides={"OtherTest.test_x": "skipped 'no reason'"}), log()),
                       (run1_log(), log({"OtherTest.test_x": "skipped 'no reason'"}))):
            self.assertFalse(grade(r1, r2)[0])

    def test_never_skipped_classes_may_not_skip(self):
        self.assertFalse(grade(run1_log(overrides={"TaskBackupTest.test_something":
                                                   "skipped \"couldn't register a test task\""}), log())[0])

    def test_link_tests_must_run_in_run_2(self):
        key = sorted(g.LINK_TESTS)[0]
        passed, problems, _ = grade(run1_log(), log({key: "skipped \"can't create a link here\""}))
        self.assertFalse(passed)
        self.assertTrue(any(key in p and "run 2" in p for p in problems))

    def test_link_skip_needs_a_link_reason_in_run_1(self):
        key = sorted(g.LINK_TESTS)[0]
        self.assertFalse(grade(run1_log(overrides={key: "skipped 'flaky'"}), log())[0])

    def test_by_design_skip_needs_its_own_reason(self):
        key = "QuarantineRound9Test.test_items_with_ambiguous_names_are_never_quarantined"
        self.assertFalse(grade(run1_log(overrides={key: "skipped 'something else'"}), log())[0])

    def test_identity_is_enforced(self):
        self.assertFalse(grade(run1_log(), log(), admin1=True)[0])        # run 1 elevated
        self.assertFalse(grade(run1_log(), log(), link2=False)[0])        # run 2 can't create links
        self.assertFalse(grade(run1_log(), log(), admin1=None)[0])        # unknown
        self.assertFalse(grade(run1_log(), log(), link2=None)[0])

    def test_missing_class_fails(self):
        r2 = "\n".join(l for l in log().splitlines() if "Round9RecheckTest" not in l)
        passed, problems, _ = grade(run1_log(), r2)
        self.assertFalse(passed)
        self.assertTrue(any("Round9RecheckTest" in p for p in problems))

    def test_must_pass_tests_must_pass(self):
        self.assertFalse(grade(run1_log(overrides={"ProcessStateTest.test_real_processes":
                                                   "skipped 'Windows process API'"}), log())[0])

    def test_empty_or_truncated_log_fails(self):
        self.assertFalse(grade("", log())[0])
        self.assertFalse(grade(run1_log().split("Ran ")[0], log())[0])   # no summary line


if __name__ == "__main__":
    unittest.main()
