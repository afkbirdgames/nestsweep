"""Write generated/THIRD_PARTY_LICENSES.txt: the full license text of every component bundled into
Nestsweep.exe, taken from the packages actually installed in the build environment.

Run before PyInstaller (CI and build.ps1 do). Fails if any bundled package's license text can't
be found, so a release can't ship without its notices. nestsweep.spec bundles the output, and the
app shows it under Settings > Licenses.

    python tools/gen_notices.py
"""
from __future__ import annotations

import importlib.metadata as md
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "generated" / "THIRD_PARTY_LICENSES.txt"
FALLBACK = ROOT / "third_party_licenses"
LICENSE_FILE = re.compile(r"(^|/)(licen[cs]e|copying|notice|authors)[^/]*$", re.I)


def bundled() -> list[str]:
    """Runtime packages from requirements.txt, plus PyInstaller (its bootloader is in the exe)."""
    names = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*([A-Za-z0-9_.-]+)\s*==", line)
        if m:
            names.append(m.group(1))
    return names + ["pyinstaller"]


def texts(name: str) -> list[tuple[str, str]]:
    dist = md.distribution(name)
    out = []
    for f in dist.files or []:
        if LICENSE_FILE.search(str(f)) and ".dist-info" in str(f):
            try:
                out.append((str(f).split("/")[-1], Path(f.locate()).read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
    fb = FALLBACK / f"{re.sub(r'[-.]', '_', name.lower())}.txt"
    if not out and fb.is_file():
        out.append((fb.name, fb.read_text(encoding="utf-8")))
    return out


def python_license() -> str | None:
    for p in (Path(sys.base_prefix) / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE"):
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
    return None


def main() -> int:
    parts, missing = [], []
    head = ("Third-party licenses for the components bundled into Nestsweep.exe.\n"
            "Generated from the build environment by tools/gen_notices.py.\n")
    for name in bundled():
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            missing.append(f"{name} (not installed)")
            continue
        found = texts(name)
        if not found:
            missing.append(name)
            continue
        for fname, text in found:
            parts.append(f"{'=' * 78}\n{dist.metadata['Name']} {dist.version} - {fname}\n{'=' * 78}\n{text.strip()}\n")
    py = python_license()
    if py:
        parts.insert(0, f"{'=' * 78}\nPython {sys.version.split()[0]} runtime - LICENSE\n{'=' * 78}\n{py.strip()}\n")
    elif sys.platform == "win32":
        missing.append("Python runtime LICENSE.txt")
    if missing:
        print("No license text found for: " + ", ".join(missing), file=sys.stderr)
        return 1
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(head + "\n" + "\n".join(parts), encoding="utf-8")
    print(f"Wrote {OUT} ({len(parts)} license texts)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
