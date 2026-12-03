"""Grade checklist A1 from the two `python -m unittest discover -s tests -v` logs.

The rules are docs/RELEASE-CHECKLIST.md A1, applied mechanically. Nothing is loosened:
  * both runs: 0 failures and 0 errors, and the summary line must say OK
  * run 1 (standard user): only the named link/junction tests may skip, and only for a link-
    privilege reason; plus the one Windows skip that is there by design
  * run 2 (elevated or Developer Mode): none of the link tests skip; only the by-design skip
  * neither run: the never-skipped classes and tests are present and not skipped
  * run 1 must really be a standard user; run 2 must really be able to create symbolic links
    (elevated or Developer Mode; identity files from Invoke-A1 record IS_ADMIN and LINK_PRIV)
Any skip the rules don't name fails the gate: someone has to look at it and decide.

    python acceptance/a1_grade.py --run1 out/run1.log --run1-identity out/run1-identity.txt \
        --run2 out/run2.log --run2-identity out/run2-identity.txt [--markdown summary.md]
Exit code 0 = A1 passes, 1 = it doesn't.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field

LINK_TESTS = {
    "AreaTrustTest.test_link_inside_driver_backups_is_refused",
    "AreaTrustTest.test_link_inside_quarantine_payload_leaves_drivers_trusted",
    "QuarantineRound3Test.test_destination_through_a_link_is_refused",
    "QuarantineTrustTest.test_restore_refuses_a_linked_folder_on_the_way",
    "SafetyTest.test_cleanup_never_follows_junctions",
    "DeleteInsideWindowsTest.test_folder_swapped_for_a_junction_is_refused",
    "DeleteInsideWindowsTest.test_rule_folder_swapped_after_the_scan_is_refused",
    "QuarantineRound7Test.test_original_reached_through_a_link_is_refused_before_the_move",
    "QuarantineRound8Test.test_show_refuses_a_link_above_the_quarantine_root",
}
LINK_REASON = re.compile(r"link|junction|1314|WinError 5|access is denied|privilege", re.I)
BY_DESIGN = {"QuarantineRound9Test.test_items_with_ambiguous_names_are_never_quarantined":
             re.compile(r"Windows itself won't create", re.I)}
NEVER_SKIPPED_CLASSES = ("TaskBackupTest", "QuarantineShortcutTest", "QuarantineInterruptionTest",
                         "QuarantineRound7Test", "QuarantineRound8Test", "QuarantineRound9Test",
                         "PositiveProofTest", "Round8OldVerificationTest", "Round9RecheckTest")
MUST_PASS = ("ProcessStateTest.test_real_processes", "QuarantineRound7Test.test_real_system_volume_is_ntfs",
             "QuarantineRound7Test.test_real_explorer_path")

_HEADER = re.compile(r"^(test\w*) \(([\w.]+)\)", re.M)
# The status follows "... " on the header line, or stands alone on a later line when the test wrote
# output (a logged traceback, say) in between. The last one in a test's section is its result.
_STATUS = re.compile(r"(?:\.\.\. |^)(ok|FAIL|ERROR|expected failure|unexpected success|skipped '(.*?)'|skipped \"(.*?)\")\s*$",
                     re.M)


@dataclass
class Run:
    results: dict = field(default_factory=dict)      # "Class.test" -> ("ok"|"skipped"|"FAIL"|..., reason)
    ran: int | None = None
    ok_summary: bool = False


def parse(text: str) -> Run:
    run = Run()
    heads = list(_HEADER.finditer(text))
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        found = list(_STATUS.finditer(text, h.end(), end))
        m = found[-1] if found else None
        name, ident = h.group(1), h.group(2)
        cls = ident.rsplit(".", 1)[0].split(".")[-1] if ident.endswith("." + name) else ident.split(".")[-1]
        key = f"{cls}.{name}"
        if not m:
            run.results[key] = ("UNKNOWN", "")
        elif m.group(1).startswith("skipped"):
            run.results[key] = ("skipped", m.group(2) if m.group(2) is not None else (m.group(3) or ""))
        else:
            run.results[key] = (m.group(1), "")
    ran = re.search(r"^Ran (\d+) tests? in", text, re.M)
    run.ran = int(ran.group(1)) if ran else None
    run.ok_summary = bool(re.search(r"^OK( \(.*\))?\s*$", text, re.M))
    return run


def grade(run1: Run, run2: Run, admin1: bool | None, link2: bool | None) -> tuple[bool, list[str], list[str]]:
    """Returns (passed, problems, notes). admin1: run 1 had an admin token; link2: run 2 could
    create symbolic links."""
    problems, notes = [], []
    if admin1 is None:
        problems.append("run 1: no identity recorded (can't tell whether it ran as a standard user)")
    elif admin1:
        problems.append("run 1: ran elevated, but A1 requires a standard user")
    if link2 is None:
        problems.append("run 2: no identity recorded (can't tell whether it could create links)")
    elif not link2:
        problems.append("run 2: couldn't create symbolic links; A1 requires an elevated or Developer Mode run")
    for label, run in (("run 1", run1), ("run 2", run2)):
        if run.ran is None or not run.results:
            problems.append(f"{label}: no test results found in the log")
            continue
        if not run.ok_summary:
            problems.append(f"{label}: the summary line isn't OK (failures or errors)")
        bad = [k for k, (st, _) in run.results.items() if st not in ("ok", "skipped", "expected failure")]
        problems += [f"{label}: {k} {run.results[k][0]}" for k in sorted(bad)]
        if run.ran != len(run.results):
            notes.append(f"{label}: summary says {run.ran} tests ran, {len(run.results)} results parsed")
        for key, (st, reason) in sorted(run.results.items()):
            if st != "skipped":
                continue
            if key in BY_DESIGN and BY_DESIGN[key].search(reason):
                continue
            if key in LINK_TESTS and label == "run 1" and LINK_REASON.search(reason):
                continue
            if key in LINK_TESTS and label == "run 2":
                problems.append(f"run 2: {key} skipped ({reason!r}); it must run with link privileges")
            else:
                problems.append(f"{label}: {key} skipped ({reason!r}); A1 doesn't allow this skip")
        for cls in NEVER_SKIPPED_CLASSES:
            if not any(k.split(".")[0] == cls for k in run.results):
                problems.append(f"{label}: no {cls} results: the class wasn't discovered")
        for key in MUST_PASS:
            st = run.results.get(key, ("missing", ""))[0]
            if st != "ok":
                problems.append(f"{label}: {key} is {st}, must pass")
    for key in sorted(LINK_TESTS):
        if run2.results and run2.results.get(key, ("missing", ""))[0] != "ok":
            problems.append(f"run 2: {key} is {run2.results.get(key, ('missing', ''))[0]}, must pass")
    return not problems, sorted(set(problems), key=problems.index), notes


def _identity(path: str | None, field: str) -> bool | None:
    if not path:
        return None
    try:
        text = _read(path)
    except OSError:
        return None
    m = re.search(field + r"=(\d)", text)
    return None if not m else m.group(1) == "1"


def _read(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            text = raw.decode(enc)
            if "\x00" not in text:
                return text
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", errors="replace")


def markdown(run1: Run, run2: Run, passed: bool, problems: list[str], notes: list[str]) -> str:
    out = [f"## Checklist A1: {'PASS' if passed else 'FAIL'}", ""]
    for label, run in (("Run 1 (standard user)", run1), ("Run 2 (Developer Mode or elevated)", run2)):
        skipped = sorted((k, r) for k, (st, r) in run.results.items() if st == "skipped")
        counts = {}
        for st, _ in run.results.values():
            counts[st] = counts.get(st, 0) + 1
        out += [f"### {label}", f"Ran {run.ran}; " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())), ""]
        if skipped:
            out += ["| Skipped test | Reason |", "|---|---|"] + [f"| `{k}` | {r} |" for k, r in skipped] + [""]
    if problems:
        out += ["### Problems", ""] + [f"- {p}" for p in problems] + [""]
    if notes:
        out += ["### Notes", ""] + [f"- {n}" for n in notes] + [""]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run1", required=True)
    ap.add_argument("--run2", required=True)
    ap.add_argument("--run1-identity")
    ap.add_argument("--run2-identity")
    ap.add_argument("--markdown")
    a = ap.parse_args(argv)
    run1, run2 = parse(_read(a.run1)), parse(_read(a.run2))
    passed, problems, notes = grade(run1, run2, _identity(a.run1_identity, "IS_ADMIN"),
                                    _identity(a.run2_identity, "LINK_PRIV"))
    md = markdown(run1, run2, passed, problems, notes)
    print(md)
    if a.markdown:
        with open(a.markdown, "a", encoding="utf-8") as f:
            f.write(md + "\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
