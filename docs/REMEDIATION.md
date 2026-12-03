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

| ID | Finding (short) | Audit | Status | Main changes |
|---|---|---|---|---|
| NS-01 | Updater accepts unsigned executables | Critical | **Fixed**; key setup needed before release | Ed25519-signed release manifest (version, tag, channel, SHA-256, size, minimum safe version); persistent replay/downgrade floor; every redirect checked first |
| NS-02 | One elevation grants admin to the whole app | High | **Mitigated**; broker **Deferred** | No per-user or Store uninstall while elevated; elevated winget runs only from its protected package folder; other-account elevation warned; one instance |
| NS-03 | Recommended Cleanup can delete working files | High | **Fixed** | Clean deletes only the approved, identified plan (no rescan); per-file identity check right before delete; %TEMP% rule only on Windows' own temp; personal folders refused; real folders shown |
| NS-04 | Recycle Bin emptied by bulk selection | High | **Fixed** | No longer a rule; separate operation and dialog; empties only the count and size shown; HRESULT checked |
| NS-05 | Leftover deletion trusts inferred ownership | High | **Fixed** (files); **Mitigated** (registry, services, tasks) | Only the registered install folder is pre-ticked; everything re-checked before removal; folders and shortcuts quarantined with one-click restore |
| NS-06 | Sleep/Startup lose recovery state or misreport | High | **Fixed**; SCM APIs **Deferred** | Recovery record committed (synchronous=FULL) before any change; live state captured; service start verified; records closed only after success; one change at a time |
| NS-07 | Driver approval/backup narrower than the WUA package | High | **Mitigated + Restricted**; **Needs verification** | Class allowlist; unknown dates refused; exact revision installed; all affected devices listed, re-enumerated live and backed up; built-in drivers need a verified restore point |
| NS-08 | Driver Restore can force onto several devices | High | **Restricted + Mitigated** | Restore refused when another device shares the hardware ID; user picks the backup; exactly one matching INF; installed version read back |
| NS-09 | Privileged recovery trusts weak state | High | **Fixed** | Effective permissions of `%ProgramData%\Nestsweep` checked before every backup, restore and quarantine; second digest in the admin-only folder; staging moved off `%TEMP%` |
| NS-10 | No crash-safe commit or rollback for self-update | High | **Mitigated** | Old copy kept until the new version fully starts; old process waits and rolls back automatically; one instance; fsync before swap |
| NS-11 | CI can replace published binaries | High | **Fixed** in CI; repo settings needed; SBOM **Deferred** | Tag builds only create/update a *draft*; published releases are never touched; no re-attach trigger; hash-pinned inputs; build-provenance attestation; manifest signed off-CI against the CI digest |
| NS-12 | Mandatory update is UI-only and fails open | Medium | **Fixed** | Enforced in the backend; first change waits for the check; known requirement persists offline and after failed installs; read-only and undo stay available |
| NS-13 | WinGet installs a different version than reviewed | Medium | **Fixed**; post-install check **Deferred** | `--version` and `--source` pinned; untranslatable output and failed scans reported, never shown as "no updates" |
| NS-14 | Failed/running uninstaller can trigger leftover cleanup | Medium | **Fixed** | Leftovers only after exit code 0, no helper still running and a registration confirmed absent (unreadable counts as present); fresh program list per uninstall |
| NS-15 | Failed operations shown as successful | Medium | **Fixed** | Every action checks its result; WUA reports per-update download/install codes; driver scan problems shown; red toast when nothing installed; optional/browse-only patches excluded |
| NS-16 | Keyboard/confirmation behavior invites accidents | Medium | **Fixed**; **Needs verification** (Narrator, high DPI) | Dialogs open on Cancel, trap and restore focus, are labelled; services, tasks and sensitive helpers need confirmation to switch off; under a required update only undo can switch items on |
| NS-17 | v1.0.0 Drivers scan crashes | Medium | **Fixed** (since 1.0.1); outreach needed | Regression test kept; v1.0.0/1.0.1 have no updater, so their users must be told to re-download |
| NS-18 | Provenance and binary notices incomplete | Medium | **Fixed** (notices); **Needs verification** (provenance) | Full license texts generated from the build environment, bundled and shown in the app; `docs/PROVENANCE.md` register for the maintainer to complete |
| NS-19 | Local build can checksum a stale exe | Low | **Fixed** | Every step's exit code checked; `dist\` emptied first; exe must be newer than the build start and carry the source version before any checksum |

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
