"""Write the candidate's complete test inventory: every test id that
`python -m unittest discover -s tests` loads, one per line, after a "# candidate <sha>" header.

Run from inside each A1 run (same Python, same user, same checkout) by Invoke-A1.ps1. The grader
requires every id here to have exactly one result in that run's log, so a truncated or partial log
can't pass. A module that fails to import makes this exit non-zero (the loader would otherwise
replace it with a single placeholder test).

    python acceptance/a1_inventory.py --repo C:\\accept\\candidate --out run1-inventory.txt
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import unittest
from pathlib import Path


def candidate_sha(repo: Path) -> str:
    if os.environ.get("NSLAB_CANDIDATE"):         # set by Invoke-A1.ps1, which checked it
        return os.environ["NSLAB_CANDIDATE"]
    f = repo / "COMMIT_SHA.txt"                    # VM checkouts are commit zips (Install-GuestTools)
    if f.is_file():
        return f.read_text(encoding="utf-8").strip()
    cp = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
    return cp.stdout.strip() if cp.returncode == 0 else ""


def test_ids(suite) -> list[str]:
    out = []
    for t in suite:
        out += test_ids(t) if isinstance(t, unittest.TestSuite) else [t.id()]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    repo = Path(a.repo).resolve()
    sha = candidate_sha(repo)
    os.chdir(repo)
    sys.path.insert(0, str(repo))                  # as `python -m unittest` from the checkout has it
    loader = unittest.TestLoader()
    ids = test_ids(loader.discover("tests"))
    failed = [i for i in ids if i.startswith("unittest.loader.")] + list(loader.errors)
    if failed or not ids:
        print("test discovery failed:\n" + "\n".join(map(str, failed or ["no tests found"])), file=sys.stderr)
        return 1
    if len(set(ids)) != len(ids):
        print("duplicate test ids in discovery", file=sys.stderr)
        return 1
    Path(a.out).write_text(f"# candidate {sha}\n" + "\n".join(sorted(ids)) + "\n", encoding="utf-8")
    print(f"{len(ids)} tests, candidate {sha or '(unknown)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
