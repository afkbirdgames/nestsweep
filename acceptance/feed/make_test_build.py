"""Turn a checkout of the audited candidate (or of v1.0.4, for C2) into one test build.

Every change is an exact text replacement that must match exactly once in the audited source, so
a test build can never drift from the candidate by more than what is printed. The full diff is
printed (and written with --diff-out) for attaching to the checklist results.

Changes, per docs/RELEASE-CHECKLIST.md "Keys, versions and the test feed":
  always       updater.REPO -> the public test feed; updater.PUBLIC_KEYS -> the test key only
  --version    nestsweep.__version__ and version_info.txt (1.0.5 = installed test client,
               1.0.6 = good or broken update, 1.0.7 = second good update)
  --variant    good | E1 (raise before the window opens) | E2 (app_ready never returns)
               | E3a (rules.ini left out of the bundle) | E3b (an empty rules.ini)
  --legacy-104 the checkout is the v1.0.4 tag: only REPO changes (C2); no key, no version change

    python make_test_build.py --checkout C:\\accept\\fork --feed afkbirdgames/nestsweep-update-test \\
        --test-keys-file test-public-keys.txt --version 1.0.6 --variant E2 --diff-out E2.diff
Then commit the result on a branch of the *fork* and push tag v<version> there; the fork's own
build.yml builds and attests it.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PROD_REPO = 'REPO = "afkbirdgames/nestsweep"'
PROD_KEYS = "PUBLIC_KEYS: dict[str, str] = {}"


def replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    n = text.count(old)
    if n != 1:
        raise SystemExit(f"{path}: expected exactly one {old!r}, found {n}. Is this the audited checkout?")
    path.write_text(text.replace(old, new), encoding="utf-8")


def set_version(root: Path, version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit("versions are three-part (the updater and signer reject 1.0.5.1)")
    cur = re.search(r'__version__ = "([^"]+)"', (root / "nestsweep/__init__.py").read_text()).group(1)
    if cur == version:
        return
    replace_once(root / "nestsweep/__init__.py", f'__version__ = "{cur}"', f'__version__ = "{version}"')
    vi = root / "version_info.txt"
    a, b = cur.split("."), version.split(".")
    text = vi.read_text(encoding="utf-8")
    old_t, new_t = f"({', '.join(a)}, 0)", f"({', '.join(b)}, 0)"
    if text.count(old_t) != 2 or text.count(f"'{cur}'") != 2:
        raise SystemExit("version_info.txt doesn't have the expected two tuples and two strings")
    vi.write_text(text.replace(old_t, new_t).replace(f"'{cur}'", f"'{version}'"), encoding="utf-8")


VARIANTS = {
    "good": [],
    "E1": [("nestsweep/__main__.py", "    from .app import main as app_main\n",
            "    raise RuntimeError(\"acceptance E1: crash before the window opens\")\n"
            "    from .app import main as app_main\n")],
    "E2": [("nestsweep/api.py", "        if not self._ready:\n            try:\n                self_check()\n",
            "        time.sleep(10 ** 9)                    # acceptance E2: never becomes ready\n"
            "        if not self._ready:\n            try:\n                self_check()\n")],
    "E3a": [("nestsweep.spec", 'datas = [("nestsweep/rules.ini", "nestsweep")]', "datas = []  # acceptance E3a: no rules.ini")],
    "E3b": [],   # handled below: rules.ini emptied
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--checkout", required=True)
    ap.add_argument("--feed", required=True, help="owner/repo of the public test feed")
    ap.add_argument("--test-keys-file", help="file holding the PUBLIC_KEYS line printed by keygen for the TEST key")
    ap.add_argument("--version")
    ap.add_argument("--variant", default="good", choices=sorted(VARIANTS))
    ap.add_argument("--legacy-104", action="store_true")
    ap.add_argument("--diff-out")
    a = ap.parse_args(argv)
    root = Path(a.checkout)
    if a.feed.lower() == "afkbirdgames/nestsweep":
        raise SystemExit("the feed must be the test fork, never the production repository")
    if subprocess.run(["git", "-C", str(root), "diff", "--quiet"]).returncode != 0:
        raise SystemExit("the checkout has uncommitted changes: start from a clean checkout")
    replace_once(root / "nestsweep/updater.py", PROD_REPO, f'REPO = "{a.feed}"')
    if not a.legacy_104:
        if not a.test_keys_file or not a.version:
            raise SystemExit("--test-keys-file and --version are required (except with --legacy-104)")
        line = Path(a.test_keys_file).read_text(encoding="utf-8").strip()
        m = re.fullmatch(r"PUBLIC_KEYS: dict\[str, str\] = \{\s*\"[0-9a-f]{16}\": \"[A-Za-z0-9+/=]{44}\",?\s*\}", line)
        if not m:
            raise SystemExit("the test keys file must hold exactly the one-key PUBLIC_KEYS line keygen printed")
        replace_once(root / "nestsweep/updater.py", PROD_KEYS, line)
        set_version(root, a.version)
        for rel, old, new in VARIANTS[a.variant]:
            replace_once(root / rel, old, new)
        if a.variant == "E3b":
            (root / "nestsweep/rules.ini").write_text("[Rule Vars]\n", encoding="utf-8")
    diff = subprocess.run(["git", "-C", str(root), "diff"], capture_output=True, text=True).stdout
    print(diff)
    if a.diff_out:
        Path(a.diff_out).write_text(diff, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
