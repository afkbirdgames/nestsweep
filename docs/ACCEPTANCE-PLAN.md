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
| A1, both runs (strict grader: full 291-test inventory, exit 0, one candidate SHA) | PASS. Run 1 is a real no-link run (Developer Mode off): 284 ok, 6 link tests skipped for WinError 1314 (the run's own probe agrees), 1 by-design skip. Run 2: every link test passes | PASS, same |
| Candidate build (lint, notices, PyInstaller, release gate; **no test step**, see the open decision below) | PASS (only the production key is reported missing, as expected) | (windows-latest) |
| F3 probe: the helper holds the lock, checked by the candidate's own `acquire_instance_lock()` | PASS | |
| Test-feed fixtures good, E1, E2, E3a, E3b, built by the feed's transformed `build.yml` (all steps except "Run tests", see the open decision) | PASS: each packaged exe holds exactly its fixture, the feed REPO and the test key | |
| Tooling checks: guards refuse a non-lab machine, `state.py` refuses missing evidence, G9 refuses without an active update, regression tests | PASS | |

**OPEN DECISION: `build.yml` runs the test suite elevated (blocks A2, the v1.0.5 tag build and every
test-feed build).** GitHub's Windows runners give job steps an administrator token. Since the
remediation rounds, the candidate correctly refuses to update itself as administrator, and two
quarantine/update tests assume a standard user. So `python -m unittest` in `build.yml`'s "Run
tests" step fails 11 tests (9 × "updates itself only when it isn't running as administrator",
`test_unreadable_other_area_is_skipped_not_damaged`,
`test_failed_swap_and_failed_undo_keep_the_record`). `build.yml` last ran green for v1.0.4, before
that refusal existed. The earlier "A2-equivalent" acceptance job skipped the test step, which is
why this surfaced only now, through the fixture demonstration. The suite passes as a standard user
(A1). Fixing it changes the candidate, so it needs your decision and a Codex check:
- **(a) recommended:** `build.yml` runs the unchanged suite as a temporary standard user (as A1
  does); no test or product change;
- **(b)** test-only changes that pin those 11 tests to a non-elevated `is_admin()`. Weaker: they
  then wouldn't show what happens on a real elevated runner.
Until then, the CI fixture demo skips only that step, visibly; every other `build.yml` step runs.

**Approved interpretations** (section 9): all four. Codex has confirmed the carry-forward, row by
row (section 2): valid D–H evidence and the key-independent I rows carry forward; I7 needs a
client that trusts a signed test feed; I9 stays tied to the exact keyed candidate.

**Codex lightweight review (2026-12-03):** `049d745` is clean (the one assertion change doesn't
weaken the smoke test; the F3 probe checks the right thing). It found six blockers in the
acceptance *tooling*, all fixed on `release-acceptance` without touching application code:

| # | Blocker | Fix |
|---|---|---|
| 1 | A1 grader passed incomplete logs and skips for unrelated reasons; the build job's release gate ended in `exit 0` | The grader needs the candidate's full test inventory (from each run), one result per test, matching "Ran N", exit code 0 and one candidate SHA everywhere. A link/junction skip in run 1 needs that test's exact skip text, WinError 1314/5 if quoted, *and* the run's own probe failing the same way. The gate step fails unless the non-tag gate passes and the tag gate reports only the missing key |
| 2 | `Invoke-A1.ps1` left changes behind; guest scripts ran anywhere; host acted by VM name | Guest scripts run only on a verified lab VM (VirtualBox, marker UUID = SMBIOS UUID) or a GitHub-hosted runner. Developer Mode is forced off for run 1 and restored afterwards; ACL grants, batch-logon right, user, profile and task are removed and verified, or the script fails. The host binds to the VM's UUID (re-checked on every call) and to the pinned tooling commit |
| 3 | G9 guessed the old copy from process names | `Stop-Watcher.ps1` reads Nestsweep's own update record: phase `launched`, watcher PID **and** creation time. It verifies parent and new copy, kills through held handles, and fails if the new copy doesn't survive |
| 4 | `state.py` created SQLite sidecars, mis-parsed `#` paths, passed on unreadable evidence, and the host wrote a BOM | It reads a temporary copy of `state.db` (+ WAL) by plain path and verifies the originals unchanged. Missing or unreadable evidence fails every expectation, `same` needs readable evidence on both sides, and the snapshot is written by `state.py` itself (UTF-8, no BOM) |
| 5 | Feed tooling relied on a name check and a reused checkout | The feed is a constant. A repository-scoped token, proven by dry-run pushes (refused by production, accepted by the feed); a fresh clone every time; the test key pinned in the tooling; every upload and publish checked and read back |
| 6 | Broken fixtures broke the feed's own tests | The feed's `build.yml` gets one step **after** the normal tests and **before** PyInstaller, so the product is tested unbroken and the attestation covers the broken exe. CI builds all five fixtures this way and proves each is in the packaged exe |

