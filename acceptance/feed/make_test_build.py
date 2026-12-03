"""Turn a fresh clone of the labelled test feed into the source of one test build.

The only feed this ever targets is FEED (hard-coded; there is no option to name another).

  prepare        (run by Publish-TestRelease.ps1 on a fresh clone of the feed's main, which is the
                 candidate plus one labelling commit)
                 - updater.REPO -> FEED; updater.PUBLIC_KEYS -> the pinned TEST key only
                   (acceptance/feed/test-key.txt, committed in this tooling);
                 - the version (1.0.5 installed client, 1.0.6 good or broken update, 1.0.7 next);
                 - the feed's build.yml gets ONE extra step, after the normal tests and the license
                   notices and before PyInstaller: "apply-fixture" below. So the product is tested
                   unbroken, the deliberate failure is packaged, and the build-provenance
                   attestation covers the exe that actually contains it. The draft release the
                   workflow creates is titled TEST ONLY from the start;
                 - copies this script to .nslab/ with the variant in .nslab/fixture.txt.
                 Every edit is an exact replacement that must match once; the full diff is printed
                 and saved (--diff-out) as evidence.
  prepare-legacy the checkout is v1.0.4 (C2's client): only REPO changes.
  apply-fixture  (run by the feed's workflow) applies the variant: good (nothing) | E1 (raise before
                 the window opens) | E2 (app_ready never returns) | E3a (rules.ini left out of the
                 bundle) | E3b (an empty rules.ini). Prints the diff into the build log.

    python make_test_build.py prepare --checkout <fresh feed clone> --version 1.0.6 --variant E2 --diff-out E2.diff
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

FEED = "afkbirdgames/nestsweep-update-test"
PROD_REPO_LINE = 'REPO = "afkbirdgames/nestsweep"'
PROD_KEYS = "PUBLIC_KEYS: dict[str, str] = {}"
PINNED_KEY_FILE = Path(__file__).resolve().with_name("test-key.txt")
KEY_LINE = re.compile(r'PUBLIC_KEYS: dict\[str, str\] = \{"([0-9a-f]{16})": "([A-Za-z0-9+/]{43}=)"\}')

FIXTURE_STEP = (
    '      - name: "TEST ONLY: apply the deliberate test fixture (after the normal tests, before packaging)"\n'
    '        run: python .nslab/make_test_build.py apply-fixture --checkout .\n')
WORKFLOW_EDITS = [
    # (old, new): the fixture step goes right before the Build step
    ("      - name: Build\n        shell: pwsh\n", FIXTURE_STEP + "      - name: Build\n        shell: pwsh\n"),
    ('--title "Nestsweep ${TAG#v}"', '--title "TEST ONLY ${TAG} ({variant}): not for use"'),
    ('--notes "Draft. Before publishing: sign with tools/release_sign.py and upload Nestsweep.release.json (see RELEASING.md)."',
     '--notes "TEST BUILD ({variant}), NOT FOR USE: Nestsweep release acceptance testing only. Real Nestsweep: https://github.com/afkbirdgames/nestsweep"'),
]
# Order the attested artifact depends on: tests, then the fixture, then packaging, then attestation.
WORKFLOW_ORDER = ("      - name: Run tests\n", FIXTURE_STEP, "      - name: Build\n", "      - name: Build provenance\n")

VARIANTS = {
    "good": [],
    "E1": [("nestsweep/__main__.py", "    from .app import main as app_main\n",
            "    raise RuntimeError(\"acceptance E1: crash before the window opens\")\n"
            "    from .app import main as app_main\n")],
    "E2": [("nestsweep/api.py", "        if not self._ready:\n            try:\n                self_check()\n",
            "        time.sleep(10 ** 9)                    # acceptance E2: never becomes ready\n"
            "        if not self._ready:\n            try:\n                self_check()\n")],
    "E3a": [("nestsweep.spec", 'datas = [("nestsweep/rules.ini", "nestsweep")]', "datas = []  # acceptance E3a: no rules.ini")],
    "E3b": [],   # rules.ini emptied below
}
E3B_RULES = "[Rule Vars]\n"


def _read(p: Path) -> str:
    with open(p, encoding="utf-8", newline="") as f:          # keep the file's own line endings
        return f.read()


def _write(p: Path, text: str) -> None:
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def replace_once(path: Path, old: str, new: str) -> None:
    text = _read(path)
    eol = "\r\n" if "\r\n" in text else "\n"
    old, new = old.replace("\n", eol), new.replace("\n", eol)
    n = text.count(old)
    if n != 1:
        raise SystemExit(f"{path}: expected exactly one {old!r}, found {n}. Is this the expected checkout?")
    _write(path, text.replace(old, new))


def set_version(root: Path, version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit("versions are three-part (the updater and signer reject 1.0.5.1)")
    cur = re.search(r'__version__ = "([^"]+)"', _read(root / "nestsweep/__init__.py")).group(1)
    if cur == version:
        return
    replace_once(root / "nestsweep/__init__.py", f'__version__ = "{cur}"', f'__version__ = "{version}"')
    vi = root / "version_info.txt"
    a, b = cur.split("."), version.split(".")
    text = _read(vi)
    old_t, new_t = f"({', '.join(a)}, 0)", f"({', '.join(b)}, 0)"
    if text.count(old_t) != 2 or text.count(f"'{cur}'") != 2:
        raise SystemExit("version_info.txt doesn't have the expected two tuples and two strings")
    _write(vi, text.replace(old_t, new_t).replace(f"'{cur}'", f"'{version}'"))


def pinned_key_line(override: str | None = None) -> str:
    src = Path(override) if override else PINNED_KEY_FILE
    if not src.is_file():
        raise SystemExit(f"{PINNED_KEY_FILE.name} isn't in this tooling yet: generate the TEST key and have its "
                         "PUBLIC_KEYS line committed there (docs/LAB-SETUP.md)")
    line = src.read_text(encoding="utf-8").strip()
    if not KEY_LINE.fullmatch(line):
        raise SystemExit(f"{src} must hold exactly the one-key PUBLIC_KEYS line keygen printed")
    return line


def _git(root: Path, *a: str) -> str:
    cp = subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True)
    if cp.returncode != 0:
        raise SystemExit(f"git {' '.join(a)} failed: {cp.stderr.strip()}")
    return cp.stdout


def _require_clean(root: Path) -> None:
    if _git(root, "status", "--porcelain"):
        raise SystemExit("the checkout isn't clean: start from a fresh clone")


def _evidence(root: Path, diff_out: str | None) -> None:
    _git(root, "add", "-A")
    diff = _git(root, "diff", "--cached")
    print(diff)
    if diff_out:
        Path(diff_out).write_text(diff, encoding="utf-8")


def prepare(a) -> int:
    root = Path(a.checkout).resolve()
    _require_clean(root)
    replace_once(root / "nestsweep/updater.py", PROD_REPO_LINE, f'REPO = "{FEED}"')
    replace_once(root / "nestsweep/updater.py", PROD_KEYS, pinned_key_line(a.test_keys_file))
    set_version(root, a.version)
    wf = root / ".github/workflows/build.yml"
    for old, new in WORKFLOW_EDITS:
        replace_once(wf, old, new.replace("{variant}", a.variant))
    text = _read(wf).replace("\r\n", "\n")
    pos = [text.find(s) for s in WORKFLOW_ORDER]
    if -1 in pos or pos != sorted(pos):
        raise SystemExit("the feed workflow doesn't run tests -> fixture -> build -> attestation in that order")
    nslab = root / ".nslab"
    nslab.mkdir()
    shutil.copyfile(__file__, nslab / "make_test_build.py")
    (nslab / "fixture.txt").write_text(a.variant + "\n", encoding="utf-8")
    _evidence(root, a.diff_out)
    return 0


def prepare_legacy(a) -> int:
    root = Path(a.checkout).resolve()
    _require_clean(root)
    replace_once(root / "nestsweep/updater.py", PROD_REPO_LINE, f'REPO = "{FEED}"')
    _evidence(root, a.diff_out)
    return 0


def apply_fixture(a) -> int:
    root = Path(a.checkout).resolve()
    variant = (root / ".nslab" / "fixture.txt").read_text(encoding="utf-8").strip()
    if variant not in VARIANTS:
        raise SystemExit(f"unknown fixture {variant!r}")
    if f'REPO = "{FEED}"' not in _read(root / "nestsweep/updater.py"):
        raise SystemExit("refusing: this checkout's updater doesn't point at the test feed")
    for rel, old, new in VARIANTS[variant]:
        replace_once(root / rel, old, new)
    if variant == "E3b":
        _write(root / "nestsweep/rules.ini", E3B_RULES)
    print(f"Applied test fixture {variant} (after the normal tests, before packaging):")
    print(_git(root, "diff", "--", "nestsweep", "nestsweep.spec") or "(no product change: the good build)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--checkout", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--variant", default="good", choices=sorted(VARIANTS))
    p.add_argument("--diff-out")
    p.add_argument("--test-keys-file", help=argparse.SUPPRESS)   # CI demo only: a throwaway key; never signable
    lg = sub.add_parser("prepare-legacy")
    lg.add_argument("--checkout", required=True)
    lg.add_argument("--diff-out")
    fx = sub.add_parser("apply-fixture")
    fx.add_argument("--checkout", required=True)
    a = ap.parse_args(argv)
    return {"prepare": prepare, "prepare-legacy": prepare_legacy, "apply-fixture": apply_fixture}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
