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

Statuses reflect both rounds. Round 1 overstated three items (NS-09, NS-11, NS-13); the re-audit
was right, and they are corrected below. See "Round 2" for the re-audit's findings.

| ID | Finding (short) | Audit | Status after round 2 | Main changes |
|---|---|---|---|---|
| NS-01 | Updater accepts unsigned executables | Critical | **Fixed** in code; key provisioning and the one unsigned 1.0.4→1.0.5 hop **Need verification** | Ed25519 manifest; replay floor; redirects checked first; mandatory signing provenance (NEW-10) |
| NS-02 | One elevation grants admin to the whole app | High | **Mitigated**; broker **Deferred** | No per-user/Store uninstall, and no self-update, while elevated; protected winget path; one instance per session |
| NS-03 | Recommended Cleanup can delete working files | High | **Fixed** | Approved plan, identity re-checked on a handle that shuts out writers; registry fingerprints (NEW-08) |
| NS-04 | Recycle Bin emptied by bulk selection | High | **Fixed** (bulk path); separate action **Mitigated** (NEW-09) | Separate operation; refuses if count or size changed; wording no longer promises exact contents |
| NS-05 | Leftover deletion trusts inferred ownership | High | **Fixed** (files, shortcuts, tasks); **Mitigated** (registry, services) | Only the program's own registered Program Files folder can be pre-ticked (recoverable from quarantine); everything found by name is opt-in; moved through a handle to the reviewed object; tasks compared on their whole exported definition |
| NS-06 | Sleep/Startup lose recovery state or misreport | High | **Fixed**; SCM APIs **Deferred** | Records before every change (Startup too); unreadable service never "restored"; start verified as running |
| NS-07 | Driver approval narrower than the WUA package | High | **Mitigated + Restricted**; compatible IDs **Need verification** | Allowlist; exact revision; every instance listed (NEW-06); re-checked after backups |
| NS-08 | Driver Restore can force onto several devices | High | **Restricted + Mitigated** | Fresh enumeration: target must be connected, no other device sharing its hardware ID |
| NS-09 | Privileged recovery trusts weak state | High | **Fixed** (round 1 and 2 claims were inaccurate; see round 3) | Per-area trust checks; every archive and side record used by a restore must itself be admin-only; quarantine checks its own trust; own folder never hidden, unreadable owner refused |
| NS-10 | No crash-safe commit or rollback for self-update | High | **Mitigated** | Transaction before swap; lock and transaction handed to the new process; only the watcher commits; stale records finished by a healthy restart; rollback on launch failure |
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

### NS-10: Self-update has no crash-safe commit or automatic rollback — Mitigated

**Change.** The new download is fsynced before the swap. The previous copy (`Nestsweep.exe.old`) is
kept until the new version calls `app_ready`, which the UI sends only after loading its rules and
overview, not at the first bridge call. The old process stays alive with its window closed
(`watch_new_version`): if the new version doesn't report healthy within 3 minutes, or exits first,
it moves the new exe to `.failed`, puts the old one back, relaunches it, and the app shows that the
update didn't start. A single-instance lock stops two copies updating at once.

**Remaining.** A power cut in the instant between the two renames leaves `Nestsweep.exe.old` but no
`Nestsweep.exe`; renaming it back by hand restores the app. Closing this window entirely needs a
separate launcher, which is the rewrite this release avoids.

**Tests.** `HealthAndRollbackTest`, `UpdateSourceTest.test_old_copy_is_removed_only_once_the_ui_has_fully_loaded`.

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