Regression tests for every false pass: `acceptance/test_a1_grade.py` and `acceptance/test_state.py`
(run in CI on Windows).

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
| A1 | CI + VM-S | before; re-run on the RC | CI on every tooling push. VMs: `Invoke-NsLabA1`; graded by `a1_grade.py --dir` (fails on any missing, unreadable, incomplete or inconsistent evidence) |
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
| F1–F4 | VM-S mostly | before | ProcMon log for F1. F2 holds the exe open without delete sharing. **F3 uses `Hold-InstanceMutex.ps1`**, which opens *and owns* `Local\Nestsweep.SingleInstance` and writes evidence (`HANDLE_OPEN=1 OWNED=1`). It must run in the tester's own session. CI proves that, while it holds the mutex, the candidate's real `acquire_instance_lock()` is refused (Codex confirmed). F4 needs 1.0.7 on the feed |
| G1, G3, G4 | VM-S | before | Hard reset (`VBoxManage controlvm poweroff`), timed by a guest watcher |
| G9 | VM-S | before | **Not a reset.** Start `Stop-Watcher.ps1 -InstallFolder <folder> -EvidenceFile ...` as the tester *before* clicking Install update. It waits for Nestsweep's own update record to reach `launched`, takes the watcher's identity (PID + creation time) from it, verifies the old bootloader and the new copy, and stops only the old copy. It writes `G9-STOP: FAIL` (exit 1) if the new copy doesn't survive. Then grade (`--pending --old-sha <1.0.5>`), and again after closing and reopening Nestsweep (`--no-pending --no-old`) |
| G2, G5, G6, G7, G10 | VM-M (x64dbg) | before | Breakpoint, then a scripted hard reset. G2 is a person following RECOVERY.md from the broken shortcut |
| G8 | VM-M | before | E1 build + killed watcher + RECOVERY.md row 2 |
| H1–H8 | VM-M + VM-S | before | `New-LeftoverFixture.ps1` gives a dummy program with leftovers; damage and handle steps scripted; ACL compared by `state.py same` |
| I1–I6, I8 | VM-M | before (pre-key exe from CI) | The earlier VM-TESTING sections, mostly UI |
| I7 | VM-M | before, with the **test-feed** 1.0.5 client | Needs a signed test feed with a required update (see the carry-forward table) |
| I9 | CI + You | **on the RC** | Its tag build, draft, attestation, licences and stale-exe check |
| J1–J3 | You | **after** | Tag, sign with the production key, check assets |
| K1–K3 | You + VM | after publishing | Real v1.0.4 and v1.0.3 on fresh VMs |

### Before and after the production key: row by row

The release candidate (RC) will be `049d745` plus the production `PUBLIC_KEYS` line and the README
fingerprint. **First verify that diff** (`git diff 049d745 <RC> --stat` shows only
`nestsweep/updater.py` and `README.md`, and the hunks are only those two lines). Then each row
below carries forward **only if it passed with valid evidence**. Nothing is marked passed as a
block.

| Row | Decision | Why |
|---|---|---|
| A1, A2 | **Re-run on the RC** (automatic) | They test the exact commit |
| A3 | **RC diff to Codex** | Review of the key commit |
| A4 | Before; confirm still set at J | Repository settings, not code |
| B1–B3, C1 | **After the key** | They are the key step and its checks |
| B4, C2, C3 | Carry forward | Like D–G, they run on test builds with the test trust store, which the RC's key line doesn't change |
| C4 | Before (G2) / at publish (README link live) | |
| D1–D4, E1–E5, F1–F4, G1–G10 | Carry forward | Test builds with the test trust store |
| H1–H8 | Carry forward | Quarantine; no update or key involved |
| I1–I6, I8 | Carry forward | Key-independent; run with the pre-key CI exe |
| **I7** | Carry forward **only with test-feed evidence** | It needs a client that trusts a signed feed. The pre-key CI exe can't show "reconnect and install a required update". Run I7 with the 1.0.5 *test-feed* client and a test release marked required (signed `--min-safe`) |
| **I9** | **On the RC** | The release pipeline checks belong to the exact keyed candidate (its tag build, draft and attestation) |
| J1–J3, K1–K3 | **After the key** / after publishing | |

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
  - The host module is bound to one VM by UUID, recorded at creation in `lab-vm.json`. It
    re-checks UUID, name and config file (under a `NestsweepLab` folder) on every call, and
    addresses the VM only by UUID.
  - It never runs Nestsweep or touches host files.
