"""Nestsweep release signing. Run on the maintainer's PC only; the private key never goes to
GitHub, CI or this repository.

  python tools/release_sign.py keygen
      Creates the Ed25519 signing key (passphrase-protected) in %USERPROFILE%\\.nestsweep-release-key
      and prints the PUBLIC_KEYS line to paste into nestsweep/updater.py. Do this once. Back the
      key folder up somewhere offline: losing it means existing installs can't verify updates.

  python tools/release_sign.py sign --exe Nestsweep.exe --version 1.0.5 --expect-sha256 <CI digest>
                                    --commit <git rev-parse v1.0.5^{commit}>
                                    [--min-safe 1.0.5] [--notes-file notes.txt]
      Writes Nestsweep.release.json next to the exe: the signed manifest the app checks. The exe is
      read once into a private copy, and every check below runs on that one copy, which is also
      what gets signed. Before the key is even opened it requires, and refuses on any mismatch:
        * the copy's SHA-256 equals --expect-sha256 (the digest the CI run printed),
        * its own version resource says --version,
        * GitHub's build-provenance attestation for exactly these bytes was made by this
          repository's build.yml, for tag v<version>, from commit --commit, on a GitHub-hosted
          runner (needs the GitHub CLI, `gh`).
      By default the release is a mandatory safety update (--min-safe = --version). For an optional
      release pass the previous minimum, e.g. --min-safe 1.0.5 for a 1.0.6 that isn't safety-critical.

  python tools/release_sign.py verify --manifest Nestsweep.release.json --exe Nestsweep.exe
      Checks a manifest and exe exactly as the app will (using the keys in updater.py).
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "afkbirdgames/nestsweep"
KEY_DIR = Path(os.environ.get("USERPROFILE") or Path.home()) / ".nestsweep-release-key"
KEY_FILE = "nestsweep-release.key.pem"


def _crypto():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return serialization, Ed25519PrivateKey


def _key_id(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


def _public_raw(priv) -> bytes:
    serialization, _ = _crypto()
    return priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def keygen(args) -> int:
    serialization, Ed25519PrivateKey = _crypto()
    out = Path(args.dir or KEY_DIR)
    if ROOT == out or ROOT in out.resolve().parents:
        print("Refusing to put the private key inside the repository.", file=sys.stderr)
        return 1
    path = out / KEY_FILE
    if path.exists():
        print(f"{path} already exists. Not overwriting it.", file=sys.stderr)
        return 1
    pw = getpass.getpass("Passphrase for the signing key (you'll need it for every release): ").encode()
    if len(pw) < 12 or pw != getpass.getpass("Again: ").encode():
        print("Passphrases must match and be at least 12 characters.", file=sys.stderr)
        return 1
    priv = Ed25519PrivateKey.generate()
    out.mkdir(parents=True, exist_ok=True)
    path.write_bytes(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.BestAvailableEncryption(pw)))
    raw = _public_raw(priv)
    print(f"Private key written to {path}. Back up that folder offline.\n")
    print("Paste this into nestsweep/updater.py as the PUBLIC_KEYS line:\n")
    print(f'PUBLIC_KEYS: dict[str, str] = {{"{_key_id(raw)}": "{base64.b64encode(raw).decode()}"}}\n')
    print(f"Public key fingerprint (publish it on afkbird.com and in the README): {_key_id(raw)}")
    return 0


def _load_key(path: Path):
    serialization, _ = _crypto()
    pw = getpass.getpass("Signing key passphrase: ").encode()
    return serialization.load_pem_private_key(path.read_bytes(), password=pw)


def _v(s: str) -> str:
    if not re.fullmatch(r"\d+\.\d+\.\d+", s or ""):
        raise SystemExit(f"not a version: {s!r} (expected like 1.0.5)")
    return s


def exe_version(path: Path) -> str:
    """ProductVersion from the exe's own version resource (pefile is a pinned build dependency)."""
    import pefile
    pe = pefile.PE(str(path), fast_load=True)
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
    for info in getattr(pe, "FileInfo", None) or []:
        for entry in info:
            for table in getattr(entry, "StringTable", []) or []:
                v = table.entries.get(b"ProductVersion")
                if v:
                    return v.decode("utf-8", "replace").strip()
    return ""


def attestation_ok(exe: Path, version: str, commit: str) -> tuple[bool, str]:
    """GitHub's provenance attestation: this file, built by build.yml in this repo, for this tag,
    from this exact commit."""
    identity = f"https://github.com/{REPO}/.github/workflows/build.yml@refs/tags/v{version}"
    cmd = ["gh", "attestation", "verify", str(exe), "--repo", REPO, "--cert-identity", identity,
           "--source-ref", f"refs/tags/v{version}", "--source-digest", commit,
           "--deny-self-hosted-runners", "--format", "json"]
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"couldn't run the GitHub CLI ({e})"
    return cp.returncode == 0, (cp.stderr or cp.stdout).strip()[-500:]


