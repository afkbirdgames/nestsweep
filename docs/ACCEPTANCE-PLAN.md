# v1.0.5 acceptance execution plan

How to work through [RELEASE-CHECKLIST.md](RELEASE-CHECKLIST.md) for the audited candidate, with
as much automated as is reasonable and **no pass criterion loosened**.

- This file and all acceptance tooling live on the `release-acceptance` branch. The candidate
  branch `v1.0.5-safety` stays frozen at `10aa122`.
- The release candidate will be the frozen code plus your key commit only. It will never contain
  the tooling.
- Nothing here tags, merges, publishes or generates the production key.

## 0. Status and the one decision needed first

**A1 has run on GitHub Actions** (workflow `acceptance.yml`, Windows Server 2022 and 2025, complete
hash-pinned lockfile, `GITHUB_ACTIONS=1`, both runs as a temporary standard user):

| Commit | Result |
|---|---|
| `10aa122` (audited) | **FAIL**: 289 ok, 1 allowed skip, **1 failure**, identical on both images and in both runs: `ScanSmokeTest.test_read_only_endpoints` |
| `049d745` = `10aa122` + a one-line test fix | **PASS**: 290 ok, 1 allowed skip, on both images and in both runs |

**The failure is a stale test, not a product defect.**
- Since round 6, the `qu_list` endpoint returns `{"items", "damaged"}`, and the app's UI reads it
  that way. This smoke test still expects a plain list.
- It never ran in review: it only runs on a real Windows host (it's one of the 11 Linux-only
  failures), and Codex excluded it as a host-wide scan.
- The fix is a one-line change to `tests/test_scans.py`, on branch `v1.0.5-a1-testfix` (`049d745`).
  It changes no product code.

**Decision (yours):** adopt `049d745` as the new candidate, which is test-only (with Codex's quick
confirmation if you want it), or keep `10aa122`. A1 can't pass on `10aa122`, and loosening A1 to
accept a known failure would weaken the gate.

Also found: **A1 run 2 can't pass "elevated".**
- About 12 tests of features that correctly refuse administrators (in-app update, quarantine-area
  listing) assume a non-elevated user, so an elevated run fails them.
- A1 already permits "elevated **or Developer Mode**". The tooling uses Developer Mode with a
  standard user, so nothing is weakened.
- Suggested later wording fix for A1: "run 2: standard user with Developer Mode on".

## 1. Who does what

