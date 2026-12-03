# v1.0.5 acceptance execution plan

How to work through [RELEASE-CHECKLIST.md](RELEASE-CHECKLIST.md) for the audited candidate, with
as much automated as is reasonable and **no pass criterion loosened**.

- This file and all acceptance tooling live on the `release-acceptance` branch. The candidate
  branch `v1.0.5-safety` stays frozen at `10aa122`.
- The release candidate will be the frozen code plus your key commit only. It will never contain
  the tooling.
- Nothing here tags, merges, publishes or generates the production key.

## 0. Status and decisions (2026-12-03)

**Candidate:** `049d745a836683aa43a644962765544facabd9d1`, adopted by the maintainer. It is
`10aa122` plus a one-line correction to a stale assertion in `tests/test_scans.py`; no product code
changes. Branch `v1.0.5-a1-testfix`. A separate comparison confirmed that this one line is the only
difference. `v1.0.5-safety` stays at `10aa122` as the audited history.

Why: the first full Windows run of A1 found that `ScanSmokeTest` still expected a plain list from
`qu_list`, which returns `{"items", "damaged"}` since round 6. The UI was already correct.

**CI results for `049d745`:**

| Check | Windows Server 2022 | Windows Server 2025 |
|---|---|---|
| A1, both runs | PASS (290 ok, 1 allowed skip) | PASS (290 ok, 1 allowed skip) |
| Candidate build (lint, notices, PyInstaller, release gate) | PASS (only the production key is reported missing, as expected) | (windows-latest) |
| F3 probe: the helper holds the lock, checked by the candidate's own `acquire_instance_lock()` | PASS | |

**Approved interpretations** (section 9): all four. Codex is to confirm that results carry forward
to the release candidate after the production key is added.

**A1 run 2** uses a standard user with Developer Mode on, an option A1 itself permits. About 12
tests of features that correctly refuse administrators fail when the suite runs elevated, because
they assume a non-elevated user.

**Codex review requested (lightweight):** the test-only commit and the acceptance tooling. This is
not a new product audit; the prompt is in section 11.

**Lab:** VirtualBox instead of VMware. VMware's download needs a Broadcom account and screening;
VirtualBox needs no account and installs Windows 11 unattended. See [LAB-SETUP.md](LAB-SETUP.md).

## 1. Who does what

| Where | What | How much is automated |
|---|---|---|
| **GitHub Actions** (`release-acceptance` branch) | A1 on Windows Server 2022/2025; the candidate build (lint, licence notices, PyInstaller, release gate); the pre-key exe artifact for sections H and I | Fully. Push the branch to re-run |
| **Windows 11 VM, then Windows 10 VM**, on your PC (VirtualBox) | A1 again on client Windows (run 1 genuinely without link privilege); everything in B–I that needs a real desktop, packaged exe, updates, resets and quarantine | Setup, A1, state snapshots, grading, hard resets and snapshots are scripted. Clicking in Nestsweep's UI and the x64dbg breakpoints are manual |
| **You** | Repo settings; the VirtualBox and ISO downloads; running the feed script; clicking through the UI rows; following RECOVERY.md in G2; later the production key, signing and publishing | Checklists and helper scripts reduce it to clicks and copy-paste |
| **Codex** | Confirm the test-only fix if you adopt it; review the evidence bundle before publishing; re-verify the RC diff (the key line) | — |

## 2. Every checklist row

Legend:
- **CI**: GitHub Actions, no input.
- **VM-S**: VM, scripted and graded by `state.py`.
- **VM-M**: VM, with manual UI steps (graded by script where possible).
- **You**: needs you.
- **Key**: whether the row needs the production key.

