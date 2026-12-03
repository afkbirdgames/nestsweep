# v1.0.5 release acceptance checklist

This is the complete list. v1.0.5 is published when every line in sections A–J is marked **Pass**
for one exact candidate commit, and not before. Section K is carried out right after publishing.
If a test turns up a problem, the fix becomes a new candidate. The checklist then restarts from
section A for everything that commit touches.

Record each result as `Pass` or `Fail`, with the date, the Windows build and a note.

- Run sections C–J on **one Windows 10 VM and one Windows 11 VM**. Each VM needs a standard
  (non-admin) account and an admin account.
- Take a VM snapshot before every update test, and restore it between rows. Each row then starts
  from the same state, with no "highest version seen" carried over.

Candidate commit: `________________` (it must already contain the production `PUBLIC_KEYS`, B2).

**What these tests can and can't show.** The unit tests (`tests/test_interruption.py`) stop the
process at chosen steps. They prove what the recovery code does with the files those steps leave
behind. They don't prove what Windows, NTFS or SQLite keep after a power loss. Only the hard-reset
rows in G show that, and only for the Windows builds and virtual disks they were run on.

## Keys, versions and the test feed (read first)

- **Production key:** used for exactly one signature, the attested production draft of the
  candidate (J2). Never for a test release.
- **Test key:** a separate key generated just for testing (`release_sign.py keygen` with a
  different key file). Every test release, including each deliberately broken one, is signed with
  it.
- **Test builds:** the candidate commit with exactly two lines changed. `REPO` points at the test
  feed, and `PUBLIC_KEYS` holds only the test key. Attach the diff to the results.
- **Test feed:** a **public fork** of the repository made for this (for example
  `afkbirdgames/nestsweep-update-test`), with GitHub Actions enabled.
  - The updater fetches anonymously, so a private repository can't be read.
  - Test builds are produced by the fork's own `build.yml`, so each one carries a real build
    attestation for the fork.
  - Releases published there carry the same assets as production: `Nestsweep.exe`,
    `Nestsweep.exe.sha256`, `Nestsweep.release.json`.
  - **Release immutability stays off in the fork.** Each broken `1.0.6` can then be served in turn:
    delete the previous `v1.0.6` release and its tag, push the next broken build's commit as
    `v1.0.6`, and sign and publish it. Restoring the VM snapshot resets only the client; the feed is
    reset by this delete-and-republish step.
- **Signing test releases:** use a separate copy of `tools/release_sign.py` (outside the repo) with
  `REPO` set to the fork, so its attestation check (`--repo` and `--cert-identity`) names the fork's
  workflow. Sign with the test key file. Never point the real tool or the production key at the
  fork.
- **Versions:** three-part only (the updater and signer reject `1.0.5.1`). Installed test client:
  `1.0.5`. Good update: `1.0.6`. Broken updates: `1.0.6`, each from a restored snapshot. Second good
  update after a failure: `1.0.7`.

## A. Gate before any VM work

