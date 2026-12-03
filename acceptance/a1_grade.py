"""Grade checklist A1 from the evidence of the two runs. Anything missing, unreadable, incomplete or
inconsistent fails; the rules are docs/RELEASE-CHECKLIST.md A1, applied mechanically:

  * evidence: each run's log, exit code, identity and test inventory (Invoke-A1.ps1 writes them;
    the inventory comes from a1_inventory.py in the same run). Both inventories are the same and
    name the same candidate as both identities.
  * completeness: every inventory test has exactly one result in the log, nothing else does, and
    the summary's "Ran N" equals the inventory size. The exit code is 0 and the summary says OK.
  * run 1 (standard user, identity IS_ADMIN=0): only the named link/junction tests may skip, and
    only for link privileges: the skip text is the one that test uses when it can't create a link,
    any error it quotes is WinError 1314 or 5, and the run's own probe failed to create that kind
    of link with WinError 1314 or 5. Plus the one by-design Windows skip.
  * run 2 (identity LINK_PRIV=1): every named link/junction test passes; only the by-design skip.
  * the never-skipped classes are present and not skipped; the named real-Windows tests pass.
Any skip the rules don't name fails the gate: someone has to look at it and decide.

    python acceptance/a1_grade.py --dir out/   (run1.log run1.exit run1-identity.txt run1-inventory.txt, same for run2)
        [--markdown summary.md]
Exit code 0 = A1 passes, 1 = it doesn't.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

SYMLINK_TESTS = {
    "AreaTrustTest.test_link_inside_driver_backups_is_refused",
    "AreaTrustTest.test_link_inside_quarantine_payload_leaves_drivers_trusted",
    "QuarantineRound3Test.test_destination_through_a_link_is_refused",
    "QuarantineTrustTest.test_restore_refuses_a_linked_folder_on_the_way",
    "QuarantineRound7Test.test_original_reached_through_a_link_is_refused_before_the_move",
    "QuarantineRound8Test.test_show_refuses_a_link_above_the_quarantine_root",
}
JUNCTION_TESTS = {
    "SafetyTest.test_cleanup_never_follows_junctions",
    "DeleteInsideWindowsTest.test_folder_swapped_for_a_junction_is_refused",
    "DeleteInsideWindowsTest.test_rule_folder_swapped_after_the_scan_is_refused",
}
LINK_TESTS = SYMLINK_TESTS | JUNCTION_TESTS
# The exact skip text each of those tests uses when creating its link fails (049d745 tests/).
_SYMLINK_SKIP = re.compile(r"can't create a link here(?:: (?P<err>.+))?\Z", re.S)
SKIP_TEXT = {k: _SYMLINK_SKIP for k in SYMLINK_TESTS}
SKIP_TEXT["SafetyTest.test_cleanup_never_follows_junctions"] = re.compile(r"junctions not supported here: (?P<err>.+)\Z", re.S)
SKIP_TEXT["DeleteInsideWindowsTest.test_folder_swapped_for_a_junction_is_refused"] = re.compile(r"couldn't create a junction here\Z")
SKIP_TEXT["DeleteInsideWindowsTest.test_rule_folder_swapped_after_the_scan_is_refused"] = re.compile(r"couldn't create a junction here\Z")
PRIV_ERRORS = ("1314", "5")
_PRIV_IN_TEXT = re.compile(r"\[WinError (\d+)\]")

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


def short(test_id: str) -> str:
    """'test_mod.Class.test_x' -> 'Class.test_x' (how the checklist names tests)."""
    return ".".join(test_id.split(".")[-2:])


@dataclass
class Run:
    label: str
    results: dict = field(default_factory=dict)      # full test id -> (status, skip reason)
    duplicates: list = field(default_factory=list)
    ran: int | None = None
    ok_summary: bool = False
    exit_code: int | None = None
    identity: dict = field(default_factory=dict)     # IS_ADMIN, LINK_PRIV, LINK_ERR, JUNCTION_PRIV, JUNCTION_ERR, CANDIDATE
    inventory: list | None = None
    inventory_candidate: str = ""
    errors: list = field(default_factory=list)       # evidence that is missing or unreadable


def parse_log(run: Run, text: str) -> None:
    heads = list(_HEADER.finditer(text))
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        found = list(_STATUS.finditer(text, h.end(), end))
        m = found[-1] if found else None
        name, ident = h.group(1), h.group(2)
        # Python 3.11+: "test_x (mod.Class.test_x)"; older: "test_x (mod.Class)"
        key = ident if ident.endswith("." + name) else f"{ident}.{name}"
        if key in run.results:
            run.duplicates.append(key)
        if not m:
            run.results[key] = ("UNKNOWN", "")
        elif m.group(1).startswith("skipped"):
            run.results[key] = ("skipped", m.group(2) if m.group(2) is not None else (m.group(3) or ""))
        else:
            run.results[key] = (m.group(1), "")
    ran = re.findall(r"^Ran (\d+) tests? in", text, re.M)
    run.ran = int(ran[0]) if len(ran) == 1 else None
    if len(ran) > 1:
        run.errors.append("the log has more than one 'Ran N tests' summary")
    run.ok_summary = bool(re.search(r"^OK( \(.*\))?\s*$", text, re.M)) and not re.search(r"^FAILED \(", text, re.M)


def parse_identity(run: Run, text: str) -> None:
    for k in ("IS_ADMIN", "LINK_PRIV", "JUNCTION_PRIV", "LINK_ERR", "JUNCTION_ERR", "CANDIDATE"):
        m = re.search(rf"^{k}=(\S*)", text, re.M)
        if m:
            run.identity[k] = m.group(1)


def parse_inventory(run: Run, text: str) -> None:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines or not lines[0].startswith("# candidate "):
        run.errors.append("the test inventory has no candidate header")
        return
    run.inventory_candidate = lines[0][len("# candidate "):].strip()
    run.inventory = lines[1:]


def _read(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            text = raw.decode(enc)
            if "\x00" not in text:
                return text
        except UnicodeDecodeError:
            pass
    raise ValueError("not UTF-8 or UTF-16 text")


def load(label: str, directory: Path, n: str) -> Run:
    run = Run(label)
    for suffix, fn in (("log", parse_log), ("identity.txt", parse_identity), ("inventory.txt", parse_inventory)):
        p = directory / (f"run{n}.log" if suffix == "log" else f"run{n}-{suffix}")
        try:
            text = _read(p)
        except (OSError, ValueError) as e:
            run.errors.append(f"{p.name} is missing or unreadable ({e})")
            continue
        fn(run, text)
    p = directory / f"run{n}.exit"
    try:
        run.exit_code = int(_read(p).strip())
    except (OSError, ValueError) as e:
        run.errors.append(f"{p.name} is missing or doesn't hold an exit code ({e})")
    return run


def _skip_allowed_run1(key: str, reason: str, ident: dict) -> str | None:
    """None if A1 allows this run-1 skip, else why not."""
    if key in BY_DESIGN:
        return None if BY_DESIGN[key].search(reason) else "not the by-design reason"
    if key not in LINK_TESTS:
        return "A1 doesn't allow this skip"
    m = SKIP_TEXT[key].match(reason)
    if not m:
        return "not this test's can't-create-a-link skip"
    err = m.groupdict().get("err")
    if err is not None:
        codes = _PRIV_IN_TEXT.findall(err)
        if not codes or any(c not in PRIV_ERRORS for c in codes):
            return f"the quoted error isn't WinError 1314 or 5: {err!r}"
    kind = "LINK" if key in SYMLINK_TESTS else "JUNCTION"
    if ident.get(f"{kind}_PRIV") != "0" or ident.get(f"{kind}_ERR") not in PRIV_ERRORS:
        return (f"the run's own {kind.lower()} probe didn't fail for privileges "
                f"({kind}_PRIV={ident.get(f'{kind}_PRIV')}, {kind}_ERR={ident.get(f'{kind}_ERR')})")
    return None


def grade(run1: Run, run2: Run) -> tuple[bool, list[str]]:
    problems: list[str] = []
    p = problems.append
    for run in (run1, run2):
        problems += [f"{run.label}: {e}" for e in run.errors]
    if run1.identity.get("IS_ADMIN") != "0":
        p(f"run 1: must be a standard user (identity IS_ADMIN={run1.identity.get('IS_ADMIN')})")
    if run2.identity.get("IS_ADMIN") != "0":
        p(f"run 2: must be the standard user with Developer Mode (identity IS_ADMIN={run2.identity.get('IS_ADMIN')})")
    if run2.identity.get("LINK_PRIV") != "1":
        p(f"run 2: must be able to create symbolic links (identity LINK_PRIV={run2.identity.get('LINK_PRIV')})")
    cands = {run1.identity.get("CANDIDATE"), run2.identity.get("CANDIDATE"),
             run1.inventory_candidate, run2.inventory_candidate}
    if len(cands) != 1 or not re.fullmatch(r"[0-9a-f]{40}", next(iter(cands)) or ""):
        p(f"the runs don't all name one candidate commit: {sorted(map(str, cands))}")
    if run1.inventory is not None and run2.inventory is not None and run1.inventory != run2.inventory:
        p("the two runs' test inventories differ")
    for run in (run1, run2):
        L = run.label
        if run.exit_code != 0:
            p(f"{L}: exit code {run.exit_code}, must be 0")
        if not run.ok_summary:
            p(f"{L}: the summary line isn't OK")
        if not run.inventory:
            p(f"{L}: no test inventory, so completeness can't be shown")
            continue
        inv = set(run.inventory)
        if run.ran != len(inv):
            p(f"{L}: the summary says {run.ran} tests ran; the inventory has {len(inv)}")
        missing, extra = sorted(inv - set(run.results)), sorted(set(run.results) - inv)
        if missing:
            p(f"{L}: {len(missing)} inventory tests have no result in the log, e.g. {missing[:3]}")
        if extra:
            p(f"{L}: {len(extra)} results aren't in the inventory, e.g. {extra[:3]}")
        if run.duplicates:
            p(f"{L}: tests reported more than once: {sorted(set(run.duplicates))[:3]}")
        shorts = {short(k) for k in run.results}
        for key, (st, reason) in sorted(run.results.items()):
            s = short(key)
            if st == "skipped":
                if run is run1:
                    why = _skip_allowed_run1(s, reason, run.identity)
                else:
                    why = None if s in BY_DESIGN and BY_DESIGN[s].search(reason) else (
                        "it must run with link privileges" if s in LINK_TESTS else "A1 doesn't allow this skip")
                if why:
                    p(f"{L}: {s} skipped ({reason!r}): {why}")
            elif st not in ("ok", "expected failure"):
                p(f"{L}: {s} {st}")
        for cls in NEVER_SKIPPED_CLASSES:
            if not any(x.split(".")[0] == cls for x in shorts):
                p(f"{L}: no {cls} results: the class wasn't discovered")
        by_short = {short(k): v[0] for k, v in run.results.items()}
        for key in MUST_PASS + (tuple(sorted(LINK_TESTS)) if run is run2 else ()):
            if by_short.get(key, "missing") != "ok":
                p(f"{L}: {key} is {by_short.get(key, 'missing')}, must pass")
    return not problems, list(dict.fromkeys(problems))


def markdown(run1: Run, run2: Run, passed: bool, problems: list[str]) -> str:
    out = [f"## Checklist A1: {'PASS' if passed else 'FAIL'}", ""]
    for title, run in (("Run 1 (standard user)", run1), ("Run 2 (standard user, Developer Mode)", run2)):
        counts: dict = {}
        for st, _ in run.results.values():
            counts[st] = counts.get(st, 0) + 1
        out += [f"### {title}",
                f"Candidate {run.identity.get('CANDIDATE')}; inventory {len(run.inventory or [])}; ran {run.ran}; "
                f"exit {run.exit_code}; " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())),
                "Identity: " + ", ".join(f"{k}={v}" for k, v in sorted(run.identity.items()) if k != "CANDIDATE"), ""]
        skipped = sorted((short(k), r) for k, (st, r) in run.results.items() if st == "skipped")
        if skipped:
            out += ["| Skipped test | Reason |", "|---|---|"] + [f"| `{k}` | {r} |" for k, r in skipped] + [""]
    if problems:
        out += ["### Problems", ""] + [f"- {x}" for x in problems] + [""]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", required=True, help="folder with run1/run2 .log, .exit, -identity.txt, -inventory.txt")
    ap.add_argument("--markdown")
    a = ap.parse_args(argv)
    d = Path(a.dir)
    run1, run2 = load("run 1", d, "1"), load("run 2", d, "2")
    passed, problems = grade(run1, run2)
    md = markdown(run1, run2, passed, problems)
    print(md)
    if a.markdown:
        with open(a.markdown, "a", encoding="utf-8") as f:
            f.write(md + "\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
