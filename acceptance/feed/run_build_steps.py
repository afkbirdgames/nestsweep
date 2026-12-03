"""CI demonstration only: run one job of a (test-feed) build.yml the way GitHub runs it on a tag
push, in order, on this runner. `run:` steps execute with GitHub's own shell wrappers; action
(`uses:`) steps are listed but not run (checkout and setup-python are done by the calling job;
attestation and upload need the feed repository itself). ${{ }} expressions are limited to the
tag context; anything else stops the run rather than being guessed.

    python run_build_steps.py --workflow feed/.github/workflows/build.yml --job build --cwd feed --tag v1.0.6
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workflow", required=True)
    ap.add_argument("--job", required=True)
    ap.add_argument("--cwd", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--skip", action="append", default=[], help="a step name to skip, loudly (repeatable)")
    a = ap.parse_args(argv)
    names = [st.get("name") for st in yaml.safe_load(Path(a.workflow).read_text(encoding="utf-8"))["jobs"][a.job]["steps"]]
    for n in a.skip:
        if n not in names:
            raise SystemExit(f"--skip {n!r}: no such step")
    ctx = {"github.ref_type": "tag", "github.ref_name": a.tag, "github.ref": f"refs/tags/{a.tag}"}
    conditions = {"github.ref_type == 'tag'": True}

    def sub(text: str) -> str:
        def one(m):
            if m.group(1) not in ctx:
                raise SystemExit(f"unsupported expression ${{{{ {m.group(1)} }}}}")
            return ctx[m.group(1)]
        return EXPR.sub(one, text)

    steps = yaml.safe_load(Path(a.workflow).read_text(encoding="utf-8"))["jobs"][a.job]["steps"]
    tmp = Path(tempfile.mkdtemp(prefix="steps-"))
    env = dict(os.environ)
    env_file = tmp / "github_env"
    for i, st in enumerate(steps, 1):
        name = st.get("name") or st.get("uses") or st.get("run", "").splitlines()[0]
        if "if" in st and not conditions.get(str(st["if"]).strip(), None):
            if str(st["if"]).strip() not in conditions:
                raise SystemExit(f"step {i} ({name}): unsupported condition {st['if']!r}")
            print(f"::group::[{i}] skipped by its condition: {name}\n::endgroup::")
            continue
        if name in a.skip:
            print(f"::warning::[{i}] SKIPPED on request: {name}")
            continue
        if "uses" in st:
            print(f"[{i}] action (not run here): {name}  {st.get('with') or ''}")
            continue
        env_file.write_text("", encoding="utf-8")
        step_env = dict(env, GITHUB_ENV=str(env_file), **{k: sub(str(v)) for k, v in (st.get("env") or {}).items()})
        script = sub(st["run"])
        shell = st.get("shell", "pwsh")
        if shell == "pwsh":
            path = tmp / f"step{i}.ps1"
            path.write_text("$ErrorActionPreference = 'stop'\n" + script +
                            "\nif ((Test-Path -LiteralPath variable:\\LASTEXITCODE)) { exit $LASTEXITCODE }\n", encoding="utf-8")
            cmd = ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", f". '{path}'"]
        elif shell == "bash":
            path = tmp / f"step{i}.sh"
            path.write_text(script, encoding="utf-8")
            cmd = ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(path)]
        else:
            raise SystemExit(f"step {i} ({name}): unsupported shell {shell}")
        cwd = Path(a.cwd) / st.get("working-directory", ".")
        print(f"::group::[{i}] {name}", flush=True)
        rc = subprocess.run(cmd, cwd=cwd, env=step_env).returncode
        print("::endgroup::", flush=True)
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v
        if rc != 0:
            print(f"::error::step {i} ({name}) failed with exit code {rc}")
            return rc
        print(f"[{i}] ok: {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