- **Guest scripts refuse to run anywhere else.** Every guest script that changes the machine first
  requires a verified lab VM or a GitHub-hosted runner (`NsLabGuard.ps1`). A lab VM means:
  VirtualBox hardware, plus the marker `C:\ProgramData\NsLab\lab-vm.txt` whose UUID equals the
  machine's own SMBIOS UUID. Started on your PC by mistake, they stop before changing anything.
- **Pinned tooling.** The VM is built with one tooling commit (`-ToolingSha`), and the host module
  refuses to work if your tooling checkout or the guest's copy is at any other commit.
- **Temporary security changes are put back and verified.** Developer Mode, the A1 users and
  their profiles, scheduled tasks, the batch-logon right and ACL grants are restored. If
  restoring them can't be confirmed, the run fails.
- **Hard reset = VirtualBox power-off** (`VBoxManage controlvm poweroff`), never your real power
  button. Only the VM's virtual disk sees the cut.
- **Snapshot before every destructive row** (`Save-NsLabSnapshot`), and revert after it, so every
  row starts clean.
- **VM isolation, enforced:**
  - clipboard sharing off, drag-and-drop off and no shared folders. The host module refuses every
    operation (start, snapshot, restore, reset, guest commands) while any of them is on, so
    destructive rows always run isolated;
  - network NAT (the feed needs GitHub);
  - no personal accounts or sign-ins inside the VMs.
- **Keys:**
  - The test key lives in its own folder (`D:\NestsweepLab\testkey`). Its public line is
    **pinned in the tooling** (`acceptance/feed/test-key.txt`), committed before any production
    key exists.
  - Test builds trust only that key. `release_sign.py` signs only with a key the build trusts, so
    `sign_test_release.py` (which also checks the trust list and refuses the production key folder)
    can only ever sign with the pinned test key.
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
  - Immutability stays off there, so broken builds can be withdrawn.
  - **Isolation from production:** the feed name is a constant in every script (no option to name
    another). Publishing uses only a fine-grained token limited to the feed. Before changing
    anything, the script proves the token is refused by `afkbirdgames/nestsweep` and accepted by
    the feed (two `git push --dry-run` probes). It works in a fresh clone every time, never
    resetting or cleaning an existing folder.

## 5. Lab setup, once

Follow [LAB-SETUP.md](LAB-SETUP.md): install VirtualBox, download the ISO, add the host tools, then
one command (`New-NsLabVM.ps1`) builds and prepares the Windows 11 VM and saves snapshot `base`.
After that:
- `Invoke-NsLabA1` runs A1 inside the VM and grades it;
- `Initialize-TestFeed.ps1` creates the labelled feed;
- the test key is generated into `D:\NestsweepLab\testkey`.

## 6. Test builds (sections B4, C, D, E, F, G, I7)

Each build is one command: `Publish-TestRelease.ps1 -Version 1.0.6 -Variant E2 ...` (see
LAB-SETUP.md step 6). It:
1. clones the feed fresh, checks its main is the candidate plus the labelling commit, and proves the
   token's scope;
2. runs `make_test_build.py prepare` (feed REPO, pinned test key, version, the fixture step) and
   saves the exact diff as evidence;
3. tags and pushes. The feed's own `build.yml` runs lint and **the normal tests on the unbroken
   product**, then the deliberate fixture, then PyInstaller, the tag release gate, the
   build-provenance attestation (of the broken exe it actually packaged) and a draft titled
   TEST ONLY;
4. checks the draft and its assets, signs with the test key, uploads, publishes with the TEST ONLY
   title and notes, and reads the release back (not a draft, labelled, exactly three assets, the
   same bytes).

`-Withdraw v1.0.6` removes a release so the next broken 1.0.6 can be served.

