"""Sign a TEST release on the public test feed, with the TEST key only.

The real tools/release_sign.py checks GitHub's attestation against a hard-coded repository and
requires the key to be in updater.PUBLIC_KEYS. For a test release both must point at the test
fork, so this runs a temporary copy of the signing tool with its REPO line changed, from inside the
test-build checkout (whose updater.PUBLIC_KEYS already holds only the test key, see
make_test_build.py). The copy is deleted afterwards; the real tool is never modified.

Refuses: the production repository as the feed, any key in the production key folder
(%USERPROFILE%\\.nestsweep-release-key), and a checkout whose updater still names production.

    python sign_test_release.py --checkout C:\\accept\\fork --feed afkbirdgames/nestsweep-update-test \\
        --key C:\\accept\\testkey\\nestsweep-release.key.pem -- --exe Nestsweep.exe --version 1.0.6 \\
        --notes-file notes.txt --expect-sha256 <from the fork's run summary> --commit <fork tag commit>
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

PROD_REPO = "afkbirdgames/nestsweep"
PROD_KEY_DIR = Path(os.environ.get("USERPROFILE") or Path.home()) / ".nestsweep-release-key"


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        raise SystemExit("put the release_sign.py sign arguments after --")
    cut = argv.index("--")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--checkout", required=True)
    ap.add_argument("--feed", required=True)
    ap.add_argument("--key", required=True)
    a = ap.parse_args(argv[:cut])
    sign_args = argv[cut + 1:]
    if a.feed.lower() == PROD_REPO:
        raise SystemExit("refusing: the feed is the production repository")
    key = Path(a.key).resolve()
    if key.parent == PROD_KEY_DIR.resolve() or str(key).lower().startswith(str(PROD_KEY_DIR.resolve()).lower()):
        raise SystemExit("refusing: that is the production key folder; use the separate test key")
    if "--key" in sign_args:
        raise SystemExit("give the key with this script's --key only")
    root = Path(a.checkout).resolve()
    updater_src = (root / "nestsweep" / "updater.py").read_text(encoding="utf-8")
    if f'REPO = "{a.feed}"' not in updater_src:
        raise SystemExit("the checkout's updater doesn't name this feed: build it with make_test_build.py first")
    real = (root / "tools" / "release_sign.py").read_text(encoding="utf-8")
    line = f'REPO = "{PROD_REPO}"'
    if real.count(line) != 1:
        raise SystemExit("tools/release_sign.py doesn't have the expected REPO line")
    copy = root / "tools" / f"_release_sign_test_{uuid.uuid4().hex[:8]}.py"
    copy.write_text(real.replace(line, f'REPO = "{a.feed}"'), encoding="utf-8")
    try:
        if not re.search(re.escape(a.feed), copy.read_text(encoding="utf-8")):
            raise SystemExit("couldn't prepare the test copy")
        return subprocess.run([sys.executable, str(copy), "sign", *sign_args, "--key", str(key)], cwd=root).returncode
    finally:
        copy.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
