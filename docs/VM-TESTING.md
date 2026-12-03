# Windows VM testing for v1.0.5

> The release gate is [RELEASE-CHECKLIST.md](RELEASE-CHECKLIST.md). It requires sections 1–6, 8 and 9 below
> (and the required-update items of 7b); its sections C–H replace the self-update items of 7 and 7b.

Unit tests and CI cover the logic. These checks need real Windows, real devices or real UI. Run
them in disposable VMs (snapshot first, revert after each section). Record pass/fail and any notes
in the table at the end.

**Machines:** Windows 10 22H2 and Windows 11 24H2 or later, each with a standard account and an
administrator account. One VM should have a second administrator account (for over-the-shoulder
UAC). Install a few throwaway programs (a per-user app such as one installed to
`%LOCALAPPDATA%\Programs`, an all-users MSI, a Store app) and some test files.

## 0. Test suite on real Windows (release gate)
- `py -3.11 -m pip install --require-hashes --no-deps -r requirements-bootstrap.lock`, then
  `py -3.11 -m pip install --require-hashes --no-build-isolation -r requirements-build.lock`, then
  `py -3.11 -m unittest discover -s tests -v`. Every test passes or skips for a stated reason.
  The quarantine tests exercise the native rename (move, restore, collision, purge).

## 1. Elevation and accounts (NS-02)
- Start normally, then **Restart as administrator**: only one window remains, nothing errors.
- Signed in as the standard user, elevate with the *other* administrator's password: the "Running
  as a different account" warning appears.
- Elevated, try to uninstall a per-user app and a Store app: refused before any uninstaller opens.