**Proof the fixtures can be produced:** CI job `fixtures` takes the candidate, applies
`make_test_build.py prepare` exactly as the publisher does (with a throwaway key generated in the
job, which can never be signed for the feed), and runs the transformed `build.yml`'s build job
step by step as on tag `v1.0.6`. It then reads each packaged exe (`verify_fixture.py`) to show it
holds exactly its fixture: E1's raise, E2's sleep, E3a's missing `rules.ini`, E3b's empty one, and
for every build the feed REPO and the test key.

For C2's client: `Publish-TestRelease.ps1 -Legacy104`. It takes the `v1.0.4` tag from production,
checks it is commit `05ce9de`, changes only `REPO`, and lets the feed build it. The draft is
checked, relabelled TEST ONLY, **never published**, and its exe saved as the installed client.

Builds needed:
- `1.0.5` good: the installed client. Its draft is published like the others, so the client can
  be downloaded with its manifest.
- `1.0.6` good, E1, E2, E3a and E3b.
- `1.0.7` good, and a required one (signed with `--min-safe`) for I7.
- The legacy v1.0.4 client for C2.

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

**Timing resets without a debugger** (G1, G3, G4; G9 is a process kill, not a reset): a manual VM
procedure, on purpose. A dedicated trigger subsystem would be more machinery to verify than the
rows it serves. In the tester's PowerShell, run a one-line wait for the triggering file:
- `.nestsweep-update-*.exe` for G1;
- the new process, for G3;
- `update-health.json` for G4.

For example, for G1:
`while (-not (Test-Path C:\Users\tester\Apps\.nestsweep-update-*.exe)) { Start-Sleep -Milliseconds 100 }; [console]::beep()`.
At the beep, run `Invoke-NsLabHardReset` on the host. Record in the evidence what was on screen
when the power went. If a row misses its moment, restore the snapshot and repeat.

**Rows with breakpoints** (G2, G5–G7, G10): attach x64dbg to Nestsweep's Python process (the child
of `Nestsweep.exe`) and break on `kernel32!MoveFileExW` at the stated hit. Then call
`Invoke-NsLabHardReset` from the host. G2 is then performed **by a person following RECOVERY.md
exactly as written**, ideally not you. Note any step they couldn't follow.

## 8. Order and rough effort

1. **Codex verification of the tooling fixes** (section 11); `049d745` itself is already reviewed.
2. **Windows 11 lab** (LAB-SETUP.md steps 1–5): about 30 minutes of your time, plus 1–2 hours of
   installing, then A1 in the VM.
3. **H and I on Windows 11**, using the candidate exe from CI. About half a day, mostly UI.
4. **Feed, token and test key** (LAB-SETUP steps 3 and 6), then B4, C2, C3, D, E, F and I7. About a day.
5. **G** (resets, G9's watcher kill, and G2 with a person following RECOVERY.md). About half a day.
6. **Windows 10 lab** (`New-NsLabVM.ps1 -OS Win10`), then repeat 2–5 there.
7. **Evidence bundle to Codex.**
8. **Post-key, in this order:**
   - you generate the key (B1);
   - the key commit on top of `049d745` becomes the RC (B2);
   - A1 and A2 run on the RC automatically;
   - then B3, C1, I9, J, publish, and K immediately afterwards.

## 9. Interpretations (all four approved 2026-12-03; Codex confirmed item 2 row by row, see section 2)

1. **The test fix** (section 0), or another resolution of the stale assertion.
2. **Carry-over** from the accepted code to the RC: per row, only with valid passing evidence,
   after checking the RC diff (section 2's table; I7 and I9 are the exceptions Codex named).
3. **Test-build diffs.** The checklist says test builds are "the candidate commit with exactly two
   lines changed" (`REPO`, `PUBLIC_KEYS`). Builds at 1.0.6 and 1.0.7 also need the version lines,
   and E1–E3 need their declared failure. `make_test_build.py` makes exactly those changes, plus
   one added workflow step that applies the declared failure after the normal tests and before
   packaging, and a TEST ONLY draft title. Each diff is attached as evidence.
4. **A1 in CI.** GitHub's Windows Server runners count as "a disposable Windows x64 VM" for A1, in
   addition to the client VMs. With Developer Mode explicitly off, run 1 on the runners is a real
   no-link-privilege run (WinError 1314). The client VMs add the default-install Windows 10/11
   view.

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

## 11. Codex: narrow verification of the tooling fixes

The prompt (with the exact tooling commit) is in the maintainer's hand-off message. Scope: only the
six blockers from the 2026-12-03 review, the new regression tests and the fixture demonstration.
Not a product audit; `049d745` is unchanged.
