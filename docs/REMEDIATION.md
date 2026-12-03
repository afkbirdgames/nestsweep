# v1.0.5 safety remediation

This answers the independent audit of v1.0.4 (`05ce9de`), findings NS-01 to NS-19. Each finding is
marked **Fixed** (the failure scenario can no longer happen as described), **Mitigated** (the
scenario is blocked or much narrower, with a stated remainder), **Restricted** (the operation is
switched off where its safety couldn't be established), **Deferred** (not done in this release,
with the reason), or **Needs verification** (only real Windows, a VM or the maintainer can
confirm). One finding can carry more than one status.

Tests named below live in `tests/test_remediation.py` and `tests/test_updater.py` unless noted.
Behavior that can only be proven on real Windows is listed in [VM-TESTING.md](VM-TESTING.md).

## Summary

Statuses reflect every round so far. Round 1 overstated three items (NS-09, NS-11, NS-13); the re-audit
was right, and they are corrected below. See "Round 2" for the re-audit's findings.

| ID | Finding (short) | Audit | Status (latest round) | Main changes |
|---|---|---|---|---|
| NS-01 | Updater accepts unsigned executables | Critical | **Fixed** in code; key provisioning and the one unsigned 1.0.4→1.0.5 hop **Need verification** | Ed25519 manifest; replay floor; redirects checked first; mandatory signing provenance (NEW-10); the 1.0.4→1.0.5 hop itself trusts GitHub HTTPS and the legacy checksum (v1.0.4 can't read the manifest) |
| NS-02 | One elevation grants admin to the whole app | High | **Mitigated**; broker **Deferred** | No per-user/Store uninstall, and no self-update, while elevated; protected winget path; one instance per session |
| NS-03 | Recommended Cleanup can delete working files | High | **Fixed** | Approved plan, identity re-checked on a handle that shuts out writers; registry fingerprints (NEW-08) |
| NS-04 | Recycle Bin emptied by bulk selection | High | **Fixed** (bulk path); separate action **Mitigated** (NEW-09) | Separate operation; refuses if count or size changed; wording no longer promises exact contents |
| NS-05 | Leftover deletion trusts inferred ownership | High | **Fixed** (files, shortcuts, tasks); **Mitigated** (registry, services) | Only the program's own registered Program Files folder can be pre-ticked (recoverable from quarantine); everything found by name is opt-in; moved through a handle to the reviewed object; tasks compared on their whole exported definition; quarantine records durable and fail closed (round 6); permanent delete limited to single files bound to the checked object (folders **Restricted**) |
| NS-06 | Sleep/Startup lose recovery state or misreport | High | **Fixed**; SCM APIs **Deferred** | Records before every change (Startup too); unreadable service never "restored"; start verified as running |
| NS-07 | Driver approval narrower than the WUA package | High | **Mitigated + Restricted**; compatible IDs **Need verification** | Allowlist; exact revision; every instance listed (NEW-06); re-checked after backups |
| NS-08 | Driver Restore can force onto several devices | High | **Restricted + Mitigated** | Fresh enumeration: target must be connected, no other device sharing its hardware ID |
| NS-09 | Privileged recovery trusts weak state | High | **Fixed** (round 1 and 2 claims were inaccurate; see round 3) | Per-area trust checks; every archive and side record used by a restore must itself be admin-only; quarantine checks its own trust; own folder never hidden, unreadable owner refused |
| NS-10 | No crash-safe commit or rollback for self-update | High | **Fixed** in code (round 6 invariants); the two-rename instant **Mitigated** by a tested manual procedure; **Needs verification** (hard-reset matrix, RELEASE-CHECKLIST G) | Durable state machine; record kept until the previous exe is back or the new one passed its self-check; exe.old removed only after the self-check; rollback only under the instance lock; unknown watcher stays unknown; docs/RECOVERY.md from a broken shortcut |
| NS-11 | CI can replace published binaries | High | **Fixed** in CI (round 1 claim was inaccurate); repo settings needed | Tag builds only ever *create* a draft; no uploads into an existing release (NEW-04) |
| NS-12 | Mandatory update is UI-only and fails open | Medium | **Fixed** | Backend gate; failed checks retried after a minute; persistent "Check again" (NEW-07) |
| NS-13 | WinGet installs a different version than reviewed | Medium | **Fixed** (round 1 claim was inaccurate); post-check **Deferred** | Version *and* source required; failed scans and duplicate IDs rejected |
| NS-14 | Failed/running uninstaller triggers leftover cleanup | Medium | **Fixed** (round 2 claim was inaccurate; see round 3) | Started suspended inside a job object; leftovers only when the job tracked it *and* processes could be listed before and after |
| NS-15 | Failed operations shown as successful | Medium | **Fixed** | Driver result judged against the requested count; skipped cleanup categories reported |
| NS-16 | Keyboard/confirmation behavior invites accidents | Medium | **Fixed**; Narrator/DPI **Need verification** | One dialog at a time (NEW-11); undo bound to the entry's current command |
| NS-17 | v1.0.0 Drivers scan crashes | Medium | **Fixed** (since 1.0.1); outreach needed | — |
| NS-18 | Provenance and binary notices incomplete | Medium | **Fixed** (notices, generated in CI tests too); provenance **Needs verification** | — |
| NS-19 | Local build can checksum a stale exe | Low | **Fixed** | — |

## Details

### NS-01: Self-updater accepts unsigned release executables — Fixed (key setup required)

**Change.** `nestsweep/updater.py` trusts nothing from GitHub except through a signed manifest,
`Nestsweep.release.json`. The manifest's payload holds the app, channel, version, tag, the exe's
SHA-256 and exact size, the minimum safe version and the notes. It is signed with Ed25519 by a key
created by `tools/release_sign.py keygen` on the maintainer's PC; the app ships only the public key
(`PUBLIC_KEYS`). A release without a valid manifest is ignored. The tag in the manifest must equal
the GitHub release's tag. The downloaded bytes must match the signed hash and size before they
touch disk and again on disk. Authenticode same-publisher checking is kept as an extra layer for
when releases are code-signed.

**Downgrade and replay.** Only a manifest newer than the running version is installable, and never
one older than the newest manifest this PC has already verified (`update_highest_seen`, monotonic).
The highest minimum safe version ever verified is kept (`update_min_safe`, monotonic). The binary
is bound to the version by the signature, so a re-tagged old exe can't pass.

**Redirects.** `_CheckedRedirects` validates every redirect target before it is followed, not just
the final URL.

**Migration of unsigned installs.** Copies 1.0.2–1.0.4 can't check signatures. They will take
1.0.5 the old way (`Nestsweep.exe` plus `Nestsweep.exe.sha256` from the same release), so the
release keeps those legacy assets. That single hop is only as trustworthy as the GitHub account
and pipeline *at that moment*, so before publishing 1.0.5: enable immutable releases, protect `v*`
tags, confirm 2FA (RELEASING.md), and publish the key fingerprint on afkbird.com and in the README
so anyone can verify 1.0.5 by hand. From 1.0.5 on, the unsigned path is closed. The 1.0.5 release
notes must not contain `[optional]` (older copies read that marker).

**Remaining risk.** Theft of the private key (it is passphrase-encrypted and never in CI or the
repo). An attacker in control of GitHub can still *withhold* updates (serve an old release or none);
they can't make a copy install anything. `PUBLIC_KEYS` accepts several keys, so rotation is "ship
a release adding the new key, then sign with it".

**Tests.** `ManifestTest`, `ReleaseInfoTest` (unsigned, foreign repo, manifest from another
release, replay below the floor, monotonic minimum, offline), `InstallTest` (exact bytes only,
nothing written on mismatch, same-publisher rule), `UpdateSourceTest` (test_safety_pass),
`ReleasePipelineTest.test_signing_tool_round_trip`, `test_release_gate`.

### NS-02: One elevation grants administrator rights to the entire app — Mitigated; broker Deferred

**Change.** `uninstaller.run_uninstaller` refuses per-user (HKCU) programs and Store apps while
elevated, before anything is launched; the UI explains how to reopen Nestsweep normally. When
elevated, `software_updater.winget_path` uses the real `winget.exe` inside App Installer's package
folder under `%ProgramFiles%\WindowsApps` (writable only by Windows) instead of the user-writable
alias; if it can't be found there, app updates are unavailable rather than running the alias.
`common.elevated_as_other_user` detects UAC elevation with a different administrator account and
the UI warns that per-user changes then apply to that account. A single-instance lock prevents a
second copy from acting in parallel.

**Deferred.** Splitting into an unelevated UI and a short-lived privileged broker is the
architectural rewrite this release avoids. The concrete harms in the finding (a per-user
uninstaller or a user-writable binary running as admin) are blocked directly.

**Needs verification.** Running winget from its package folder while elevated (VM-TESTING §5),
other-account detection (§1).

**Tests.** `UninstallerTest.test_per_user_uninstallers_never_run_elevated`,
`WingetTest.test_elevated_winget_never_uses_the_user_writable_alias`.

### NS-03: Recommended Cleanup can permanently delete files from a working folder — Fixed

**Change.** `cc_analyse` now returns a plan id. The plan holds every finding with its identity
(volume serial, file index, size, last-write time, read from a handle to the item itself:
`safety.file_identity`). `cc_clean(plan, ids)` deletes only that plan's items for the approved
categories. It never rescans, the plan can be used once, and it expires after 15 minutes.
`safety.delete_inside(..., expect=identity)` re-reads the identity from the delete handle and
refuses (counted as "changed") if the file was replaced, modified or touched. Folders are matched
by object identity and only removed when empty, so files created after approval keep their folder.

`%TEMP%`/`%TMP%` rules only run when the variable is Windows' default per-user temp folder
(`%LOCALAPPDATA%\Temp`, or its numbered Remote Desktop subfolder). `safety.cleanup_base_ok` refuses
anything inside anyone's personal folders. The confirmation lists the real folders.

**Remaining.** Approved temp and cache files are still deleted permanently, which is the point of
a cleaner; the scope is now exactly what was approved.

**Tests.** `CleanupPlanTest` (only unchanged approved files; unidentified items; folder identity;
no rescan, single use, unknown categories ignored; expiry; custom temp refused; temp in Documents
refused on Windows); `test_safe_ops.CustomCleanTest` end to end on Windows.

### NS-04: Recycle Bin preselected / reachable by bulk selection — Fixed

**Change.** The Recycle Bin rule is gone from `rules.ini`, and `EmptyRecycleBin` is no longer a
rule action, so Recommended, All and group selectors can't reach it. Cleanup has a separate
**Empty Recycle Bin…** button: the dialog shows the item count and size, focuses "Keep
everything", and `custom_clean.empty_recycle_bin` only proceeds if the bin still holds exactly
that count and size. The `SHEmptyRecycleBinW` HRESULT is checked.

**Tests.** `RecycleBinTest`, `test_guards.CleanupDefaultsTest`.

### NS-05: Leftover cleanup treats inferred ownership as sufficient — Fixed (files), Mitigated (rest)

**Change.** Only the program's own registered install folder can be pre-ticked (existing strict
conditions: inside Program Files, not personal, not shared). Name-matched registry keys and
shortcuts are now unticked like name-matched folders, services and tasks. At removal every item is
re-validated: folders must be the same object as when found; services must still point at the same
image inside the verified install folder; tasks must still run the same program. Folders and
shortcuts go to `nestsweep/quarantine.py`: a same-drive rename into
`%LOCALAPPDATA%\Nestsweep\Quarantine` (per-user items) or the admin-only
`%ProgramData%\Nestsweep\Quarantine` (machine items), recorded before the move, restorable from
the Uninstaller page, and deleted for good only on request. An item on another drive is left in
place; the Recycle Bin is not used as a fallback because Windows can silently delete items too big
for it.