## 2. Cleanup (NS-03, NS-04, NS-15, NS-16)
- Set `TEMP`/`TMP` to `Documents\Project\Temp` holding files older than 48 h: Recommended → Clean
  leaves them alone (the temp rule doesn't run). Repeat with `TEMP=C:\Temp`.
- Analyze, then before confirming: modify one listed file, replace another, and create a new file
  in a listed folder. Clean: those three survive and the toast reports "changed since the analysis".
- Analyze, wait 16 minutes, Clean: "preview has expired", nothing deleted.
- Recycle Bin: put 3 files in it, open **Empty Recycle Bin…**, then delete one more file before
  confirming: refused ("changed since you looked"). Re-open and confirm: emptied, count matches.
- Keyboard: open each confirmation (Clean, Empty Recycle Bin, leftover removal) and press Enter
  twice: nothing happens except Cancel. Tab never leaves the dialog; focus returns afterwards.
- Run with the clipboard held open by another app: the clipboard rule reports an error.

## 3. Uninstaller and quarantine (NS-05, NS-14)
- Uninstall a program whose folder in Program Files contains an extra user file: only the install
  folder is pre-ticked; after removal it appears under "Removed leftovers"; **Put back** restores
  it intact; **Delete for good** removes it.
- Cancel a vendor uninstaller; make one fail (non-zero exit); use one needing a restart (3010):
  no leftovers offered in each case.
- A program installed on a second drive (D:): its folder is left in place with a message.
- Swap a reviewed leftover folder for a different folder of the same name before confirming:
  refused.
- Quarantine a program folder that contains a junction, then back up and restore a driver: both
  still work, and nothing under `%ProgramData%\Nestsweep` is moved aside.
- Edit the quarantine manifest so one entry points at another entry's slot, or at a path outside
  its scope: Put back / Delete for good refuse.
- Uninstaller that hands off to a differently named detached worker (e.g. a self-copy in %TEMP%):
  leftovers aren't offered until it has exited.

## 4. Sleep and Startup (NS-06, NS-16)
- Put a program with a running service to sleep, then hard-power-off the VM mid-way (use a
  program with several parts). After boot, **Wake all** restores every part.
- Make a service fail to start (point its ImagePath at a missing exe after sleeping it): Wake
  reports it as not restored and the program stays asleep; fix it, Wake again succeeds.
- Startup: switching off a service or task asks first; an audio or accessibility helper asks with
  the stronger warning.

## 5. App updates (NS-13, NS-02)
- Elevated: app updates use the packaged winget (check with Process Explorer: path under
  `C:\Program Files\WindowsApps`) and install.
- Non-English display language (e.g. German): "couldn't be read on this Windows display language",
  never "no updates".
- Publish a newer version of a test package between scan and update (or edit the scan result):
  the reviewed version is installed, not the newer one.

## 6. Drivers (NS-07, NS-08, NS-09)
- Two identical USB audio adapters on different driver packages: the update dialog lists both;
  unplug one between scan and install: skipped ("devices changed").
- Device on a built-in driver with System Restore turned off: not updated, with the reason.
- **Compatible-ID check:** find a package that matches one device by hardware ID and another only
  by compatible ID. Record which devices WUA actually updates. If it touches the second device,
  NS-07 needs the further restriction noted in REMEDIATION.md.
- Restore with two identical devices present: refused, pointing to Device Manager.
- Restore a chosen (not newest) backup: the installed version is read back and matches.
- Grant `Users` write access to `%ProgramData%\Nestsweep`: restore is refused; the next backup
  moves the folder aside as `.untrusted-…` and recreates it.

## 7. Self-update (NS-01, NS-10, NS-12)
Use a test key and a private fork, or temporarily point `REPO` at a test repository.
- 1.0.4 → 1.0.5 migration via the old updater works; 1.0.5 removes `.old` only after its window
  has loaded its data.
- Signed newer release installs; tampered exe, tampered manifest, a manifest signed by another key,
  and an unsigned release are all ignored or refused.
- Serve an older signed release after a newer one was seen: ignored.
- A new version that crashes on startup: within 3 minutes the previous version is back, with the
  "didn't start" message. A new version that hangs before loading: same. (Round 5: the full,
  finite list of update and quarantine checks is [RELEASE-CHECKLIST.md](RELEASE-CHECKLIST.md),
  sections C–H.)
- Required update + disconnect the network + restart: changes stay locked; scans and Wake work.
- Kill the process between the two renames (debugger breakpoint in `swap`): `Nestsweep.exe.old`
  remains; starting it renames itself back to `Nestsweep.exe` (shortcuts are broken until then).
- Two windows can't run at once (second launch shows "already open").

## 7b. Round 2 update checks (migration blocker, NEW-02, NEW-03, NEW-07)
- **Exact packaged migration:** install the real v1.0.4 release exe, publish a signed 1.0.5 to a
  test repo, update in-app. With Process Explorer, confirm the 1.0.5 process restarts once and runs
  from its *own* `_MEI…` folder (not 1.0.4's), shows the 1.0.5 UI, and `Nestsweep.exe.old` is
  removed only after the window has loaded. Repeat from 1.0.2 and 1.0.3.
- Make the health file unwritable (deny write on `%LOCALAPPDATA%\Nestsweep\update-health.json`):
  `.old` is kept; after 3 minutes the previous version is put back.
- Make the new exe fail to launch (antivirus block / rename it away right after the swap): the
  previous version is restored immediately and an error is shown.
- Ship a test build with `rules.ini` missing from the bundle (and one with an empty rules file):
  the app reports it didn't start properly, sends no acknowledgement, and the previous version is
  put back.
- While the old copy is waiting, double-click Nestsweep.exe yourself: the second copy says
  "already open" (the lock was handed to the new copy) and acknowledges nothing.
- Kill the old (watching) process right after the new version starts: `.old` stays; at the next
  start of the new version (healthy, watcher gone) it is removed.
- Make Windows refuse the uninstaller's job (run Nestsweep inside a job that forbids nesting, e.g.
  under some remote-management tools): leftovers aren't offered.
- Elevated (also with another admin's credentials): **Update now** is disabled with "open
  Nestsweep normally"; required-update lock still applies.
- Start offline with a known required update, reconnect, press **Check again**: the update
  installs without restarting the app.
- Open a cleanup confirmation and let the update prompt arrive (slow network): the second dialog
  waits; Tab and Escape affect only the open one.

## 8. Accessibility (NS-16)
- Narrator: every dialog announces its title; buttons are reachable and announced.
- 200 % display scaling: dialogs and the quarantine list fit and scroll.

## 9. Release pipeline (NS-11, NS-18, NS-19)
- Push a test tag in a fork: a draft release is created. Re-run the workflow for the same tag
  (draft still unpublished): it fails with "already exists" and uploads nothing. Publish, re-run:
  same refusal, release unchanged.
- Publish only once CI is green and `Nestsweep.release.json` is attached; with immutability on,
  check the published release lists exactly `Nestsweep.exe`, `Nestsweep.exe.sha256` and
  `Nestsweep.release.json`.
- `gh attestation verify Nestsweep.exe -R <repo>` succeeds for the CI exe.
- Settings > Licenses shows every bundled package's license text.
- Break the PyInstaller step locally with an old `dist\Nestsweep.exe` present: `build.ps1` fails
  and prints no checksum.

## Results

| Section | Win 10 | Win 11 | Notes |
|---|---|---|---|
| 1 Elevation | | | |
| 2 Cleanup | | | |
| 3 Uninstaller | | | |
| 4 Sleep/Startup | | | |
| 5 App updates | | | |
| 6 Drivers | | | |
| 7 Self-update | | | |
| 8 Accessibility | | | |
| 9 Pipeline | | | |