| Where | What | How much is automated |
|---|---|---|
| **GitHub Actions** (`release-acceptance` branch) | A1 on Windows Server 2022/2025; the candidate build (lint, licence notices, PyInstaller, release gate); the pre-key exe artifact for sections H and I | Fully. Push the branch to re-run |
| **Windows 10 VM + Windows 11 VM** on your PC (VMware) | A1 again on client Windows (run 1 genuinely without link privilege); everything in B–I that needs a real desktop, packaged exe, updates, resets and quarantine | Setup, A1, state snapshots, grading, hard resets and snapshots are scripted. Clicking in Nestsweep's UI and the x64dbg breakpoints are manual |
| **You** | Repo settings; the VMware and ISO downloads; creating the test-feed repo; clicking through the UI rows; following RECOVERY.md in G2; later the production key, signing and publishing | Checklists and helper scripts reduce it to clicks and copy-paste |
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
| C2, C3 | VM-M | before | Rebuilt v1.0.4 (PyInstaller 6.11.1 / Python 3.11.9, the versions in v1.0.4's own CI log) updating to a candidate test build |
| C4 | You | before (G2) / at publish (README link live) | |
| D1–D4 | VM-M (click) + VM-S (grade) | before | Test key, test feed, 1.0.6 |
| E1–E5 | VM-M + VM-S | before | Broken 1.0.6 builds from `make_test_build.py`; snapshot restored between rows; E4 evidence by ProcMon command line |
| F1–F4 | VM-S mostly | before | ProcMon log for F1; F2/F3 hold a handle or mutex from PowerShell; F4 needs 1.0.7 on the feed |
| G1, G3, G4, G9 | VM-S | before | Hard reset via `vmrun stop hard`, timed by a guest watcher |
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

**On your PC (host)**. It runs no test builds and no destructive steps.
- **VMware Workstation Pro** (free; download from the Broadcom support portal with a free account).
  Your PC runs Windows Home, which has no Hyper-V; VMware works on Home, and its `vmrun` command
  does snapshots, true power-off, running commands in the guest and file copies.
- **Windows 11 and Windows 10 ISOs** from Microsoft's software-download pages. Windows 10 is out
  of support but its ISO is still offered. If it stops being offered, ask before using any other
  source.
- **Git and the GitHub CLI** (`winget install Git.Git GitHub.cli`), for the test-feed repository.
- **Python 3.11.9**, plus `cryptography==51.0.0` and `pefile==2023.2.7`, for signing *test*
  releases with the *test* key.
- Disk: about 150 GB free for two VMs and their snapshots. RAM: 8 GB per VM fits your 32 GB, so
  one VM at a time is comfortable and two is possible.

**Inside each VM**, run `acceptance/guest/Install-GuestTools.ps1`. It installs:
- Python 3.11.9 for all users, Git and the GitHub CLI;
- Process Monitor and Process Explorer;
- x64dbg;
- the candidate checkout, with the lockfiles installed.

You install **VMware Tools** from the VMware menu (Install VMware Tools). Also enable the VM's
built-in Administrator account (a password used nowhere else) for scripted elevated steps, and
create a standard account, `tester`, for the UI rows.

## 4. Keeping your PC safe

- **Nothing under test runs on the host.**
  - Test builds, uninstall leftovers, quarantine and hard resets all happen inside VMs.
  - The host module refuses any VM not inside a folder named `NestsweepLab`.
  - It only calls `vmrun` on that VM; it never runs Nestsweep or touches host files.
- **Hard reset = VMware power-off** (`vmrun stop hard`), never your real power button. Only the
  VM's virtual disk sees the cut.
- **Snapshot before every destructive row** (`Save-NsLabSnapshot`), and revert after it, so every
  row starts clean.
- **VM isolation settings:**
  - no shared folders;
  - copy/paste and drag-and-drop off, except while installing;
  - network NAT (the feed needs GitHub);
  - no personal accounts or sign-ins inside the VMs.
- **Keys:**
  - The test key lives in its own folder (for example `D:\NestsweepLab\testkey`). It signs only
    test-feed releases.
  - `sign_test_release.py` refuses the production key folder and the production repository.
  - `make_test_build.py` refuses to point a build at production.
  - The production key never enters a VM, and isn't created until section 2's post-key rows.
- **Test feed:** a separate **public** repository (for example
  `afkbirdgames/nestsweep-update-test`). GitHub doesn't allow forking into the same organization,
  so push a copy of the history there.
  - Turn Actions on in it, and leave release immutability off.
  - Never let a test build point at `afkbirdgames/nestsweep`.

## 5. Lab setup, once

1. **You (on GitHub):** apply A4's repository settings. Create the public test-feed repository and
   push the candidate history to it (`git push <feed> 049d745:refs/heads/main`, or `10aa122`,
   whichever you adopt).
2. **You (on the host):** install VMware Workstation Pro and download both ISOs. Create
   `D:\NestsweepLab\Win11` and `D:\NestsweepLab\Win10` (any drive with space) and install Windows
   into each (8 GB RAM, 2–4 vCPUs, 80 GB disk, NAT). Then install VMware Tools, enable the built-in
   Administrator, and create the standard user `tester`.
3. **In each VM (elevated):** run `Install-GuestTools.ps1`. Then take snapshot `base`.
4. **On the host:** `Import-Module .\acceptance\host\NestsweepLab.psm1`; run `Set-NsLab` for that
   VM; then `Invoke-NsLabA1 -HostOutDir .\evidence\win11\A1` and grade with `a1_grade.py`.
5. **Test key (host):**
   `python tools\release_sign.py keygen --dir D:\NestsweepLab\testkey` (a test passphrase). Save
   the printed line to `D:\NestsweepLab\testkey\public-keys.txt`.

## 6. Test builds (sections B4, C, D, E, F, G)

For each build, in a clean checkout of the feed repository:

```
python acceptance\feed\make_test_build.py --checkout C:\feed --feed afkbirdgames/nestsweep-update-test `
    --test-keys-file D:\NestsweepLab\testkey\public-keys.txt --version 1.0.6 --variant E2 --diff-out evidence\E2.diff
git -C C:\feed commit -am "test build 1.0.6 E2"; git -C C:\feed tag v1.0.6; git -C C:\feed push origin HEAD v1.0.6
```

- The feed's own `build.yml` builds, attests and drafts the release.
- Download the exe from the draft. Then sign:
  `python acceptance\feed\sign_test_release.py --checkout C:\feed --feed afkbirdgames/nestsweep-update-test --key D:\NestsweepLab\testkey\nestsweep-release.key.pem -- --exe Nestsweep.exe --version 1.0.6 --notes-file notes.txt --expect-sha256 <run summary> --commit <tag commit>`.
- Upload `Nestsweep.release.json` and publish the release in the feed.
- **To serve the next broken 1.0.6,** delete that release and its tag in the feed, then repeat.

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

**Timing resets without a debugger** (G1, G3, G4, G9): run a small watcher in the guest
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

1. **Decide the test fix (section 0) and apply A4.** 15 min.
2. **Lab setup** (section 5) for one VM, then the second. About half a day, mostly installs.
3. **A1 in both VMs.** 30 min, unattended.
4. **H and I on the pre-key exe** from the CI artifact. About half a day per OS, mostly UI.
5. **Test key, feed and test builds**, then B4, C2, C3, D, E and F. About a day.
6. **G** (resets and recovery, including G2 with another person). About half a day.
7. **Evidence bundle to Codex.**
8. **Post-key, in this order:**
   - you generate the key (B1);
   - the key commit becomes the RC (B2);
   - A1 and A2 run on the RC automatically;
   - then B3, C1, J, publish, and K immediately afterwards.

## 9. Interpretations that need your OK (none weakens a criterion)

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