def sign(args) -> int:
    sys.path.insert(0, str(ROOT))
    from nestsweep import updater
    exe = Path(args.exe)
    commit = (args.commit or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        print("--commit must be the full commit the tag points to (git rev-parse v<version>^{commit}).", file=sys.stderr)
        return 1
    # One read. Everything below checks, and signs, this private copy, never the original path.
    import tempfile
    stage_dir = Path(tempfile.mkdtemp(prefix="nestsweep-sign-"))
    staged = stage_dir / "Nestsweep.exe"
    data = exe.read_bytes()
    staged.write_bytes(data)
    try:
        return _sign_staged(args, exe, staged, data, commit, updater)
    finally:
        try:
            staged.unlink()
            stage_dir.rmdir()
        except OSError:
            pass


def _sign_staged(args, exe: Path, staged: Path, data: bytes, commit: str, updater) -> int:
    if data[:2] != b"MZ" or staged.read_bytes() != data:
        print("That isn't a Windows exe.", file=sys.stderr)
        return 1
    sha = hashlib.sha256(data).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", (args.expect_sha256 or "").strip().lower()):
        print("--expect-sha256 (the digest from the CI run summary) is required.", file=sys.stderr)
        return 1
    if sha != args.expect_sha256.strip().lower():
        print(f"The exe's SHA-256 is {sha}, not the one CI reported. Not signing.", file=sys.stderr)
        return 1
    version = _v(args.version)
    embedded = exe_version(staged)
    if embedded != version:
        print(f"The exe says it is version {embedded or '(none)'}, not {version}. Not signing.", file=sys.stderr)
        return 1
    ok, why = attestation_ok(staged, version, commit)
    if not ok:
        print(f"GitHub's build attestation for this exe doesn't check out for v{version}: {why}\nNot signing.",
              file=sys.stderr)
        return 1
    min_safe = _v(args.min_safe or version)
    if tuple(map(int, min_safe.split("."))) > tuple(map(int, version.split("."))):
        print("--min-safe can't be newer than --version.", file=sys.stderr)
        return 1
    notes = Path(args.notes_file).read_text(encoding="utf-8").strip() if args.notes_file else ""
    payload = {"format": 1, "app": "nestsweep", "channel": updater.CHANNEL, "version": version, "tag": "v" + version,
               "min_safe_version": min_safe, "exe": {"name": updater.EXE_ASSET, "sha256": sha, "size": len(data)},
               "notes": notes[:4000]}
    payload_bytes = json.dumps(payload, indent=1, sort_keys=True).encode("utf-8")
    priv = _load_key(Path(args.key or (KEY_DIR / KEY_FILE)))
    raw = _public_raw(priv)
    kid = _key_id(raw)
    if updater.PUBLIC_KEYS.get(kid) != base64.b64encode(raw).decode():
        print(f"Key {kid} isn't in updater.PUBLIC_KEYS, so the app would reject this release.", file=sys.stderr)
        return 1
    env = {"format": 1, "key_id": kid, "payload": base64.b64encode(payload_bytes).decode(),
           "signature": base64.b64encode(priv.sign(payload_bytes)).decode()}
    out = exe.with_name(updater.MANIFEST_ASSET)
    out.write_text(json.dumps(env, indent=1), encoding="utf-8")
    updater.verify_manifest(out.read_bytes())               # round-trip check with the app's own code
    print(f"Wrote {out}\n  version {version}, minimum safe {min_safe}\n  exe {sha} ({len(data)} bytes)")
    return 0


def verify(args) -> int:
    sys.path.insert(0, str(ROOT))
    from nestsweep import updater
    p = updater.verify_manifest(Path(args.manifest).read_bytes())
    data = Path(args.exe).read_bytes()
    ok = hashlib.sha256(data).hexdigest() == p["exe"]["sha256"] and len(data) == p["exe"]["size"]
    print(json.dumps({k: v for k, v in p.items() if k != "notes"}, indent=1))
    print("exe matches the signed manifest" if ok else "EXE DOES NOT MATCH THE SIGNED MANIFEST")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--dir")
    s = sub.add_parser("sign")
    s.add_argument("--exe", required=True)
    s.add_argument("--version", required=True)
    s.add_argument("--min-safe")
    s.add_argument("--notes-file")
    s.add_argument("--expect-sha256", required=True)
    s.add_argument("--commit", required=True)
    s.add_argument("--key")
    v = sub.add_parser("verify")
    v.add_argument("--manifest", required=True)
    v.add_argument("--exe", required=True)
    args = ap.parse_args(argv)
    return {"keygen": keygen, "sign": sign, "verify": verify}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
