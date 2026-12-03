# v1.0.5 release acceptance checklist

This is the complete list. v1.0.5 is published when every line below is marked **Pass** for the
exact candidate commit, and not before. Nothing is added to it during testing: if a test turns up
a new problem, the fix gets a new candidate commit and the checklist starts again from section A
for the parts that commit touches.

Record each result as `Pass` / `Fail` with the date, the Windows build, and a note. Run sections
C–H on **one Windows 10 VM and one Windows 11 VM**, each with a standard (non-admin) account and an
admin account. Take a VM snapshot before each update test so it can be repeated from the same
state.

Candidate commit: `________________` (every build below must come from this commit; check the
exe's SHA-256 against the CI run summary).

## A. Gate before any VM work

| # | Check | Pass when |
|---|---|---|
| A1 | Windows test suite | `python -m unittest discover -s tests -v` on Windows x64 with `requirements-build.lock` installed: 0 failures, 0 errors. Attach `test.log`. |
| A2 | CI on the candidate | The `build.yml` run for the candidate commit is green (lint, tests, notices, build, `check_release`). |
| A3 | Independent review | Codex has re-verified the candidate commit against its round-1 to round-5 findings, and nothing it raises is in "Release blockers" (docs/REMEDIATION.md, round 5). |
| A4 | Repository settings | Release immutability on; `v*` tag ruleset limited to the maintainer; maintainer 2FA on. |

## B. Production key

| # | Check | Pass when |
|---|---|---|
| B1 | Key generated offline | `tools/release_sign.py keygen` has run on the maintainer's PC; the private key file and passphrase are backed up offline; the key is in neither the repo nor CI (`git log -p \| findstr /i "PRIVATE"` finds nothing). |
| B2 | Public key shipped | `PUBLIC_KEYS` in `nestsweep/updater.py` holds exactly the production key, committed in (or before) the candidate commit; the fingerprint is in the README. |
| B3 | Production signature verifies | A manifest signed with the production key for a test exe passes `release_sign.py verify`, and the candidate build accepts it (B5 setup). |
| B4 | Other keys refused | The candidate build ignores the same manifest signed with a throwaway key, and ignores it with one byte of the exe changed. |
| B5 | How B3/B4 are run | Use a private test repository: build the candidate with only `REPO` pointed at the test repo (no other change; diff attached), keep the production `PUBLIC_KEYS`. |

## C. Packaged v1.0.4 migration

| # | Check | Pass when |
|---|---|---|
| C1 | Real v1.0.4 binary | The installed exe's SHA-256 is `54e40f25…308db78` (the published v1.0.4). |
| C2 | Pre-publish migration | A v1.0.4 rebuilt from the `v1.0.4` tag with only `REPO` pointed at the test repo, and the same PyInstaller version as the published build, updates in-app to the candidate. In Process Explorer the 1.0.5 process restarts once and runs from its own `_MEI…` folder; the 1.0.5 UI is shown; there is no "couldn't start cleanly" message. |
| C3 | Legacy `.old` handled | After C2, `Nestsweep.exe.old` (the v1.0.4 exe) is removed once the 1.0.5 window has loaded, and no update record is left. Then copy any other file to `Nestsweep.exe.old`: it is **not** removed, and **Update now** reports it by name. |
| C4 | Real binary after publishing | Within an hour of publishing, the real v1.0.4 exe (C1) on a fresh VM updates to the published v1.0.5 with the same results as C2–C3. If it fails, follow RELEASING.md "Bad published release". |

## D. Successful update

Use a test build `1.0.5.1` of the candidate (version bumped only), signed with the production key
(or the test-repo key from B5), published to the test repo.

| # | Check | Pass when |
|---|---|---|
| D1 | Update | **Update now** installs it; the new window opens within a few seconds; the old process exits within 3 minutes. |
| D2 | Commit | After the old process exits, the update record is marked committed (`update_pending` in `state.db` has `"phase": "committed"`), and `Nestsweep.exe.old` is still there. |
| D3 | Finish | Close and reopen Nestsweep: `Nestsweep.exe.old` is gone, `update_pending` is empty, About shows 1.0.5.1. |
| D4 | Not elevated | Repeat D1 from an elevated window: **Update now** is refused with "open Nestsweep normally". |

## E. Intentionally failed updates

Each is a separately built 1.0.5.1 test exe. Pass for every row: within 3 minutes the previous
version is running from `Nestsweep.exe` and says the update didn't start; `Nestsweep.exe.old` and
the update record are gone; **Update now** is offered again (no "still being finished" message).

| # | Failure | How |
|---|---|---|
| E1 | Crashes at start | `nestsweep/__main__.py` raises before the window opens. |
| E2 | Hangs before ready | `Api.app_ready` sleeps forever. |
| E3 | Fails its self-check | `rules.ini` removed from the bundle (also: an empty rules file). |
| E4 | Can't acknowledge | Deny write on `%LOCALAPPDATA%\Nestsweep\update-health.json` before updating. |
| E5 | Can't be started | Rename the new `Nestsweep.exe` away immediately after the swap (breakpoint or script): the previous version is restored at once and an error is shown. |

## F. Rollback

| # | Check | Pass when |
|---|---|---|
| F1 | Atomic rollback | In E1/E2, Process Monitor shows the previous exe put back with a single rename of `Nestsweep.exe.old` over `Nestsweep.exe` (the new one had exited or was stopped). |
| F2 | Rollback blocked by another program | During E2, hold the new exe open without delete sharing (PowerShell: `$h = [IO.File]::Open("<path>\Nestsweep.exe", 'Open', 'Read', 'Read')`). The rollback can't move it: the old process exits leaving `Nestsweep.exe.old` and the record. Close the handle (`$h.Close()`), start Nestsweep (the E2 build): within 150 s it puts the previous version back by itself. |
| F3 | Second attempt | Immediately after any E row, install a good 1.0.5.1: it succeeds as in D. |

## G. Interrupted recovery

Hard-reset the VM (power off, not shut down) at each point. Pass for every row: after boot,
starting Nestsweep gives a working copy; after at most one more restart there is no update record
and no `Nestsweep.exe.old`; **Update now** works.

| # | Interruption point | Expected after boot |
|---|---|---|
| G1 | During the download / check (before the swap) | Previous version; leftover `.nestsweep-update-*.exe` removed at the next install attempt. |
| G2 | Between the two renames (breakpoint in `updater.swap`) | Only `Nestsweep.exe.old` exists. Starting it renames itself back to `Nestsweep.exe` and clears the record. (Shortcuts point to the missing exe until then: documented.) |
| G3 | New copy started, before it is ready | New build starts; if it is healthy it finishes the update; with an E1–E3 build it puts the previous version back by itself (no watcher is left). |
| G4 | After the acknowledgement, before the old process exits | New build; `.old` removed at the next start. |
| G5 | During a rollback (E2, reset when the old process starts stopping the new one) | Either version runs; the record is cleared; with the E2 build the next start puts the previous version back. |
| G6 | Kill only the old (watching) process right after the new one starts (Task Manager) | The new build finishes the update at its next start (not earlier: the watcher's state is checked). |

## H. Native Windows quarantine

Run as a standard user (per-user quarantine) and as admin (machine quarantine under ProgramData).

| # | Check | Pass when |
|---|---|---|
| H1 | Move in | Uninstall a test program with a leftover folder and shortcut: both are moved into quarantine (same drive, instant), listed under "Removed leftovers". |
| H2 | Put back | Both go back to their exact original paths and leave the list. |
| H3 | Delete for good | The item and its slot are removed; nothing outside the quarantine folder changes. |
| H4 | Partial delete | Hold a file inside a quarantined folder open (e.g. `notepad` on a .txt in it), then **Delete for good**: it reports the failure; the item is listed with "Deleting it didn't finish…", offers only **Finish deleting** (no **Put back**); after closing the file, **Finish deleting** removes it. |
| H5 | Swapped item refused | Replace a quarantined folder by another folder of the same name (Explorer, as admin for the machine area): **Put back** and **Delete for good** both refuse and leave both folders alone. |
| H6 | Missing item | Delete a quarantined item outside Nestsweep: it is listed as no longer in quarantine with only **Forget**, which removes the line and deletes nothing. |
| H7 | Untrusted machine area | Grant Users write access to `%ProgramData%\Nestsweep\Quarantine`: machine-quarantine moves, restores and deletes are refused with the "can be changed by non-administrators" message. |

## I. Publish

| # | Check | Pass when |
|---|---|---|
| I1 | Same commit | The `v1.0.5` tag points at the candidate commit recorded above. |
| I2 | Signing | `release_sign.py sign` succeeded with `--expect-sha256` from the run summary and `--commit` of the tag (attestation verified). |
| I3 | Assets | The draft lists exactly `Nestsweep.exe`, `Nestsweep.exe.sha256`, `Nestsweep.release.json`; `release_sign.py verify` passes on the downloaded files. |
| I4 | After publishing | C4 passes. |