**Remaining.** Registry keys, services and tasks are exported (.reg/.xml) before removal, but
restoring them is manual (double-click the .reg, `schtasks /create /xml`).

**Tests.** `UninstallerTest.test_replaced_folder_or_changed_service_is_left_alone`,
`test_only_the_registered_install_folder_is_pre_ticked`, `QuarantineTest` (round trip, never
overwrites, purge stays in its slot, tampered record refused, machine items need admin),
`test_guards.LeftoverPreTickTest`.

### NS-06: Sleep and Startup can lose recovery state or misreport restoration — Fixed; SCM Deferred

**Change.** `performance_optimizer.sleep` captures each part's *live* state, commits one recovery
record with all of it, and only then changes anything (restoring a part that was never changed is
a no-op). The journal now commits with `PRAGMA synchronous=FULL`. `sc stop` and `sc start` results
are checked (1062/1056 accepted); a service's start setting is read back after it is written; a
failed start leaves the record open so Wake can be retried. Startup's service path journals before
disabling and marks records reverted only after the registry write is confirmed. All changes are
serialized (one copy of the app, one change at a time).

**Deferred.** Moving from registry writes plus `sc` to Service Control Manager APIs. With results
verified, the misreporting and record-loss scenarios are closed without it. Automatic
reconciliation at startup is not added: the committed record means Wake always has what it needs.

**Tests.** `SleepRecoveryTest` (record before changes; failed start keeps the record open; Startup
record closed only after the change sticks), `PolicyGateTest.test_one_change_at_a_time`.

### NS-07: Driver update approval and backup narrower than the WUA operation — Mitigated + Restricted

**Change.** Classes are now an **allowlist** (display, media, image, camera, printer, monitor);
empty or unknown classes are refused. Unknown installed or offered dates are never "newer". For
each WUA package, every present device whose hardware IDs include the package's hardware ID is
computed; the package is only offered if *all* of them are eligible, and the dialog lists them.
At install the device list is re-enumerated live and must match what was shown. Every affected
device with a third-party driver is backed up (one failure blocks the package), and devices on a
built-in Windows driver are only updated when a restore point was verifiably created. The exact
(UpdateID, revision) shown is installed; a changed revision is reported as "no longer offered".

**Needs verification.** WUA can also apply a package through compatible IDs, which this
hardware-ID set may not see. The VM test (§6) checks two identical devices and a compatible-ID
case; if WUA reaches further, restrict to devices with no compatible-ID overlap.

**Tests.** `DriverScopeTest`, `test_guards.DriverClassTest`, `test_scans.DriverOfferTest`.

### NS-08: Driver Restore can force an older driver onto multiple devices — Restricted + Mitigated

**Change.** `UpdateDriverForPlugAndPlayDevicesW` acts on every present device with the hardware
ID, and a per-device-instance install isn't reliably available through it, so a restore is
**refused** when any other present device shares that hardware ID (the message points to Device
Manager's per-device Roll Back Driver). The user picks which backup to restore (newest first, not
assumed). Backups now record their single INF and restore requires exactly that INF. After
installing, the device's driver version is read back and the toast says whether it matches.

**Tests.** `DriverRestoreTest`.

### NS-09: Privileged recovery trusts insufficiently protected state — Fixed

