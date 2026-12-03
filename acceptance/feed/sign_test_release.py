"""Sign a TEST release on the test feed, with the pinned TEST key only.

The real tools/release_sign.py verifies GitHub's attestation for a hard-coded repository and signs
only with a key listed in the checkout's updater.PUBLIC_KEYS. This runs a temporary copy of it with
REPO set to FEED, inside the test-build checkout (Publish-TestRelease.ps1's fresh clone at the
tag), after checking:
  * the checkout's updater names FEED and trusts exactly the pinned test key
    (acceptance/feed/test-key.txt, committed in the tooling before any production key existed).
    Because release_sign.py refuses any key not in that list, only the pinned test key can sign;
    a production key, wherever it is stored, is refused;
  * the key file isn't in the production key folder (%USERPROFILE%\\.nestsweep-release-key).
Afterwards the manifest must carry the pinned key id and TEST BUILD notes. The copy is deleted;
the real tool is never modified.

    python sign_test_release.py --checkout <fresh feed clone at the tag> --key D:\\NestsweepLab\\testkey\\nestsweep-release.key.pem \\
        -- --exe Nestsweep.exe --version 1.0.6 --notes-file notes.txt --expect-sha256 <hex> --commit <tag commit>
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_test_build import FEED, KEY_LINE, pinned_key_line  # noqa: E402

PROD_REPO = "afkbirdgames/nestsweep"
PROD_KEY_DIR = Path(os.environ.get("USERPROFILE") or Path.home()) / ".nestsweep-release-key"


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        raise SystemExit("put the release_sign.py sign arguments after --")
    cut = argv.index("--")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--checkout", required=True)
    ap.add_argument("--key", required=True)
    a = ap.parse_args(argv[:cut])
    sign_args = argv[cut + 1:]
    if "--key" in sign_args:
        raise SystemExit("give the key with this script's --key only")
    key = Path(a.key).resolve()
    prod = PROD_KEY_DIR.resolve()
    if key == prod or prod in key.parents:
        raise SystemExit("refusing: that is the production key folder; use the separate test key")
    pinned = pinned_key_line()
    kid = KEY_LINE.fullmatch(pinned).group(1)
    root = Path(a.checkout).resolve()
    updater_src = (root / "nestsweep" / "updater.py").read_text(encoding="utf-8")
    if f'REPO = "{FEED}"' not in updater_src:
        raise SystemExit("refusing: the checkout's updater doesn't name the test feed")
    trust = [ln.strip() for ln in updater_src.splitlines() if ln.startswith("PUBLIC_KEYS")]
    if trust != [pinned]:
        raise SystemExit(f"refusing: the checkout must trust exactly the pinned test key {kid}, found {trust}")
    real = (root / "tools" / "release_sign.py").read_text(encoding="utf-8")
    line = f'REPO = "{PROD_REPO}"'
    if real.count(line) != 1:
        raise SystemExit("tools/release_sign.py doesn't have the expected REPO line")
    copy = root / "tools" / f"_release_sign_test_{uuid.uuid4().hex[:8]}.py"
    copy.write_text(real.replace(line, f'REPO = "{FEED}"'), encoding="utf-8")
    try:
        rc = subprocess.run([sys.executable, str(copy), "sign", *sign_args, "--key", str(key)], cwd=root).returncode
    finally:
        copy.unlink(missing_ok=True)
    if rc != 0:
        return rc
    exe = Path(sign_args[sign_args.index("--exe") + 1])
    manifest = exe.with_name("Nestsweep.release.json")
    env = json.loads(manifest.read_text(encoding="utf-8"))
    notes = json.loads(base64.b64decode(env["payload"]))["notes"]
    if env.get("key_id") != kid or not notes.startswith("TEST BUILD"):
        raise SystemExit(f"refusing the result: manifest key {env.get('key_id')} (want {kid}), notes {notes[:40]!r}")
    print(f"Signed with the pinned test key {kid}; notes say TEST BUILD.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