| Row | Where | Key | Notes |
|---|---|---|---|
| A1 | CI + VM-S | before; re-run on the RC | CI done (see section 0). VMs: `Invoke-NsLabA1`; graded by `a1_grade.py` |
| A2 | CI | before (equivalent); final on the RC tag | `acceptance.yml` mirrors `build.yml` on the exact commit. The literal A2 is the RC's own `build.yml` run |
| A3 | Codex | before; RC diff later | Done for `10aa122`; needs the test fix (if adopted) and the RC key line |
| A4 | You | before | Settings → General → Releases: immutability; Settings → Rules: `v*` tag ruleset; account 2FA |
| B1, B2 | You | **after** (it *is* the key step) | Do last, when everything pre-key has passed |
| B3 | VM-M | **after** | Production candidate pointed at the test feed must ignore test-key releases |
| B4 | VM-M | before | Test build; tampered manifest / third key / tampered exe |
| C1 | You | **after** | Draft, attestation, embedded key, three hashes agree |
| C2, C3 | VM-M | before | Rebuilt v1.0.4 (PyInstaller 6.11.1 / Python 3.11.9, the versions in v1.0.4's own CI log) updating to a candidate test build. For C3 the feed must first offer a verified newer build |
| C4 | You | before (G2) / at publish (README link live) | |
| D1–D4 | VM-M (click) + VM-S (grade) | before | Test key, test feed, 1.0.6 |
| E1–E5 | VM-M + VM-S | before | Broken 1.0.6 builds from `make_test_build.py`; snapshot restored between rows; E4 evidence by ProcMon command line |
| F1–F4 | VM-S mostly | before | ProcMon log for F1. F2 holds the exe open without delete sharing. **F3 uses `Hold-InstanceMutex.ps1`**, which opens *and owns* `Local\Nestsweep.SingleInstance` and writes evidence (`HANDLE_OPEN=1 OWNED=1`). It must run in the tester's own session. CI proves that, while it holds the mutex, the candidate's real `acquire_instance_lock()` is refused. F4 needs 1.0.7 on the feed |
| G1, G3, G4 | VM-S | before | Hard reset (`VBoxManage controlvm poweroff`), timed by a guest watcher |
| G9 | VM-S | before | **Not a reset.** `Stop-Watcher.ps1` stops only the old bootloader and its Python child, by PID from the process tree; the new copy keeps running. Grade straight after (`--pending --old-sha <1.0.5>`), then again after closing and reopening Nestsweep (`--no-pending --no-old`) |
| G2, G5, G6, G7, G10 | VM-M (x64dbg) | before | Breakpoint, then a scripted hard reset. G2 is a person following RECOVERY.md from the broken shortcut |
| G8 | VM-M | before | E1 build + killed watcher + RECOVERY.md row 2 |
| H1–H8 | VM-M + VM-S | before | `New-LeftoverFixture.ps1` gives a dummy program with leftovers; damage and handle steps scripted; ACL compared by `state.py same` |
| I1–I9 | VM-M | before (pre-key exe from CI) | The earlier VM-TESTING sections, mostly UI |
| J1–J3 | You | **after** | Tag, sign with the production key, check assets |
| K1–K3 | You + VM | after publishing | Real v1.0.4 and v1.0.3 on fresh VMs |

### What can be finished before the production key

Everything except B1–B3, C1, J and K: A1, A2 (equivalent), A4, B4, C2–C4, D, E, F, G, H and I.

The release candidate will differ from the accepted code only by the `PUBLIC_KEYS` line and the
README fingerprint. The checklist's own rule is to redo only what the new commit touches. So:
- **D–I can carry over.** Their test builds replace `PUBLIC_KEYS` anyway, and H and I don't use
  updates.
- **Rerun on the RC:** A1 and A2 (automatic), B, C1, J and K.

**Confirm this interpretation with Codex before relying on it** (section 9, item 2).

## 3. Tools and dependencies

Exact links and steps are in [LAB-SETUP.md](LAB-SETUP.md).

**On your PC (host)**. It runs no test builds and no destructive steps.
- **VirtualBox 7.2** (with the Visual C++ runtime, if it asks).
- **The Windows 11 ISO**, and later the Windows 10 ISO, from Microsoft.
- **Git, the GitHub CLI and Python 3.11.9** (with `cryptography` and `pefile`), for grading and
  for the test feed.
- About 120 GB free per VM.

**Inside each VM** everything is installed automatically by `New-NsLabVM.ps1` and
`Install-GuestTools.ps1`, directly from the publishers:
- Python 3.11.9, Process Monitor, Process Explorer and x64dbg;
- the candidate and the tooling, each as a commit-pinned zip;
- the pinned packages.

Two VM-only accounts are created: `Administrator` for scripted elevated steps, and the standard
user `tester` for using Nestsweep.

## 4. Keeping your PC safe

- **Nothing under test runs on the host.**
  - Test builds, uninstall leftovers, quarantine and hard resets all happen inside VMs.
  - The host module refuses any VM that isn't named `NsLab-*` and stored under a folder named
    `NestsweepLab`.
  - It never runs Nestsweep or touches host files.
- **Hard reset = VirtualBox power-off** (`VBoxManage controlvm poweroff`), never your real power
  button. Only the VM's virtual disk sees the cut.
- **Snapshot before every destructive row** (`Save-NsLabSnapshot`), and revert after it, so every
  row starts clean.
- **VM isolation settings** (set by the script):
  - no shared folders;
  - drag-and-drop off;
  - clipboard from your PC into the VM only;
  - network NAT (the feed needs GitHub);
  - no personal accounts or sign-ins inside the VMs.
- **Keys:**
  - The test key lives in its own folder (for example `D:\NestsweepLab\testkey`). It signs only
    test-feed releases.
  - `sign_test_release.py` refuses the production key folder and the production repository.
  - `make_test_build.py` refuses to point a build at production.
  - The production key never enters a VM, and isn't created until section 2's post-key rows.
- **Test feed:** the separate **public** repository `afkbirdgames/nestsweep-update-test`, created
  by `Initialize-TestFeed.ps1`. GitHub doesn't allow forking into the same organization, so the
  script pushes a copy of the history.
  - **It's labelled as a testing artifact wherever someone could land:**
    - the repository description ("TEST FEED ONLY … Do not download or use");
    - a README caution banner and a TESTING-ONLY.md (documentation only, nothing in the exe);
    - the topics `testing` and `not-for-production`;
    - its homepage points at the real repository.
  - **Every release is labelled too:** titled "TEST ONLY vX (variant): not for use", with the same
    warning in the release notes and in the signed manifest notes, so the test VM's update prompt
    says it too.
  - Immutability stays off there, so broken builds can be withdrawn. Test builds can never point
    at `afkbirdgames/nestsweep`.

## 5. Lab setup, once

Follow [LAB-SETUP.md](LAB-SETUP.md): install VirtualBox, download the ISO, add the host tools, then
one command (`New-NsLabVM.ps1`) builds and prepares the Windows 11 VM and saves snapshot `base`.
After that:
- `Invoke-NsLabA1` runs A1 inside the VM and grades it;
- `Initialize-TestFeed.ps1` creates the labelled feed;
- the test key is generated into `D:\NestsweepLab\testkey`.

## 6. Test builds (sections B4, C, D, E, F, G)

Each build is one command: `Publish-TestRelease.ps1 -Version 1.0.6 -Variant E2 ...` (see
LAB-SETUP.md step 6). Under the hood it:

- applies `make_test_build.py` and saves the exact diff as evidence;
- tags and pushes, so the feed's own `build.yml` builds, attests and drafts the release;
- signs it with the test key (`sign_test_release.py`);
- publishes it with the TEST ONLY title and notes.

`-Withdraw v1.0.6` removes a release so the next broken 1.0.6 can be served.

For C2's client, push the `v1.0.4` source with only `REPO` changed
(`make_test_build.py --legacy-104`) under a `legacy-v1.0.4` branch and tag. The feed's build makes
its exe. Keep that draft **unpublished**, labelled, and use its exe as the installed client.

Builds needed:
- `1.0.5` good: the installed client.
- `1.0.6` good, E1, E2, E3a and E3b.
- `1.0.7` good.
- A rebuilt v1.0.4 (`--legacy-104`, from the `v1.0.4` tag) for C2.

## 7. Running the rows

Rows marked VM-S, and the grading of the VM-M rows, follow one pattern:

```
Restore-NsLabSnapshot base-with-1.0.5       # every row starts from the same state
# ... the row's action: a click in Nestsweep, or Invoke-NsLabPowerShell / Invoke-NsLabHardReset ...
Get-NsLabState -Folder "C:\Users\tester\Apps" -OutFile evidence\win11\D3.json
python acceptance\state.py check evidence\win11\D3.json --exe-sha <1.0.6 sha> --no-old --no-pending
```

The `state.py check` flags for each kind of row:
- **D3:** `--exe-sha <1.0.6> --no-old --no-pending`
- **D2:** `--pending --phase committed --old-sha <1.0.5>`
- **E1–E5 pass line:** `--exe-sha <1.0.5> --no-old --no-pending --update-failed`
- **F2 / F3 (after the block):** `--pending --exe-sha <E2 build> --old-sha <1.0.5>`
- **G rows (after recovery):** `--no-pending --no-old`, plus the expected exe
- **G6:** before RECOVERY, `--exe-missing --failed-provenance`; after it, `--exe-sha <1.0.5>`
- **H4 / H7:** `python acceptance\state.py same before.json after.json --part machine_acl` (and
  `--part quarantine_machine` where nothing may change)

**Timing resets without a debugger** (G1, G3, G4; G9 is a process kill, not a reset): run a small watcher in the guest
(`Invoke-NsLabPowerShell -NoWait`). It waits for the triggering file:
- `.nestsweep-update-*.exe` for G1;
- the new process, for G3;
- `update-health.json` for G4.

It then writes `C:\accept\out\trigger`. The host polls for that file
(`Copy-NsLabFromGuest` succeeding) and calls `Invoke-NsLabHardReset`.

**Rows with breakpoints** (G2, G5–G7, G10): attach x64dbg to Nestsweep's Python process (the child
of `Nestsweep.exe`) and break on `kernel32!MoveFileExW` at the stated hit. Then call
`Invoke-NsLabHardReset` from the host. G2 is then performed **by a person following RECOVERY.md
exactly as written**, ideally not you. Note any step they couldn't follow.

