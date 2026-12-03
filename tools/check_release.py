"""Release gate, run by CI before a tagged build is attached to a draft release.

Fails unless:
  * the tag, nestsweep.__version__ and version_info.txt all agree,
  * for a release (--tag), updater.PUBLIC_KEYS holds at least one valid Ed25519 public key
    (without one, the shipped app could never verify an update); any key present must be valid,
  * the built exe exists, is newer than this run's start, and its own version resource matches.

    python tools/check_release.py --tag v1.0.5 [--exe dist/Nestsweep.exe --since <unix time>]
"""
from __future__ import annotations

import argparse
import base64
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def problems(tag: str, exe: str | None = None, since: float | None = None) -> list[str]:
    from nestsweep import __version__, updater
    out = []
    if tag and tag != "v" + __version__:
        out.append(f"tag {tag} doesn't match nestsweep.__version__ {__version__}")
    vi = (ROOT / "version_info.txt").read_text(encoding="utf-8")
    want = tuple(int(x) for x in __version__.split("."))
    if f"filevers=({want[0]}, {want[1]}, {want[2]}, 0)" not in vi or f"'ProductVersion', '{__version__}'" not in vi:
        out.append(f"version_info.txt doesn't say {__version__}")
    if tag and not updater.PUBLIC_KEYS:
        out.append("updater.PUBLIC_KEYS is empty: run tools/release_sign.py keygen and paste the key")
    for kid, key in updater.PUBLIC_KEYS.items():
        try:
            raw = base64.b64decode(key, validate=True)
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(raw)
            if updater.key_id(raw) != kid:
                out.append(f"key id {kid} doesn't match its key")
        except Exception as e:
            out.append(f"public key {kid} is invalid: {e}")
    if exe:
        p = Path(exe)
        if not p.is_file():
            out.append(f"{exe} wasn't built")
        else:
            if since and p.stat().st_mtime < since:
                out.append(f"{exe} is older than this build started (stale output)")
            if os.name == "nt":
                ver = _file_version(str(p))
                if ver != __version__:
                    out.append(f"{exe} reports version {ver!r}, expected {__version__}")
    return out


def _file_version(path: str) -> str:
    import subprocess
    cp = subprocess.run(["powershell", "-NoProfile", "-Command",
                         "(Get-Item -LiteralPath $env:P).VersionInfo.ProductVersion"],
                        capture_output=True, text=True, env={**os.environ, "P": path})
    return re.sub(r"\s+", "", cp.stdout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="")
    ap.add_argument("--exe")
    ap.add_argument("--since", type=float)
    a = ap.parse_args()
    bad = problems(a.tag, a.exe, a.since)
    for b in bad:
        print("RELEASE GATE: " + b, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