**Change.** `safety.machine_root_trusted` checks `%ProgramData%\Nestsweep`'s owner *and* effective
ACL (no allow-write rule for anyone but Administrators, SYSTEM, CREATOR OWNER and service SIDs)
plus no reparse points inside. It runs before every backup and quarantine (`secure_machine_root`
moves an untrusted folder aside and recreates it) and before every restore (refuses). Each backup's
digest is also written beside it in the admin-only folder; restore requires journal, side record
and file to agree. Export and restore staging moved from `%TEMP%` into the admin-only folder. Sleep
recovery keeps re-checking services, and task/startup restores keep their path checks and refuse
`\Microsoft\` tasks.

**Tests.** `DriverRestoreTest.test_restore_refuses_without_trusted_permissions`,
`test_restore_refuses_a_digest_mismatch_with_the_admin_side_record`. ACL behavior: VM-TESTING §6.

### NS-10: Self-update has no crash-safe commit or automatic rollback — Fixed (round 5); one instant Mitigated

**Change (round 5 replaces the earlier patches).** The update is a small durable state machine,
one record (`update_pending`) written with synchronous SQLite commits:
`staged` (verified download next to the exe) → `swapped` (exe → exe.old, download → exe) →
`launched` (new copy started with its transaction id and the instance lock) → `committed` (the
watcher saw the new copy's acknowledgement) → cleared (exe.old removed). Every start runs one
recovery rule (`updater.recover`) that looks only at the record, the running version and the path
it runs from, so it gives the same answer however a crash happened:

- previous version at the main path: the update never took effect or was undone. Clear the record
  and the leftover download. This is non-destructive and also runs before an install, so an
  interrupted preparation never blocks updates (R4-01).
- new version at the main path: remove exe.old only if the watcher already committed, or this copy
  passed its self-check *and* the watcher process is verifiably gone (three-way check: alive / gone
  / unknown; unknown waits up to a day). Before an install, nothing is removed (R4-02).
- new version that failed its self-check or never became ready within 150 s, with no watcher:
  put the previous version back itself (`recover_unhealthy`).
- exe.old running and exe missing (a crash between the renames): it renames itself back.
- any other version, or an install that no longer exists: the record is history and is cleared.

Rollback stops the new copy, takes the instance lock, then replaces exe with exe.old in one rename
(moving a still-running new exe aside first only if that rename fails). The record is deleted last,
so an interrupted rollback is finished by the next start.

**Remaining.** A power cut in the instant between the two renames leaves only
`Nestsweep.exe.old`; starting it now restores itself, but shortcuts point at the missing exe until
then. Closing that instant entirely needs a separate launcher (future hardening).

**Tests.** `tests/test_interruption.py` crashes the real code at every rename, delete and record
write of a successful update (7 points), a failed one (9 points) and with an unhealthy new build,
then simulates a restart and checks the outcome; `HealthAndRollbackTest`, `ProcessStateTest`.

### NS-11: CI can replace published binaries without independent provenance — Fixed (CI); settings needed

**Change.** `.github/workflows/build.yml` no longer triggers on `release: published` or manual
re-attach. A `v*` tag builds once and creates or updates a **draft**; if the tag's release is
already published the job fails without touching it. Build inputs install with `--require-hashes`
from `requirements-build.lock` (the one source-only package is built with a hash-checked
setuptools from `requirements-bootstrap.lock`). Tag builds record a Sigstore build-provenance
attestation for the exe. The signing step happens on the maintainer's PC with `--expect-sha256`
set to the digest CI printed, so only the CI-built bytes get signed.

**Maintainer actions.** Enable immutable releases, add a tag ruleset for `v*`, keep 2FA on
(RELEASING.md).

**Deferred.** A separate SBOM: the hash lock plus attestation already pin and prove the inputs.

**Tests.** `ReleasePipelineTest.test_published_releases_are_never_rebuilt_or_replaced`,
`test_build_inputs_are_hash_checked_and_attested`, `test_no_signing_key_material_in_ci_or_repo`.

### NS-12: Mandatory update policy is UI-only and fails open — Fixed

**Change.** Every changing endpoint goes through `@_changes`, which calls `Api._gate`. Before the
first change of a session the update check is completed, so a slow network can't let a change
through early. A requirement comes from the signed manifest's minimum safe version and is
persisted; offline launches and failed installs keep changes locked. Read-only endpoints and undo
(`po_wake`, `po_wake_all`, `du_restore`, `du_backup`, `qu_restore`, switching back on what
Nestsweep switched off) stay available. The UI no longer unlocks after a failed install and offers
the download page.

**Tests.** `PolicyGateTest` (blocked in the backend; recovery allowed; undo-only switch-on; first
change waits for the check; every changing endpoint is gated; no UI unlock),
`ReleaseInfoTest.test_offline_keeps_a_known_requirement`.

### NS-13: App updates can install a different version or source — Fixed; post-check Deferred

**Change.** `winget upgrade` now passes `--version <reviewed>` and `--source <reviewed>`. The
scan's exit code is checked, and a table whose English column titles aren't present raises
"couldn't be read on this Windows display language" instead of showing no updates; the endpoint
reports it as a note. Windows patches are bound to their revision like drivers.

**Remaining / Deferred.** Non-English Windows can't use winget app updates until structured output
is available (restricted rather than guessed). Reading the installed version back after an upgrade
is deferred; winget's own result code and hash verification remain.

**Tests.** `WingetTest`.

### NS-14: Failed or still-running uninstaller can trigger leftover cleanup — Fixed

**Change.** `run_uninstaller` returns the exit code and whether a helper outlived the wait.
`uninstaller.outcome` allows leftovers only when the code is 0, no helper is still running, and the
uninstall registration is confirmed *absent*; MSI's 3010/1641 asks for a restart first, and
`common.reg_key_state` treats an unreadable key as unknown, never as gone. The other-programs list
is re-read before each leftover search.

**Tests.** `UninstallerTest.test_leftovers_need_success_and_verified_removal`,
`test_unreadable_registration_is_not_taken_as_removed`.

### NS-15: Failed system operations can be shown as successful — Fixed

**Change.** Cleanup actions raise when they didn't happen (clipboard, DNS); the Recycle Bin HRESULT
is checked. `windows_update.install` reports each requested update's download code, install
result, HRESULT and whether it was found; missing results count as failed. Driver scans return
notes when Windows Update can't be reached; driver installs show red when nothing was installed or
any update failed, with Windows' error code. The patch list excludes optional and browse-only
updates and notes when Windows Update is managed by an organization's server.

**Tests.** `RecycleBinTest.test_failed_actions_raise`, `test_windows_failure_is_reported_not_counted`,
`DriverScopeTest.test_scan_failure_is_reported`, `test_install_validates_ids_and_revisions`.

### NS-16: Keyboard and confirmation behavior increases accidental-change risk — Fixed

**Change.** `modal()` always opens with focus on Cancel (or the only button), traps Tab inside the
dialog, labels the dialog with its heading (`aria-labelledby`) and returns focus afterwards. The
Clean, leftover, Recycle Bin and purge dialogs are marked dangerous. Switching off a service or
task asks first; switching off a security, VPN, audio, input or accessibility helper needs an
explicit confirmation that the backend also requires. Under a required update the backend only
allows switching items on that Nestsweep itself switched off.

**Needs verification.** Narrator and high-DPI behavior (VM-TESTING §8).

**Tests.** `DialogTest`, `PolicyGateTest.test_switching_on_only_counts_as_undo_if_nestsweep_switched_it_off`.

### NS-17: Original v1.0.0 Drivers scan fails — Fixed (since 1.0.1); outreach needed

The `Device` class has existed since 1.0.1 and `test_scans.ScanSmokeTest.test_device_listing_builds_devices`
guards it. The real exposure is that **v1.0.0 and v1.0.1 have no self-updater** (v1.0.0 also
pre-ticked the Recycle Bin), so anyone running them must be told to download 1.0.5 by hand (Discord
and afkbird.com).

### NS-18: Reverse-engineering provenance and binary notices incomplete — Fixed (notices); Needs verification

**Change.** `tools/gen_notices.py` collects the full license texts of every bundled package (plus
PyInstaller's and Python's) from the build environment and fails the build if any is missing;
`nestsweep.spec` bundles `LICENSE`, `THIRD_PARTY_NOTICES.md` and the generated texts, and
Settings > Licenses shows them. `proxy_tools` publishes no license file, so its declared MIT terms
are recorded in `third_party_licenses/`.

**Needs verification (maintainer).** `docs/PROVENANCE.md` records what is known about where the
cleaning rules, strings and artwork came from. Only the maintainer can confirm they were written
independently and not copied from the commercial product's files; don't describe the project as
clean-room without that record (and legal advice if the claim matters).

**Tests.** `ReleasePipelineTest.test_notices_cover_every_bundled_package`.

### NS-19: Local build script can checksum a stale executable — Fixed

**Change.** `build.ps1` checks every native command's exit code, empties `dist\` before building,
and runs `tools/check_release.py` (exe exists, is newer than this build's start, and its version
resource matches the source) before writing any checksum. CI does the same.

**Tests.** `ReleasePipelineTest.test_local_build_cannot_checksum_a_stale_exe`, `test_release_gate`.

## Round 2: response to the re-audit of `cd893e7`

Every new finding was checked against the code before fixing. All were valid. Severity notes
are where my reading differed.

| ID | Re-audit finding | My assessment | Status | Change |
|---|---|---|---|---|
| Migration blocker | PyInstaller reuses the old build's extracted files when the updater starts the new exe at the same path | **Valid, most serious item.** PyInstaller 6.10+ treats such a process as a worker unless the archive path changed, so 1.0.5 would run with 1.0.4's UI, rules and DLLs, which vanish when 1.0.4 exits | **Fixed** in 1.0.5; packaged migration **Needs verification** | Builds ship `BUILD_VERSION`; 1.0.5 notices it started inside another build's files and restarts once with `PYINSTALLER_RESET_ENVIRONMENT=1`. Every self-launch (update, rollback, restart as admin) now resets the environment |
| NEW-01 | Quarantine restore/purge trust the manifest | Valid; needs a tampered/corrupt manifest, so Medium in practice, but cheap to close | **Fixed** | Record id must name its own slot, stored item must sit directly in it and match the identity recorded at move-in; restore destination must belong to that quarantine (profile vs machine), not protected, no link on the way; machine quarantine trust checked on every restore/purge; moves done through a handle |
| NEW-02 | Health check can discard the last working copy | Valid (High): a build missing its rules still called `app_ready` | **Fixed** | UI acknowledges only if overview *and* rules loaded; acknowledgement written atomically *before* `.old` is removed, and a failed write keeps it |
| NEW-03 | Rollback protocol can lose a completed swap; cross-account elevation | Valid (High) | **Fixed** | Transaction recorded before the swap; relaunch failure rolls back on the spot; acknowledgement must carry the transaction id and come from the launched process; self-update refused while elevated (no cross-account relaunch); change lock held until the window closes |
| NEW-04 | Draft check and `--clobber` upload race | Valid; harmless once immutability is on, but removed anyway | **Fixed** | CI only creates a new draft; an existing release (draft or not) makes it fail without uploading |
| NEW-05 | A quarantined folder with a junction strands driver backups | Valid (High) | **Fixed** | Trust is checked per area (root, driver backups, quarantine); payload junctions don't matter; our own folder with loosened permissions is refused, never moved aside (only a folder that isn't ours is) |
| NEW-06 | Driver dialog hides same-name devices | Valid (High), cheap | **Fixed** | Every affected instance listed with an instance label when names repeat; device set and driver versions re-checked after the restore point and backups, right before installing |
| NEW-07 | Known mandatory update stays unavailable after reconnecting | Valid | **Fixed** | Persistent banner with **Check again** (real refresh); backend retries a failed check after a minute |
| NEW-08 | Registry targets and concurrent file writers escape the plan | Valid | **Fixed** | Registry findings carry a content fingerprint compared before deletion; file delete handle no longer allows write sharing |
| NEW-09 | Recycle Bin totals aren't proof of contents | Valid; Low (needs a same-size swap while the dialog is open) | **Mitigated** | Wording now says it empties what's in the bin at that moment; count/size change still refuses. Per-item deletion isn't reliably available |
| NEW-10 | Signing tool doesn't enforce provenance | Valid | **Fixed** | `--expect-sha256` mandatory; exe's embedded version must equal `--version`; `gh attestation verify` pinned to this repo's `build.yml`, the tag, and GitHub-hosted runners; all checked before the key is opened |
| NEW-11 | Two dialogs compete for focus | Valid; Low | **Fixed** | Dialogs are queued; only one is ever open |

Gaps the re-audit noted inside the NS rows, also fixed: shortcut identity (NS-05), task arguments
and working folder compared, not just the program (NS-05), Startup records written before every
toggle and undo bound to the entry's current command (NS-06/NS-16), unreadable services and
services that stop right after starting are never counted as restored (NS-06), fresh enumeration
for restores (NS-08), descendant ACLs and legacy backups without a side record (NS-09),
uninstall helpers tracked by job object rather than names (NS-14), process-list failure treated
as "still running" (NS-14), partial driver results judged against the requested count (NS-15),
skipped cleanup categories reported (NS-15).

**Still open, by design:** the session-scoped single-instance lock (a second signed-in user can run
their own copy; per-user state is separate, machine changes are serialized only within a
session); the microsecond rename window in NS-10; compatible-ID scope (NS-07); Narrator/DPI;
the exact packaged 1.0.4→1.0.5 migration. All are in VM-TESTING.md.

**Tests added in round 2:** `tests/test_updater.py` (`HealthAndRollbackTest`, `TransactionTest`,
`BundleMismatchTest`) and `tests/test_remediation.py` (`QuarantineTrustTest`, `AreaTrustTest`,
`DriverRound2Test`, `CleanupRound2Test`, `StartupRound2Test`, `UninstallRound2Test`,
`WingetRound2Test`, `UpdateUiRound2Test`, plus the stricter signing round trip and
`test_notices_are_actually_generated_from_the_installed_packages`).

## Round 3: response to the re-audit of `0550485`

Codex was right that round 2 overclaimed NEW-02, NS-09 and NS-14. Every item below was checked
against the code before it was fixed.

| ID | Re-audit finding | Assessment | Status | Change |
|---|---|---|---|---|
| R2-01 | A missing `rules.ini` loads as an empty, successful rule list, so a broken build still acknowledges | **Valid, blocker.** `configparser.read` ignores missing files | **Fixed** | `load_rules` raises for a missing, unreadable or rule-less file; `app_ready` runs `self_check()` (rules, UI files, own `BUILD_VERSION`) before acknowledging; a failed check sends nothing and the update is rolled back |
| R2-02 | The new copy could remove `.old` before the watcher checked it was the launched process; an independently opened copy could win the lock handoff | **Valid, blocker** | **Fixed** | The new copy only *acknowledges*, and only for the transaction passed in its own environment; the watcher alone commits (removes `.old`, clears the record) after checking the launched PID; the instance lock is an inherited handle passed straight to the new process, so no other copy can start in between; if the watcher dies, a healthy start of the new version finishes only after every deadline (`reconcile_stale`) |
| R2-03 | Quarantine saved the identity only after the move | **Valid, blocker** | **Fixed** | Identity read from the source and saved with the record *before* the rename; the rename re-checks it on the handle; a failed move removes the record and reports failure; records of moves that never happened are pruned |
| NEW-01 (rest) | Destination by pathname; purge by pathname | Valid | **Fixed** (destination); **Mitigated** (purge) | The rename is relative to a handle on the destination folder that is held open and checked to have no junction on its path. Purge first moves the checked object, by handle, to a fresh name in its own slot, then deletes that; the slot is the user's own (per-user) or verified admin-only (machine) |
| R2-04 | Job-assignment and process-list failures cancel out into "finished" | Valid (reproduced logic) | **Fixed** | Process-list failure is `None`, never empty; leftovers need `tracked` and lists before and after |
| R2-05 | Legacy completed `enable` rows read as unfinished | Valid | **Fixed** | Journal rows carry `v: 2`; rows without it are completed by definition; undo is also re-validated against the live entry (same command, still off) |
| R2-06 | Signing checks reopened the path; commit not pinned | Valid | **Fixed** | One read into a private copy; digest, PE version, attestation and signing all use that copy; mandatory `--commit` passed to `gh attestation verify --source-digest` |
| R2-07 | Job handles leaked | Valid | **Fixed** | Closed in `finally` and on assignment failure |
| Migration | A second mismatch still loaded the UI | Valid | **Fixed** | Second mismatch shows an error and exits; `self_check` also refuses mixed bundles |
| NEW-05 (rest) | Unreadable owner treated as foreign | Valid | **Fixed** | Refuses instead of moving the folder aside |
| NEW-06 (rest) | Short instance labels ambiguous | Valid | **Fixed** | Full instance ID |
| NEW-08 (rest) | Registry compare-then-recursive-delete race | Valid | **Fixed** (to a microsecond window) | Only the approved snapshot's values are deleted, then only keys left empty; a value or subkey added later survives. Remaining: a value added between the final emptiness check and `DeleteKey` |
| NS-05 (rest) | Multi-action tasks, triggers, account unchecked; "opt-in" wording | Valid | **Fixed** | SHA-256 of the whole exported task XML recorded and compared; wording corrected (the registered install folder can be pre-ticked, by design) |
| NS-06 (rest) | Briefly running service counted restored | Valid | **Fixed** | Must be running, and still running 3 seconds later |
| NS-08 (rest) | Absent devices not distinguished | Valid | **Fixed** | `Get-PnpDevice -PresentOnly`; the target must be connected; absent same-ID devices still count as a reason to refuse |
| NS-09 (rest) | Descendant ACLs; side record ACL | Valid | **Fixed** | The archive and its side record must each be admin-only on every restore |
| NEW-04 (rest) | Publishing a fresh draft before its uploads finish | Valid; maintainer action | **Mitigated** (procedure) | RELEASING.md: publish only when CI is green and all three assets are listed; clients ignore a release without a signed manifest anyway |
| NS-18 | Notice test fails without PyInstaller | Valid | **Fixed** | Skips unless both bundled packages and PyInstaller are installed (CI has both) |

**Still open, by design:** the session-scoped instance lock; the NS-10 two-rename window; the NS-08
gap between enumeration and the forced install; WUA compatible-ID scope; the registry `DeleteKey`
window; Narrator/DPI; the packaged 1.0.4→1.0.5 migration; key provisioning and repository
settings. All are in VM-TESTING.md or RELEASING.md.

**Tests added in round 3:** `tests/test_updater.py` (acknowledge-only, foreign copies, watcher
commit, stale reconciliation, lock/transaction handoff, fail-closed second mismatch) and
`tests/test_remediation.py` (`RulesHealthTest`, `QuarantineRound3Test`, `Round3MiscTest`, live
undo, legacy rows, untracked uninstalls, per-file restore ACLs, snapshot-only registry delete,
staged signing with a pinned commit).

## Round 4: response to the review of `096d031`

This review ran on real Windows (x64, build 26300), and it caught what my Linux-only testing
couldn't: the handle-relative rename from round 3 is rejected by `SetFileInformationByHandle`
(`ERROR_INVALID_PARAMETER`), which broke every quarantine operation. Every item below was checked
against the code before it was fixed.

| ID | Finding | Assessment | Status | Change |
|---|---|---|---|---|
| R3-01 | Handle-relative rename fails on Windows x64 | **Valid, blocker** (my round-3 code was untested on Windows) | **Fixed; needs a Windows run** | Back to the absolute-path rename that Codex's control and round 2 showed working on Windows. The destination folder is still held open without delete sharing for the whole move (it can't be renamed, removed or replaced, and neither can the folders above it while it is open), still checked to be that folder with no link on its path, and the result is opened afterwards and checked to be the same object in the expected place |
| R3-02 | `_prune` removed a parent folder taken from an unchecked record | **Valid, High** | **Fixed** | The only folder pruning can remove is the slot rebuilt from the quarantine root and a valid record id, and only if it is a plain, empty folder |
| R3-03 | One update transaction could remove another's fallback; stale cleanup could race a live watcher | **Valid, High** | **Fixed** | Commit and rollback check that their transaction is still the active one *before* any file is touched; the watcher acts on its own copy of the transaction; no second update while one is unfinished; stale cleanup requires the recorded watcher process (id and creation time) to be gone, not just elapsed time |
| R3-04 | Two final process snapshots could disagree; Store removal misreported | **Valid** | **Fixed** | One snapshot per check decides both "running" and "unknown"; Store removal returns a tracked result and absence is still confirmed |
| R3-05 | Interrupted purge hid the remaining item | **Valid** | **Fixed** | Purge deletes in place (no intermediate rename); a partial failure leaves the item listed for retry |
| R3-06 | Signing staging could be left behind | **Valid, Low** | **Fixed** | `TemporaryDirectory` covers the read, write and every check |
| R3-07 | Legacy migration left `.old` behind | **Valid, Low** | **Fixed** | With no transaction recorded, a copy that passed its self-check removes the `.old` that 1.0.2–1.0.4 left, as those versions expected |
| R2-05 (rest) | Live check outside the lock; task changed by name later | Valid | **Fixed** | Startup toggles now read, classify, gate and change under the change lock, and `set_enabled` reads the entry once more right before writing and refuses if its command changed |
| R2-07 (rest) | Job handle leaked if resume failed | Valid | **Fixed** | One `try/finally` from job creation onward |
| NEW-05 (rest) | Empty owner answer treated as foreign | Valid | **Fixed** | Anything that isn't a well-formed SID is refused |
| NEW-08 (rest) | Snapshot held names only; separate reads; read errors looked empty | Valid | **Fixed** (to a per-value window) | One read produces the snapshot (each value's name *and content digest*) and the fingerprint; each value is compared right before deletion and kept if rewritten; emptiness uses `QueryInfoKey`, which raises instead of returning empty. Remaining: a write between a value's comparison and its deletion |
| NS-05 (rest) | Ownership and digest from two reads | Valid | **Fixed** | One PowerShell pass exports each task once; the program (for ownership) and the digest come from that same XML |
| — | A local named `live` in `set_enabled` shadowed the new `live()` | Found by lint this round | **Fixed** | Renamed |

**Not changed, as reviewed:** the staged signing copy is reopened by path inside a private
temporary folder on the maintainer's own PC; the NS-06 check is two observations, not continuous
monitoring; driver enumeration-to-install and compatible-ID scope remain VM items.

**What this round shows:** three of the last four review rounds found Windows-only behavior (the
PyInstaller restart, the rename, handle semantics) that tests on Linux can't reach. A real Windows
run of the suite with the pinned build dependencies is now a release gate, along with the VM
checklist.

**Tests added in round 4:** `RenameRound4Test`, `UpdateOwnershipRound4Test`, `UninstallRound4Test`,
`OwnerRound4Test`, registry snapshot tests with rewritten values and unreadable keys, interrupted
purge, slot-scoped pruning, and the execution-time Startup re-check.

## Round 5: convergence (response to the review of `f009201`)

The aim of this round was a release candidate, not more scope. Every round-4 finding was checked
against the code before it was fixed; all eight were valid.

**The updater: patches replaced by a state machine.** Rounds 2–4 each found another transaction
edge case, because recovery was spread over several functions that each guessed from partial
information. Round 5 replaces them with the explicit state machine described under NS-10: four
recorded phases and one recovery rule driven by facts that survive any crash (record, running
version, running path). It is somewhat more code than round 4 (each recovery case is now spelled
out instead of implied), but every case is in one place, and it is tested by crashing it at every
step rather than by checking that individual safeguards exist.

| ID | Finding | Assessment | Status | Change |
|---|---|---|---|---|
| R4-01 | An interrupted preparation blocked updates forever | **Valid, High** | **Fixed** | A record whose `from` version is running from the main path is cleared, with its download, by the next install attempt (no restart needed) |
| R4-02 | Install could delete `.old` while the running build was unhealthy | **Valid, High** | **Fixed** | Install only runs the non-destructive recovery; exe.old is removed only for a committed update or by a build that passed its self-check with no live watcher. It also refuses while an unexplained `Nestsweep.exe.old` exists, instead of deleting it |
| R4-03 | Purge deleted a path checked earlier | **Valid, High** | **Fixed** | Delete for good marks the record `purging`, moves the stored object by handle (identity checked on the handle) to a staging name built from the quarantine root and record id, re-checks the staged object's identity, and deletes only that |
| R4-04 | A post-rename verification failure was reported as an ordinary failure | **Valid** | **Fixed** | After the rename, the held source handle reports where the object is; anything other than "at the destination" raises `MovedButUnverified` (with Windows' answer). Quarantine keeps the record in that case instead of dropping it |
| R4-05 | A partly purged folder was still offered as Put back | **Valid** | **Fixed** | Records are `intact`, `purging`, `pending` or `missing`, shown as such. Only `intact` offers Put back; `purging` offers only Finish deleting (and restore refuses it server-side); `pending`/`missing` offer only Forget, which deletes nothing |
| R4-06 | Mixed-action tasks were judged by their first program | **Valid** | **Fixed** | A task is offered only if *every* action is a program inside the install folder; mail, message, COM-handler, unreadable or mixed actions mean it is left alone |
| R4-07 | Store absence was inferred from empty output | **Valid** | **Fixed** | The check must print exactly `present` or `absent` (with `-ErrorAction Stop`); anything else is "unknown", and leftovers aren't offered |
| R4-08 | Legacy `.old` retirement assumed where the file came from | **Valid** | **Fixed** | Removed only with no transaction recorded and only if the file is byte-for-byte the published v1.0.3 or v1.0.4 exe (SHA-256 as GitHub records it). Any other `.old` is kept and reported |
| NEW-08 (rest) | DeleteKey could erase a value written after the emptiness check | Valid | **Fixed by refusal** | Cleanup never deletes registry keys, only approved values that are still unchanged. Empty keys stay (documented) |
| R2-05 (rest) | Sensitivity confirmation used the listed entry | Valid | **Fixed** | Judged on the entry Windows has now (and the listed one), under the change lock |
| — | `process_alive` treated read errors as "gone" in some paths | Valid | **Fixed** | `process_state` returns alive / gone / unknown; only a certain "gone" allows a destructive step |

### Release blockers

*(Superseded by round 6: Codex's review of `126f10e` reproduced five blockers, listed there.)* None are known in the code. These must all be true before v1.0.5 is published (they are sections
A, B and I of [RELEASE-CHECKLIST.md](RELEASE-CHECKLIST.md)):

1. Codex has independently verified the candidate commit, and found nothing new at release-blocker level.
2. The full test suite passes on real Windows for the candidate commit.
3. The production signing key exists offline and its public half is in `PUBLIC_KEYS`. With the
   list empty, 1.0.5 would have no way to verify any later update.
4. Every section of RELEASE-CHECKLIST.md passes on Windows 10 and Windows 11, including packaged
   v1.0.4 migration, successful, failed and interrupted updates, rollback, and quarantine.
5. Repository settings: release immutability, a maintainer-only `v*` tag ruleset, and 2FA.
6. The maintainer confirms the provenance statement (NS-18).

### Acceptable documented limitations

- **Two-rename instant.** If power is cut between the two renames, only `Nestsweep.exe.old`
  remains. Starting it restores itself, but shortcuts are broken until then.
- **Unreadable watcher.** If the watcher's state can't be read at all, the previous exe is kept for
  up to a day before a healthy build removes it. This wastes some disk space and is never destructive.
- **Unexplained `.old`.** An unrecorded `Nestsweep.exe.old` that isn't a published v1.0.3/1.0.4
  exe blocks in-app updates, with a message naming it, until the user removes it. This includes
  a v1.0.2 copy, which is no longer published.
- **Two installs.** One install's unfinished update blocks in-app updates from another copy for
  the same Windows user until that install is started once. The message names the install.
- **Registry.** Empty registry keys are left behind by Cleanup. Each value is compared and then
  deleted, so a write in between those two steps is lost; Windows has no conditional delete.
- **Uninstaller registry leftovers.** A whole leftover key tree is exported to `.reg` and then
  deleted. A value written between the export and the delete isn't in the backup. These items are
  opt-in.
- **Quarantine purge.** The staged object's identity is checked, then it is deleted by path. In
  between, it is protected only by the quarantine folder's access control (the user's own folder,
  or an administrators-only one that is verified each time).
- **Conservative refusals.** These are left for the user to remove by hand: tasks with any
  non-program action, Store apps whose removal can't be confirmed, and quarantine items that
  moved but couldn't be verified (shown with where Windows reports them).
- **Deferred earlier, unchanged.** The NS-02 admin broker, the NS-06 SCM APIs and the NS-13
  post-install check.

### Future hardening opportunities

- A small separate launcher that owns the exe swap, closing the two-rename instant.
- Update records keyed by install path, so separate installs never wait on each other.
- Purge by deleting each child through handles opened beneath a held directory handle.
- Snapshot-bound (per-value) removal for uninstaller registry leftovers, as Cleanup does.
- Authenticode signing of the exe, alongside the Ed25519 manifest.
- The NS-02 broker, the NS-06 SCM APIs and the NS-13 post-check.

**Tests added in round 5.** `tests/test_interruption.py`:
- crash sweeps over every update step (successful, failed and unhealthy-build runs);
- crash sweep over every purge step;
- R4-01, R4-02, R4-03, R4-04 and R4-05 scenarios;
- moved installs and unexplained `.old` files;
- pending, missing and intact record states.

Elsewhere:
- `ProcessStateTest`;
- held-open rollback, the moved-aside build and the unwatched unhealthy build;
- task-action data cases and the Store answer cases;
- emptied keys never deleted;
- live-entry sensitivity;
- legacy `.old` provenance.

The round-4 tests that asserted source text were replaced by behaviour tests where the behaviour
can be run off Windows.

## Round 6: smaller and demonstrably safe (response to the review of `126f10e`)

Codex ran `126f10e` on Windows x64 (build 26300). Of 233 tests, 221 passed, 7 were skipped and 0
failed. It also reproduced five release blockers. Each was checked against the code and confirmed
before it was fixed; the shortcut identity mismatch I found independently while reading the code.
This round **reduces** what v1.0.5 does instead of adding more mechanisms. The changes are held to
seven invariants:

| # | Invariant | Where it is enforced | Proven by |
|---|---|---|---|
| 1 | Update recovery records are kept until the working exe is restored or the replacement is confirmed healthy | `install` clears the record after a failed swap only if `Nestsweep.exe` is back and `.old` is gone. `recover` clears it only for the previous version at the main path, or for a self-checked build. `rollback` clears it only once the previous exe is at the main path, recognised by the new exe's SHA-256 now stored in the record | `test_failed_swap_and_failed_undo_keep_the_record`, `test_rollback_never_takes_the_new_build_for_the_previous_one`, `test_finish_keeps_the_record_if_the_old_copy_cant_be_removed`, crash sweeps |
| 2 | A previous working exe is never retired before health verification | Only `Api.app_ready`, after `self_check()`, removes `.old` (`recover(healthy=True)`, `retire_legacy_old`). `install` removes nothing. If a `.old` or `.failed` is present it refuses, and says to move it to another folder | `test_install_never_retires_a_fallback`, `test_watcher_commits_after_a_valid_acknowledgement` (preflight keeps `.old`), R4-02 test |
| 3 | No destructive rollback without the exclusive lock | `rollback` requires the instance lock. If it can't get it, it moves nothing, keeps the record and returns `False` (the watcher reports `pending`). The self-restore from `.old` also needs the lock | `test_rollback_needs_the_instance_lock`, `test_starting_exe_old_directly_restores_the_name` |
| 4 | Unknown process state stays unknown | The 24-hour expiry is removed: only a verified "gone" counts. An install refuses before any change if Nestsweep can't read its own process identity | `test_unknown_watcher_stays_unknown_however_long_ago`, `test_unreadable_own_identity_refuses_before_any_change` |
| 5 | Never quarantine what can't be identified and restored | Two-part (volume, index) identities compare the object for files too, which fixes shortcuts and keeps existing records working. Move-in needs a file system with stable file IDs (NTFS/ReFS) | `QuarantineShortcutTest` (a real `.lnk` on Windows), `test_existing_two_part_records_still_work`, `test_unstable_file_ids_refuse_the_move` |
| 6 | Permanent deletion only of the exact approved object | Delete for good is limited to single files and shortcuts. On Windows the delete is set on a handle whose location and identity were checked (`safety.delete_inside`). Folders are refused | `test_shortcut_delete_for_good`, `test_open_file_blocks_delete_and_nothing_changes`, `test_folders_are_not_deleted_permanently`, shortcut delete crash sweep |
| 7 | A damaged manifest is never overwritten or treated as empty | `_load` returns empty only when no manifest exists. An unreadable or malformed one raises `QuarantineDamaged`: every change is refused and the page shows the problem. `_save` flushes to disk before replacing and keeps `manifest.json.bak` | `QuarantineManifestTest` (truncated manifest, backup, flush-before-replace ordering), the move-in and put-back crash sweeps |

### Codex round-5 blockers

| # | Blocker | Status | Change |
|---|---|---|---|
| 1 | Swap and recovery can strand the working copy | **Fixed** (failed swap, undo, interrupted recovery); early crash with no watcher **Mitigated** by a manual procedure | Record kept unless the working copy is back (invariant 1). Stray downloads from before the record are removed at the next install. A build that fails before Python can run Nestsweep's code, with the watcher gone, can't recover itself. [RECOVERY.md](RECOVERY.md) is the procedure, starting from the broken shortcut (checklist G2, G7, G8) |
| 2 | Fallback retention has unsafe paths | **Fixed** | Legacy retirement only after the self-check (invariant 2). No time-based "gone" (invariant 4). Rollback stops cleanly without the lock (invariant 3). The record is kept if cleanup fails |
| 3 | Shortcuts stuck; staged purge not bound to the object | **Fixed / Restricted** | Identity comparison fixed and compatible with existing records. Purge never makes a record irreversible: a file delete is a single handle operation, and folders aren't purged at all |
| 4 | Quarantine can lose its recovery index | **Fixed** | Fail closed on unreadable manifests, flushed writes, `.bak` kept. Record-before-move and record-after-delete ordering, crash-tested |
| 5 | The candidate can't meet the gate | **Partly fixed; maintainer action needed** | `TaskBackupTest` now reads the reviewed digest the way `find_leftovers` does. It checks that a changed task is refused and kept, and that a re-reviewed one is exported and removed. `PUBLIC_KEYS` is still empty: only the maintainer can generate the production key, so the release candidate is the next commit, the one that adds it |

Round-5 items marked partial: **R4-01** fixed (blocker 1). **R4-02** fixed (blocker 2). **R4-03**
resolved by restriction: there is no staged purge any more. **R4-04**: the location Windows reports is
now saved in the record (`where`) and shown. **R4-05**: state now checks identity, so an item that
isn't the one moved in shows as "changed" rather than "intact". Shortcuts can no longer get stuck.
**Process liveness**: the description is now accurate (invariant 4).

### Functionality restricted or removed for this release

| What | Before | v1.0.5 now | Why |
|---|---|---|---|
| Delete for good, quarantined **folders** | Offered (staged recursive delete) | **Removed.** Put back, or **Show in folder** to delete it in Explorer; then **Forget** the record | A recursive delete can't yet be bound to exactly the reviewed objects without substantial new code |
| Delete for good, quarantined files and shortcuts | Staged move, then delete by path | Single delete on a checked handle | Binds the delete to the object |
| Quarantine when its records can't be read | Treated as empty and overwritten | **All quarantine changes refused** until repaired (RECOVERY.md) | Invariant 7 |
| Quarantine on file systems without stable file IDs (FAT, exFAT) | Allowed | **Refused** (item left in place) | Invariant 5 |
| In-app update when a `Nestsweep.exe.old` / `.failed` is present | `.old` deleted by install (legacy) | **Refused** with "move it to another folder". A published 1.0.3/1.0.4 `.old` is still removed, after the self-check | Invariant 2 |
| In-app update when the watcher's state can't be read | Finished after 24 hours | **Waits** (a restart makes the state readable); RECOVERY.md | Invariant 4 |
| In-app update if Nestsweep can't read its own process identity | Proceeded | **Refused** before any change (download manually) | Invariant 4 |
| Automatic recovery from a new build that crashes before Python starts, with no watcher | Claimed (checklist G3) | **Manual** (RECOVERY.md, checklist G8) | Not reachable by code that can't run |

### Release blockers

1. `PUBLIC_KEYS` holds the production key in the exact candidate commit (maintainer: one-time keygen).
2. Codex verifies the candidate; the full Windows suite passes in a disposable VM with the complete lockfile (checklist A1).
3. Every row of RELEASE-CHECKLIST A–J passes on Windows 10 and Windows 11. That includes the real
   hard-reset matrix (G), with RECOVERY.md followed as written from a broken shortcut.
4. Repository settings (immutability, tag ruleset, 2FA) and the maintainer's provenance confirmation (NS-18).

No code-level blocker is known after this round. That is a claim for Codex and the Windows gates
to test, not a result.

### Acceptable documented limitations

- **Two-rename instant.** A power cut between the two renames breaks the shortcut until RECOVERY.md
  row 1 is followed. Accepted only once G2 shows a standard user can follow it.
- **Early crash with no watcher.** A new build that crashes before Python starts, after the
  watcher has died, needs RECOVERY.md row 2.
- **One unfinished update per Windows user.** It blocks in-app updates from other copies until it
  is resolved, and the message names the install. An unreadable watcher waits until a restart.
- **Unexplained `.old` / `.failed`.** These block in-app updates until the user moves them to
  another folder. The message says so and never suggests deleting them.
- **Registry.** Empty registry keys remain after Cleanup, and there is a per-value compare/delete
  window.
- **Conservative refusals.** Ambiguous tasks, unconfirmed Store removal, and "changed" or
  "unverifiable" quarantine items are left alone.
- **Uninstaller registry leftovers.** Keys are exported and then deleted, with a small gap
  between the export and the delete.
- **Durability of renames.** Executable renames aren't write-through (CPython's `os.replace`).
  Their durability across power loss is what G establishes, for the configurations tested.
- **Deferred earlier, unchanged.** The NS-02 broker, the NS-06 SCM APIs and the NS-13 post-check.

### Future hardening (not prerequisites)

A separate launcher (closes the two-rename instant); per-install update records; handle-based
recursive delete, to bring back folder purge; Authenticode signing; snapshot-bound uninstaller
registry removal.

### Test evidence for this round

- **Linux (this environment):** 255 tests run, 13 skipped. The failing set is identical to the
  round-4 baseline: 11 tests that need real Windows (Codex's Windows runs of `f009201` and
  `126f10e` had no failures).
- **Interruption sweeps:**
  - updates: 7 crash points on the success path and 9 on the failure path, plus runs with an
    unhealthy new build; a missing `Nestsweep.exe` after a crash is repaired the way RECOVERY.md
    says;
  - quarantine: 2 move-in, 3 put-back and 3 shortcut-delete points (a first move-in has no previous manifest to back up).
- **Negative controls:** each Codex-reproduced defect was reintroduced on a scratch copy, and the
  suite caught every one:
  - failed swap+undo clearing the record;
  - install retiring a legacy `.old`;
  - rollback ignoring a lock failure;
  - unknown treated as gone;
  - the shortcut 2-vs-4 identity mismatch;
  - a damaged manifest read as empty;
  - an unflushed manifest;
  - folder purge re-enabled.
- **On Windows:**
  - the quarantine sweeps count the native handle rename (`SetFileInformationByHandle`) and the
    handle delete;
  - the shortcut tests create a real `.lnk`;
  - a held handle without delete sharing is tested for real.

  These still need Codex's run.
- **Not established by these tests:** power-loss behaviour of NTFS, SQLite or the renames;
  packaged-exe restart; real lock contention. Those are checklist C, F and G.

## Round 7: the four remaining blockers (response to the review of `98f859b`)

Codex ran `98f859b` on Windows x64 (build 26300, `GITHUB_ACTIONS=1`). Of 255 tests, 250 ran: 243
passed, 7 were skipped because the host couldn't create links, and 0 failed. A separate probe with
a real Windows mutex confirmed that rollback refuses without the lock. Its four remaining blockers
were each confirmed against the code. This round fixes only those blockers and the checklist and
recovery corrections, and adds no features. Folder purge stays removed.

The related operations now share their validators, so they can't disagree about what a safe target is:

| Question | One function | Used by |
|---|---|---|
| Is the previous exe back at the main path? | `updater._previous_in_place`: the file there hashes to the previous exe's SHA-256, recorded before the swap | install (failed swap), `recover` (previous version running), self-restore from `.old`, `rollback` |
| May this `.failed` be removed? | `updater._retire_failed`: only if a rollback recorded its path and hash before moving it | the self-checked start; `_finish` no longer removes `.failed` at all |
| Can this area's records be trusted? | `quarantine._load_area` / `_load` | listing, move-in, put back, delete, forget, show |
| Where must this record's item be? | `quarantine._slot_path`, built from root, id and original name, never the record's `stored` text | `_checked_stored` (state, put back, delete), `_show_target` |
| Is this original location safe to put back into? | `quarantine._check_destination` | put back **and now move-in**, before anything moves |
| What may Show in folder open? | `quarantine._show_target` | the `showable` flag **and** `location()` |

| # | Blocker | Status | Change |
|---|---|---|---|
| 1 | Update recovery cleared a live transaction on indirect evidence; healthy start deleted an unexplained `.failed` | **Fixed** | Install records `from_sha256`, and refuses if its own file can't be read. Every "previous version is back" decision requires `_previous_in_place`; a running version is never proof of what is on disk. A record without the hash is kept. `.failed` is removed only with provenance recorded before the fallback rename; any other `.failed` is preserved, and **Update now** asks for it to be moved. Refusal messages name the folder |
| 2 | A missing manifest with a backup or items looked like an empty quarantine; a sharing denial on the user's own manifest gave an empty list | **Fixed** | A missing manifest next to a `.bak` or a non-empty item folder is a recovery state (`QuarantineDamaged`): nothing is written, and the backup is untouched. Any read failure in the user's own area is reported; the machine area is skipped only when not elevated. The message mentions a backup only if one exists. Records are read before a new item folder is created |
| 3 | Move-in accepted what put back would refuse; ReFS accepted | **Fixed** | Move-in runs `_check_destination` (the put-back policy) on the original before anything moves. Quarantine requires NTFS (`safety.ntfs_volume`, from `GetVolumeInformationW`). Existing two-part NTFS records keep working |
| 4 | Show in folder could open an unrelated path, ran a bare `explorer.exe`, and invited ACL changes in the machine area | **Fixed / Restricted** | Personal area only; only the record's own slot item (or a staged folder) through plain folders; Explorer started by absolute path from `GetSystemWindowsDirectoryW`. The machine area has no Explorer access: only Put back. RECOVERY.md uses an administrator Command Prompt there, never Explorer |

**Checklist corrections (all of Codex's list).**
- The test feed is a public fork that builds with its own `build.yml`, so test builds carry real
  attestations. A separate copy of `release_sign.py` names the fork, and the test key signs.
- Immutability stays off in the fork, so each broken `1.0.6` can be deleted and re-served; a
  snapshot resets only the client.
- B4: a changed exe with a valid manifest is refused **at install**.
- C3 needs a verified newer offer first.
- G6 forces the fallback rename directly.
- H4 and H7 check that the machine area's ACL is unchanged. H7 covers truncated, missing (with
  backup), missing (items only) and locked manifests in both areas.
- A1 requires a second run where link tests can't be skipped.

**Recovery instructions.**
- Find the folder from the refusal message.
- Restore with the failed build renamed to `Nestsweep-broken.exe`, not `.failed`.
- If a restart still leaves the watcher unreadable, the guide says it won't sort itself out and to
  report it.
- Quarantine records: **copy** the backup into place, keeping both files. What to do without a
  backup. A separate administrator-Command-Prompt route for the protected machine area.

**Not changed (out of scope):** the quarantine size total still includes missing or changed items.
Codex rated this a display clarity issue, not a blocker.

**Restricted or removed in this round:**
- Show in folder for the machine-wide quarantine (Put back only).
- Quarantine on ReFS.
- In-app update when Nestsweep can't read its own exe, or when a `.failed` without recorded
  provenance is present.

**Release blockers after this round:** the same procedural gates as round 6. Codex verifies this
commit; the full Windows suite passes in a disposable VM, including the elevated link run;
RELEASE-CHECKLIST A–J passes on Windows 10 and 11; then the production key is provisioned in the
exact candidate. No code-level blocker is known. That is a claim for verification, not a result.

**Test evidence.**
- **Linux:** 274 tests run, 15 skipped. The failing set is identical to the earlier baseline:
  11 tests that need real Windows.
- **New tests:**
  - `PositiveProofTest`: 7 cases, 4 of them a reproduction paired with its negative control;
  - `QuarantineRound7Test`: 12 cases, 2 of them Windows-only.
- **Negative controls:** each of the ten round-7 defects was reintroduced on a scratch copy, and
  the suite caught every one:
  - the running version taken as proof;
  - rollback without the hash;
  - an unexplained `.failed` deleted;
  - a missing manifest read as empty;
  - an own-area read error hidden;
  - no put-back policy at intake;
  - ReFS accepted;
  - Show following the record's text;
  - the machine area showable;
  - a bare `explorer.exe`.
- **Not established here:** the Windows-only tests (real volume type, the real Explorer path),
  native link refusal, and everything in the packaged VM checklist.

## Round 8: three narrow gaps (response to the review of `8011190`)

Codex's Windows run of `8011190` (x64 build 26300, standard user, `GITHUB_ACTIONS=1`): of 274
tests, 269 ran, 261 passed, 8 skipped (link privilege) and 0 failed. All of round 7's
reproductions now pass. The three remaining findings were confirmed against the code and fixed
within the existing design, reusing the existing validators. Nothing was added or brought back.

| # | Finding | Status | Change |
|---|---|---|---|
| 1 | Rollback moved an unverified `.old` over `Nestsweep.exe` before checking its hash; healthy completion removed a mismatched `.old` | **Fixed** | `_old_is_previous` (the SHA-256 check that self-restore already used, now one function) runs before rollback stops a process or renames anything. With `.old` gone, rollback needs `_previous_in_place` first. Otherwise it touches nothing and keeps the record; the watcher reports `pending`. `_finish` removes `.old` only if it is verifiably the previous exe; an unidentified `.old` stays, and the next update asks for it to be moved |
| 2 | A parseable but structurally invalid manifest looked empty and could replace the backup | **Fixed** | `_parse` validates every record: a valid id, `original` and `stored` locations, a known kind, a well-formed identity if one is present, no unknown state, and no duplicate ids. Any failure is a recovery state. `_save` runs the same `_parse` on the existing manifest before copying it over `.bak`, so an invalid file never replaces the backup. Legacy records without an identity are still accepted and shown as unverifiable |
| 3 | Show in folder's plain-folder check stopped at the quarantine root | **Fixed** | The plain-path rule from `_check_destination` is now `_plain_path`, applied by intake, put back **and** `_show_target`, to the whole resolved path including everything above the root. The machine-area refusal and the absolute Explorer path are unchanged |

**Checklist.** A1 now has two runs. In the standard-user run, the link and junction tests (listed
by name) may skip, and only for link privilege. In the elevated or Developer Mode run, all of them
must pass. Every other named test may skip in neither run. H7 no longer expects a restored listing
when both manifest copies are gone; instead it requires visible refusal, intact items and the
documented manual route. The locked case requires the listing to come back after the handle is
released. A valid-JSON/invalid-record case is added.

**Test evidence.**
- **Linux:** 284 tests run, 15 skipped. The failing set is identical to the earlier baseline:
  11 tests that need real Windows.
- **New tests:**
  - `Round8OldVerificationTest`: 4 cases. Two reproduce Codex's fixtures with their negative
    controls; one covers the watcher stopping nothing; one covers a record with no previous hash.
  - `QuarantineRound8Test`: 6 cases. They cover the `[{}]` reproduction and each malformed field,
    with a well-formed control. Legacy records without an identity are a control too. An invalid
    primary is never copied over the backup. A link above the root is refused, with a plain-path
    control (link creation may skip on Windows without privilege). The plain-path rule is shown to
    be shared by intake, show and put back.
- **Negative controls:** each of the six round-8 defects was reintroduced on a scratch copy, and
  the suite caught every one:
  - rollback acting before verifying `.old`;
  - finishing removing an unidentified `.old`;
  - records not validated;
  - an invalid primary copied over the backup;
  - a malformed identity accepted;
  - Show without the full-chain check.

**Release path from here:** packaged VM acceptance with both Windows logs (A1), then the production
key in a new exact candidate. Neither is part of this commit.

## Round 9: two reproduced gaps (response to the review of `daefc47`)

Codex's Windows run of `daefc47` (x64 build 26300, standard user, `GITHUB_ACTIONS=1`): of 284
tests, 279 ran, 270 passed, 9 skipped (link privilege) and 0 failed. All four round-8 retests
passed, including Show through a real junction above the root. Both new findings were confirmed
against the code. Each was fixed at the rule rather than for the reported example, within the
existing design.

| # | Finding | Status | Change |
|---|---|---|---|
| 1 | Rollback checked `.old` before waiting for the new copy to stop and for the lock, then renamed it without checking again | **Fixed** | The initial check stays. `_old_is_previous` runs again under the lock, immediately before the replacement. On the compensating path it runs before the new exe is moved aside, and again right before `.old` goes in. If that last check fails, the move-aside is undone. Any failure leaves both executables and the record in place |
| 2 | An original ending in a dot segment made `_slot_path` name the quarantine root, which Show then selected | **Fixed at the rule** | `safety.valid_name` is one Windows file-name rule. It rejects empty, `.`, `..`, separators, colons (drives and streams), wildcard and control characters, trailing dots or spaces, device names (CON, NUL, COM1–9, LPT1–9, CONIN$, …, with or without an extension) and names over 255 characters. `safety.leaf` extracts the last component the same way for Windows and POSIX paths. The rule is applied by record parsing (`_record_problem`), intake (`move_in` refuses an item whose name fails it), and slot construction (`_slot_path`). `_in_its_slot` then requires the normalised target to be exactly the item inside its own numbered slot, directly inside the root, or exactly the legacy staging folder. `_checked_stored` (state, put back, delete) and `_show_target` (Show) both apply it |

**Residual, documented.** Verification and the following rename are separate system calls.
Something running as the same user could, in principle, rewrite `.old` in the instant between
them. The window is now as short as two adjacent calls, under the lock. Closing it entirely would
need a handle-based replace, which is beyond this release's scope.

**Checklist.** A1's never-skipped list adds the two new test classes. It also names the one
Windows skip that is there by design. Nothing else changed.

**Test evidence.**
- **Linux:** 291 tests run, 15 skipped. The failing set is identical to the earlier baseline:
  11 tests that need real Windows.
- **New tests:**
  - `Round9RecheckTest`: 3 cases. They cover `.old` changed during the lock wait (with a control),
    `.old` changed after the move-aside (undo verified), and the compensating-path control.
  - `QuarantineRound9Test`: 4 cases.
    - The name-rule table: 26 rejected names and 11 accepted ones.
    - Records ending in `..`, `.`, `CON` and `trail.` (the reproduction, with a control).
    - Exact-child enforcement, even when the record's identity matches what a sneaky path
      resolves to, plus the legacy staging control.
    - Intake refusing ambiguous names, with a control. This one is skipped on Windows, which
      won't create those names.
- **Negative controls:** seven round-9 defects were reintroduced on a scratch copy, one at a time.
  The suite catches six of them:
  - no recheck after the lock;
  - a compensating path without recheck and undo;
  - device names accepted;
  - Show without the exact-child check;
  - operations without the exact-child check (caught once the test was sharpened so that identity
    can't mask it);
  - intake accepting ambiguous names.

  The seventh, removing the explicit `.`/`..` test, changes nothing: the trailing-dot rule already
  rejects both names.

**Release path:** packaged VM acceptance, starting with A1's two Windows runs, then the production
key in a new exact candidate.