## 8. Order and rough effort

1. **Codex lightweight review** of `049d745` and the tooling (section 11), in parallel with step 2.
2. **Windows 11 lab** (LAB-SETUP.md steps 1–5): about 30 minutes of your time, plus 1–2 hours of
   installing, then A1 in the VM.
3. **H and I on Windows 11**, using the candidate exe from CI. About half a day, mostly UI.
4. **Feed and test key** (LAB-SETUP step 6), then B4, C2, C3, D, E and F. About a day.
5. **G** (resets, G9's watcher kill, and G2 with a person following RECOVERY.md). About half a day.
6. **Windows 10 lab** (`New-NsLabVM.ps1 -OS Win10`), then repeat 2–5 there.
7. **Evidence bundle to Codex.**
8. **Post-key, in this order:**
   - you generate the key (B1);
   - the key commit on top of `049d745` becomes the RC (B2);
   - A1 and A2 run on the RC automatically;
   - then B3, C1, J, publish, and K immediately afterwards.

## 9. Interpretations (all four approved 2026-12-03; item 2 also needs Codex's confirmation)

1. **The test fix** (section 0), or another resolution of the stale assertion.
2. **Carry-over** of D–I from the accepted code to the RC (section 2). Ask Codex to confirm.
3. **Test-build diffs.** The checklist says test builds are "the candidate commit with exactly two
   lines changed" (`REPO`, `PUBLIC_KEYS`). Builds at 1.0.6 and 1.0.7 also need the version lines,
   and E1–E3 need their declared failure. `make_test_build.py` makes exactly those changes, and
   each diff is attached as evidence.
4. **A1 in CI.** GitHub's Windows Server runners count as "a disposable Windows x64 VM" for A1, in
   addition to the client VMs. On the runners even run 1 has link privilege; the client VMs supply
   the genuine no-link-privilege run 1.

## 10. Evidence

Keep everything under `evidence\<os>\<row>` on the host:
- `state.py` JSON before and after each row;
- graded `check` output;
- ProcMon CSV extracts;
- screenshots for UI rows;
- test-build diffs;
- the A1 logs and graded summary;
- the CI run links.

Zip the folder for Codex's final review.

## 11. Codex: lightweight review prompt

```
Lightweight review only (not a new product audit). Please check two things in
afkbirdgames/nestsweep:

1. Commit 049d745a836683aa43a644962765544facabd9d1 against 10aa1227bed97e3b98e841cfb0270de9b1410b8e:
   confirm the only change is tests/test_scans.py (qu_list's result is {"items", "damaged"}) and
   that it doesn't weaken the smoke test.
2. The acceptance tooling on branch release-acceptance (acceptance/, .github/workflows/acceptance.yml,
   docs/ACCEPTANCE-PLAN.md, docs/LAB-SETUP.md). In particular:
   - a1_grade.py applies A1 exactly as RELEASE-CHECKLIST.md states (no loosened rule);
   - Invoke-A1.ps1 really runs both runs as a non-admin user, with Developer Mode only for run 2,
     and restores what it changes;
   - Hold-InstanceMutex.ps1 holds the lock in the sense Nestsweep checks (CI's f3-mutex-probe uses
     the candidate's own acquire_instance_lock);
   - Stop-Watcher.ps1 stops only the old copy;
   - state.py is read-only;
   - make_test_build.py / sign_test_release.py / Publish-TestRelease.ps1 can't touch the production
     repository or key, and label every test release;
   - the lab scripts can't act outside NsLab-* VMs.
3. Confirm whether results for D-I from 049d745 can carry forward to a release candidate that adds
   only the PUBLIC_KEYS line and the README fingerprint (ACCEPTANCE-PLAN section 2).
Report blockers only; style suggestions aren't needed.
```