| # | Check | Pass when |
|---|---|---|
| A1 | Full Windows test suite, two runs | Use a disposable Windows x64 VM with the **complete** `requirements-build.lock` installed and `GITHUB_ACTIONS=1` set (so the Task Scheduler test runs). Run `python -m unittest discover -s tests -v`, unmodified, twice. Both runs need 0 failures and 0 errors, with every skip listed with its reason. **Run 1, standard user:** only tests that need to create a link or junction may skip, and only for that reason (WinError 1314 or 5): the `AreaTrustTest` link cases, `QuarantineRound3Test.test_destination_through_a_link_is_refused`, `QuarantineTrustTest.test_restore_refuses_a_linked_folder_on_the_way`, `SafetyTest.test_cleanup_never_follows_junctions`, the `DeleteInsideWindowsTest` junction cases, `QuarantineRound7Test.test_original_reached_through_a_link_is_refused_before_the_move` and `QuarantineRound8Test.test_show_refuses_a_link_above_the_quarantine_root`. **Run 2, elevated or with Developer Mode on:** every one of those runs and passes; no test skips for link privileges. **Never skipped in either run:** `TaskBackupTest`, `QuarantineShortcutTest`, `QuarantineInterruptionTest`, the other `QuarantineRound7Test` and `QuarantineRound8Test` cases (including `test_real_system_volume_is_ntfs` and `test_real_explorer_path`), `PositiveProofTest`, `Round8OldVerificationTest`, `Round9RecheckTest`, `QuarantineRound9Test` (except `test_items_with_ambiguous_names_are_never_quarantined`, which skips on Windows by design: Windows won't create those names), `ProcessStateTest.test_real_processes`. Attach both `test.log` files. |
| A2 | CI on the candidate | The `build.yml` run for the candidate commit is green (lint, tests, notices, build, `check_release`). |
| A3 | Independent review | Codex has verified the candidate commit, and nothing it raises is a release blocker in docs/REMEDIATION.md. |
| A4 | Repository settings | Release immutability is on, a `v*` tag ruleset is limited to the maintainer, and the maintainer has 2FA on. |

## B. Production key

| # | Check | Pass when |
|---|---|---|
| B1 | Key generated offline | `release_sign.py keygen` has run on the maintainer's PC. The key file and its passphrase are backed up offline. No private key is in the repo or in CI. |
| B2 | Public key in the candidate | `PUBLIC_KEYS` holds exactly the production key, the README shows its fingerprint, and `tools/check_release.py` passes on the tag build. |
| B3 | Test key refused by production | The production candidate, pointed at the test feed (`REPO` changed only), ignores a test-key-signed 1.0.6, and offers no update. |
| B4 | Tampering refused | (a) Manifest changed by one byte, or signed with a third key: the test build offers no update. (b) Manifest valid but the exe changed by one byte: the update is offered, and **Update now** refuses at install ("doesn't match the signed release"). Nothing next to Nestsweep changes. |

## C. First hop from v1.0.4 (before publishing)

v1.0.4's updater never reads the signed manifest. It trusts GitHub HTTPS and the
`Nestsweep.exe.sha256` published next to the exe. The 1.0.4 → 1.0.5 hop therefore relies on the
production publishing channel. The Ed25519 signature protects every update after that.

| # | Check | Pass when |
|---|---|---|
| C1 | The draft is exactly the candidate | The `v1.0.5` tag is the candidate commit. `gh attestation verify` passes for the draft's exe. The draft exe's embedded `PUBLIC_KEYS` matches B2. The exe's SHA-256 equals the value in `Nestsweep.exe.sha256` and the hash in `Nestsweep.release.json`. |
| C2 | PyInstaller handoff, isolated | Rebuild v1.0.4 from its tag with only `REPO` pointed at the test feed, using the PyInstaller version of the original v1.0.4 build. It updates in-app to a candidate test build published there, with a `Nestsweep.exe.sha256` written the way `build.yml` writes it. Process Explorer shows the new process restarting once and running from its own `_MEI…` folder. It shows the new UI, with no "couldn't start cleanly". |
| C3 | Rebuilt `.old` kept | After C2, the rebuilt v1.0.4 `Nestsweep.exe.old` is **kept**: its hash isn't one of the published ones. Publish a verified 1.0.6 on the feed so an update is offered. **Update now** names `Nestsweep.exe.old` and the folder, and says to move it to another folder. Move it away, and **Update now** proceeds. |
| C4 | Recovery guidance ready | docs/RECOVERY.md is published (the README links it) and G2 has passed with it. |

## D. Successful update (test key, test feed)

| # | Check | Pass when |
|---|---|---|
| D1 | Update | A 1.0.5 test build installs 1.0.6. The new window opens, and the old process exits within 3 minutes. |
| D2 | Commit | Once the old process has exited, `update_pending` in `state.db` has `"phase": "committed"` and `Nestsweep.exe.old` is still there. |
| D3 | Finish | Close and reopen Nestsweep. `Nestsweep.exe.old` is gone, `update_pending` is empty, and About shows 1.0.6. |
| D4 | Not elevated | From an elevated window, **Update now** is refused with "open Nestsweep normally". |

## E. Intentionally failed updates (each is a 1.0.6 test build, from a restored snapshot)

Pass for every row:
- within 3 minutes, 1.0.5 is running from `Nestsweep.exe` and says the update didn't start;
- `Nestsweep.exe.old` and `update_pending` are gone;
- with the snapshot restored, 1.0.6 good is offered again.

| # | Failure | How |
|---|---|---|
| E1 | Crashes at start | `nestsweep/__main__.py` raises before the window opens. |
| E2 | Hangs before ready | `Api.app_ready` sleeps forever. |
| E3 | Fails its self-check | `rules.ini` is removed from the bundle (also try an empty rules file). |
| E4 | Can't acknowledge | Before updating, create a **folder** named `%LOCALAPPDATA%\Nestsweep\update-health.tmp`. Process Monitor must show the write of `update-health.tmp` failing, and no `update-health.json` created. |
| E5 | Can't be started | Rename the new `Nestsweep.exe` away right after the swap: 1.0.5 is restored at once and an error is shown. |

## F. Rollback

| # | Check | Pass when |
|---|---|---|
| F1 | Atomic rollback | In E1 and E2, Process Monitor shows the previous exe put back with a single rename of `Nestsweep.exe.old` over `Nestsweep.exe`. |
| F2 | Rollback blocked by another program | During E2, hold the new exe open without delete sharing (PowerShell: `$h = [IO.File]::Open("<folder>\Nestsweep.exe", 'Open', 'Read', 'Read')`). The rollback can't move it, so the old process exits leaving `Nestsweep.exe.old` and `update_pending`; nothing is lost. Close the handle (`$h.Close()`), then start Nestsweep (the E2 build). Within 150 s it puts 1.0.5 back by itself. |
| F3 | Rollback waits for the lock | During E2, before the 3 minutes are up, hold Nestsweep's instance mutex from PowerShell: `$m = New-Object System.Threading.Mutex($false, 'Local\Nestsweep.SingleInstance')`. When the watcher stops the new copy it can't get the lock: Process Monitor shows no rename, and `update_pending` and `Nestsweep.exe.old` stay. Run `$m.Dispose()`, then start Nestsweep (the E2 build): within 150 s it puts 1.0.5 back. |
| F4 | Next good update | After any E row, without restoring the snapshot, 1.0.7 installs as in D. |

## G. Interrupted recovery: real hard resets

Hard-reset the VM at each point (Hyper-V "Turn Off" / VMware "Power Off", not a shutdown).

Pass for every row:
- after boot, Nestsweep can be started, either directly or by following docs/RECOVERY.md
  **exactly as written**, starting from the broken shortcut where there is one;
- after at most one more start, `update_pending` is empty and no `Nestsweep.exe.old` is left;
- **Update now** works.

| # | Interruption point | Expected after boot |
|---|---|---|
| G1 | During the download or check | 1.0.5 starts. A leftover `.nestsweep-update-*.exe` is removed at the next install attempt. |
| G2 | Between the two renames (x64dbg breakpoint on the 2nd `MoveFileExW`, then reset) | The shortcut is broken. A person who hasn't seen the code follows RECOVERY.md from the broken shortcut: extensions shown, `Nestsweep.exe.old` renamed to `Nestsweep.exe`, Product version checked. 1.0.5 starts and clears the record. Write down any step they couldn't follow. |
| G3 | New copy started, before it is ready | The new build starts. With a good build it finishes the update. With an E2/E3 build it puts 1.0.5 back by itself, because no watcher is left. |
| G4 | After the acknowledgement, before the old process exits | The new build starts; `.old` is removed at its next start. |
| G5 | During rollback, after the previous exe is put back but before the record is cleared (x64dbg breakpoint after the rollback's `MoveFileExW`) | 1.0.5 starts and clears the record. |
| G6 | During rollback, after the unhealthy exe was moved aside. Force the fallback directly: in x64dbg, make the rollback's first `MoveFileExW` (`.old` over `Nestsweep.exe`) return FALSE (`RAX=0`, last error 5). The fallback then renames `Nestsweep.exe` to `.failed`. Reset right after that rename | `Nestsweep.exe` is missing, and `.old` and `.failed` are present. Following RECOVERY.md row 1 brings 1.0.5 back, and the record clears once its hash matches. `Nestsweep.exe.failed` is removed at a later start, because the rollback recorded its provenance before moving it. A `.failed` without that record is kept. |
| G7 | Failed swap and failed undo (x64dbg breakpoint on the 2nd `MoveFileExW`; create a folder named `Nestsweep.exe`, then continue) | The install fails and `update_pending` stays. Remove the folder, then follow RECOVERY.md row 1. 1.0.5 starts and clears the record. |
| G8 | Early crash with no watcher: E1 build, kill the old process right after the new one starts | No automatic recovery is possible (the crash is before Python runs Nestsweep's code). RECOVERY.md row 2 brings 1.0.5 back. |
| G9 | Kill only the old (watching) process right after a good new build starts | The new build finishes the update at its next start, not earlier. |
| G10 | Quarantine: reset during a move-in, a put back and a shortcut Delete for good (breakpoints on `SetFileInformationByHandle`, and on the manifest's `MoveFileExW`) | Every item is either at its original place or listed and restorable, or (a deleted shortcut) listed as no longer in quarantine with **Forget**. The manifest is readable. |

## H. Native Windows quarantine

Run H1–H6 in **both** areas: per-user (standard account, leftover under the profile) and machine
(admin, leftover under Program Files). Each area gets a **folder** and a **real `.lnk`**.

| # | Check | Pass when |
|---|---|---|
| H1 | Move in | After uninstalling a test program, its leftover folder and Start Menu shortcut are moved into quarantine and listed under "Removed leftovers". |
| H2 | Put back | The folder and the shortcut each go back to their exact original paths, and the shortcut still opens its target. |
| H3 | Delete for good (shortcut) | The shortcut's slot is removed. Nothing outside the quarantine folder changes. |
| H4 | Folders aren't deleted permanently | **Per-user area:** a quarantined folder offers **Put back** and **Show in folder**, but not **Delete for good**. Show in folder opens Explorer on that item inside its own numbered folder (Process Explorer shows `C:\Windows\explorer.exe` started by full path). After deleting it there, the item shows "no longer in quarantine", and **Forget** removes the line. **Machine area:** only **Put back** is offered (no Show in folder). Run `icacls "%ProgramData%\Nestsweep\Quarantine"` before H1 and after H7: the output is identical. |
| H5 | File in use | Hold a quarantined shortcut open without delete sharing (PowerShell `[IO.File]::Open(path,'Open','Read','Read')`). **Delete for good** fails and the item stays intact and restorable. After the handle is closed, it succeeds. |
| H6 | Replaced item | Replace a quarantined item with another of the same name. It shows as not the item that was moved in, offers only **Show in folder**, and Put back, Delete and Forget are all refused. |
| H7 | Damaged, missing or locked records | Run each case separately, in each area. In every case the Uninstaller page shows the "can't be read" notice, a new uninstall leaves its leftovers in place, every quarantined item stays in its numbered folder, `manifest.json.bak` (if any) is unchanged, and the machine area's `icacls` output doesn't change (as in H4). (a) **Truncated** `manifest.json`: the notice mentions the backup; RECOVERY.md's steps for that area (Explorer for the personal area, an administrator Command Prompt for the machine area) restore the listing. (b) **Renamed away, `.bak` left:** as (a). (c) **Both deleted, item folders left:** the notice doesn't mention a backup, and nothing is restored automatically. Personal area: following RECOVERY.md's "no backup" route (move items back by hand, then rename the manifest) gets Nestsweep working again with an empty quarantine. Machine area: RECOVERY.md says to open an issue before changing anything; check that the refusal stays in place until then. (d) **Held open** with no sharing (PowerShell `$h = [IO.File]::Open(path,'Open','Read','None')`): the notice appears. After `$h.Close()`, reopening the Uninstaller page lists the items again with no warning. (e) **Valid JSON, invalid record** (replace the contents with `[{}]`): as (a). |
| H8 | Untrusted machine area (run last: it changes the ACL on purpose) | Grant Users write access to `%ProgramData%\Nestsweep\Quarantine`: machine-quarantine moves and changes are refused with the "can be changed by non-administrators" message. |

## I. Earlier VM gates (still required)

Every section of [VM-TESTING.md](VM-TESTING.md) except the self-update parts (sections 7 and 7b),
which C–G replace, passes on both VMs:

| # | VM-TESTING section | Covers |
|---|---|---|
| I1 | 1. Elevation and accounts | elevated and other-admin behaviour (NS-02) |
| I2 | 2. Cleanup | safe defaults, approved plan only, junctions, Recycle Bin separate (NS-03, NS-04, NS-15, NS-16) |
| I3 | 3. Uninstaller | suspended start, job tracking, leftovers opt-in, tasks and services (NS-05, NS-14) |
| I4 | 4. Sleep and Startup | records before changes, verified wake (NS-06, NS-16) |
| I5 | 5. App updates | exact version and source (NS-13) |
| I6 | 6. Drivers | allowlisted scope, every instance listed, restore target (NS-07, NS-08, NS-09) |
| I7 | 7b, required-update recovery only | offline with a known required update: changes locked, scans and Wake work, **Check again** unlocks after reconnecting; dialogs queue |
| I8 | 8. Accessibility | keyboard-only use, focus on Cancel, Narrator, 150% DPI |
| I9 | 9. Release pipeline | create-only draft, attestation, licences, stale-exe build check |

## J. Publish

| # | Check | Pass when |
|---|---|---|
| J1 | Same commit | The `v1.0.5` tag points at the candidate commit recorded above. |
| J2 | Production signature | `release_sign.py sign` succeeded with the production key, `--expect-sha256` from the run summary and `--commit` of the tag (attestation verified). |
| J3 | Assets | The draft lists exactly `Nestsweep.exe`, `Nestsweep.exe.sha256` and `Nestsweep.release.json`. `release_sign.py verify` passes on the downloaded files, and C1 holds. |

## K. Immediately after publishing (controlled smoke test)

| # | Check | Pass when |
|---|---|---|
| K1 | Real v1.0.4 | On a fresh VM, the published v1.0.4 exe (SHA-256 `54e40f25…308db78`) updates in-app to the published v1.0.5. It shows the C2 behaviour, and the v1.0.4 `.old` is removed once the 1.0.5 window has loaded. |
| K2 | Real v1.0.3 | The same from the published v1.0.3 exe. |
| K3 | If K1 or K2 fails | Point users to docs/RECOVERY.md (download v1.0.5 by hand), then follow RELEASING.md "Bad published release". |
