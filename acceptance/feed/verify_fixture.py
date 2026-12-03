"""Show that a packaged test build contains exactly its declared fixture, by reading the exe's own
PyInstaller archive (no need to run it):

  every build   nestsweep.updater names the test feed and the test key; no production repository
  good          rules.ini packaged as in the source; no E1/E2 change
  E1            nestsweep.__main__ raises "acceptance E1: crash before the window opens"
  E2            Api.app_ready sleeps 10**9 seconds before anything else
  E3a           no rules.ini in the bundle
  E3b           rules.ini packaged, holding only "[Rule Vars]"

    python verify_fixture.py --exe dist/Nestsweep.exe --variant E2 --source <checkout> --key-id <16 hex>
"""
from __future__ import annotations

import argparse
import sys
import types
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

FEED = "afkbirdgames/nestsweep-update-test"


def consts(code) -> list:
    out = []
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            out += consts(c)
        elif isinstance(c, (tuple, frozenset)):
            out += list(c)
        else:
            out.append(c)
    return out


def find_code(code, name):
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            if c.co_name == name:
                return c
            hit = find_code(c, name)
            if hit:
                return hit
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--exe", required=True)
    ap.add_argument("--variant", required=True, choices=["good", "E1", "E2", "E3a", "E3b"])
    ap.add_argument("--source", required=True, help="the checkout it was built from (for the original rules.ini)")
    ap.add_argument("--key-id", required=True)
    a = ap.parse_args(argv)
    arch = CArchiveReader(a.exe)
    data = {k.replace("\\", "/"): k for k in arch.toc}          # every entry, by name (typecodes vary by platform)
    pyz = arch.open_embedded_archive(next(k for k, v in arch.toc.items() if v[-1] == "z"))
    updater = consts(pyz.extract("nestsweep.updater"))
    main_c = consts(pyz.extract("nestsweep.__main__"))
    ready = find_code(pyz.extract("nestsweep.api"), "app_ready")
    # Positive control: the bundle's data files are where this looks (else "absent" would mean nothing).
    licence = "nestsweep/LICENSE"
    if licence not in data:
        print(f"FAIL  can't find {licence} in the bundle: {sorted((k, v[-1]) for k, v in arch.toc.items())[:40]}")
        return 1
    rules = arch.extract(data["nestsweep/rules.ini"]) if "nestsweep/rules.ini" in data else None
    source_rules = Path(a.source, "nestsweep/rules.ini").read_bytes()
    e1 = "acceptance E1: crash before the window opens" in main_c
    e2 = ready is not None and 10 ** 9 in ready.co_consts and "sleep" in ready.co_names

    checks = [
        (True, f"positive control: {licence} found among {len(data)} bundle entries"),
        (FEED in updater, f"updater.REPO is {FEED}"),
        ("afkbirdgames/nestsweep" not in updater, "no production repository in the updater"),
        (a.key_id in updater, f"updater trusts the test key {a.key_id}"),
        (ready is not None, "Api.app_ready is in the bundle"),
    ]
    norm = (lambda b: b.replace(b"\r\n", b"\n")) if rules is not None else None
    if a.variant == "good":
        checks += [(rules is not None and norm(rules) == source_rules.replace(b"\r\n", b"\n"), "rules.ini packaged unchanged"),
                   (not e1, "no E1 crash"), (not e2, "no E2 hang")]
    elif a.variant == "E1":
        checks += [(e1, "E1: __main__ raises before the window opens"), (not e2, "no E2 hang"), (rules is not None, "rules.ini packaged")]
    elif a.variant == "E2":
        checks += [(e2, "E2: app_ready sleeps 10**9 s"), (not e1, "no E1 crash"), (rules is not None, "rules.ini packaged")]
    elif a.variant == "E3a":
        checks += [(rules is None, "E3a: no rules.ini in the bundle"), (not e1 and not e2, "no E1/E2 change")]
    elif a.variant == "E3b":
        checks += [(rules is not None and norm(rules).strip() == b"[Rule Vars]", "E3b: rules.ini is empty of rules"),
                   (not e1 and not e2, "no E1/E2 change")]
    for ok, what in checks:
        print(("PASS  " if ok else "FAIL  ") + what)
    return 0 if all(ok for ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
