<p align="center"><img src="assets/nestsweep-icon-1024.png" width="120" alt=""></p>

# Nestsweep

Free, open-source PC care for Windows. Clear junk files, uninstall programs along with what they
leave behind, put idle background apps to sleep, choose what starts with Windows, and keep apps
and drivers up to date.

## Download

Get `Nestsweep.exe` from the [latest release](https://github.com/afkbirdgames/nestsweep/releases/latest)
and run it. There's no installer and no account. Each release carries `Nestsweep.release.json`, a
manifest signed with the project's release key (fingerprint: *published here with the first
signed release*), naming the exe's exact SHA-256 and size. To check a download by hand:
`python tools/release_sign.py verify --manifest Nestsweep.release.json --exe Nestsweep.exe`.

Nestsweep keeps itself up to date. At startup it asks GitHub for the latest release; that request
is the only thing it sends, and it contains nothing about your PC. An update is only installed if
its manifest carries the release signature and the exe matches it exactly, so someone who got
into the GitHub account or the build pipeline still couldn't push a program to your PC. Older
releases can't be passed off as new ones.

When a release is marked as a required safety update, changes stay locked until you install it,
even offline and even if an install attempt fails. Scans and undo keep working: waking sleeping
programs, switching back on what Nestsweep switched off, restoring driver backups and putting
removed leftovers back. If the update can't install, the app links to the download page. The
previous version is kept until the new one has fully started, and put back automatically if it
doesn't. Nestsweep updates itself only when it isn't running as administrator.

Needs Windows 10 (1809 or later) or Windows 11 with the Microsoft Edge WebView2 Runtime, which
Windows 11 and current Windows 10 already include.

Nestsweep starts with your normal rights. Choose **Restart as administrator** in the app for the
tools that change machine-wide settings: Sleep mode, drivers, Windows patches, and programs
installed for all users.

## What it does

| Section | What it does |
|---|---|
| Overview | Free space, what's been cleared, and one button to check everything below |
| Cleanup | Clears temp files, caches, logs and privacy traces using the rules in `nestsweep/rules.ini`. Analyze first, then clean |
| Uninstaller | Runs a program's own uninstaller, then lists leftover folders, registry keys, services, tasks and shortcuts for you to confirm |
| Sleep mode | Turns off a program's services, scheduled tasks and startup entries and records how to turn them back on |
| Startup | Switches startup apps, scheduled tasks, services and right-click menu entries on and off (nothing is deleted) |
| App updates | Newer app versions through **winget**, plus missing patches from Windows Update |
| Drivers | Newer drivers from Windows Update, with a restore point and a backup first |

## Safety

Nestsweep is built to leave something behind rather than delete the wrong thing.

- **Updates are verified.** Only this repository's own release downloads are accepted, every
  redirect is checked before it's followed, the release manifest must carry the project's Ed25519
  signature, and the exe must match the signed hash and size. The previous version is kept until
  the new one has fully started.
- **One change at a time.** Only one copy of Nestsweep runs at once, and a second change waits
  for the first to finish.
- **Everything is recorded.** Changes go into a journal at `%LOCALAPPDATA%\Nestsweep\state.db`.
  Registry keys, and the settings of leftover services and scheduled tasks, are exported to
  `%LOCALAPPDATA%\Nestsweep\backups` before they're deleted, and anything that can't be exported
  is left alone.
- **Cleanup**
  - It never follows junctions or symbolic links.
  - It skips a rule if that rule's path uses an environment variable that isn't set.
  - It won't empty drive roots, Windows, Program Files, user profiles, AppData roots or your
    personal folders.
  - It deletes each item through a handle and checks where that handle really points first, so
    a folder swapped for a junction mid-clean can't redirect a delete (important when running as
    administrator over shared folders like `C:\Windows\Temp`).
  - It never empties a profile folder, even one called `TEMP` (Windows' temporary profile), or
    anything inside personal folders, even a `%TEMP%` redirected there. The temp-files rule only
    runs on Windows' own temp folder; a custom `TEMP` is left alone.
  - Clean deletes only what the last analysis listed and you approved. Each file is checked to be
    the very same, unchanged file right before it's deleted; anything changed or created since is
    left alone. The confirmation shows the real folders involved.
  - Temp files created or changed in the last 48 hours are left alone.
  - Registry rules delete only the approved values that are still unchanged. Registry keys
    themselves are never deleted, not even emptied ones: Windows can't delete a key "only if it
    is still empty", so a setting written in between could be lost.
  - Emptying the Recycle Bin is never part of a cleanup. It has its own button and confirmation,
    and only empties exactly what you were shown.
- **Dialogs** open with the focus on Cancel, so pressing Enter by habit never confirms a change.
- **Uninstaller**
  - It only looks for leftovers when the vendor uninstaller reported success and the program
    really is gone. If you cancel it, it fails, it's still running or it needs a restart, nothing
    is swept.
  - Programs installed just for your account (and Store apps) are never uninstalled while
    Nestsweep runs as administrator.
  - It ignores install folders that are relative, on a network share, too broad or shared with
    another program, anything inside Windows, and Microsoft services and tasks.
  - Only the program's own registered install folder can come pre-ticked, and only when it's
    inside Program Files, never in Documents, Desktop or a folder like `D:\Games`, and not when
    it's named after the publisher (`C:\Program Files\Acme`) or another program from the same
    publisher doesn't say where it lives. Everything found by name is unticked.
  - Every item is checked again right before removal (same folder, same service program, same
    task program).
  - Leftover folders and shortcuts are moved to Nestsweep's **quarantine** on the same drive, not
    deleted, and can be put back from the Uninstaller page. Something that can't be moved there
    is left in place. A quarantined shortcut can be deleted for good. A quarantined folder can't
    be deleted from Nestsweep in this version (use **Show in folder** and delete it in Explorer).
    If the quarantine's records ever can't be read, nothing is moved until they are fixed.
- **Sleep mode and Startup** never touch Microsoft, svchost, Windows-folder or protected
  (anti-malware) services, or tasks under `\Microsoft\`. Security software (anything Windows
  Security Center reports, plus antivirus, firewall, VPN and backup tools), audio and touchpad
  helpers are never offered for sleep. Startup entries are switched off, never deleted.
- **Drivers**
  - Only display, sound/video, camera, printer and monitor drivers are updated here. Everything
    else (storage, chipset, firmware, network, USB, Bluetooth, keyboards, mice, unknown classes)
    is left to Windows Update and the PC maker, because a bad one can stop Windows from starting
    or leave the PC without input or internet.
  - Only drivers with a known date newer than the installed one are offered; nothing is
    pre-selected.
  - One driver package can install on several devices. Every device it matches is listed before
    you approve, checked again right before installing, and must be eligible and backed up; the
    exact package revision you saw is the one installed.
  - A System Restore point is created and confirmed first. Without one (you can choose to
    continue), only devices whose own driver was exported first are updated.
  - Backups are kept in `%ProgramData%\Nestsweep\DriverBackups`, whose permissions are checked to
    be administrators-only before every backup and restore, and checked against their recorded
    SHA-256 before they're restored. You pick which backup to restore. A restore that would also
    change another device with the same hardware ID is refused (use Device Manager's Roll Back
    Driver for that), and the installed version is read back afterwards.
- **Commands**
  - Windows tools are always run from System32.
  - Names that come from the system, such as task or package names, are passed to PowerShell
    as data, never as part of a script.

## If Nestsweep won't start or update

If an update was interrupted (for example by a power cut) and the shortcut can't find
`Nestsweep.exe`, or **Update now** keeps saying the last update is still being finished, follow
[docs/RECOVERY.md](docs/RECOVERY.md). It takes a minute in File Explorer and needs no
administrator rights.

Found a security problem? Please report it privately through the repository's **Security** tab
rather than opening a public issue.

## Run from source

```powershell
py -3.11 -m pip install -r requirements.txt
py -3.11 -m nestsweep
```

Add `--debug` to open the WebView developer tools. The UI is plain HTML, CSS and JS in
`nestsweep/ui`. To work on it with sample data and no Windows APIs, open
`nestsweep/ui/index.html?mock` in a browser.

## Build the exe

```powershell
./build.ps1        # creates .venv-build, installs the pinned dependencies, runs PyInstaller -> dist\Nestsweep.exe
```

Every push runs `.github/workflows/build.yml` on a Windows runner: hash-checked dependencies,
tests, then a build. Pushing a `v*` tag also records a build-provenance attestation and attaches
the exe to a **draft** release; the maintainer signs the release manifest on their own PC and
publishes it. See [RELEASING.md](RELEASING.md).

## Tests

```powershell
py -3.11 -m unittest discover -s tests -v
```

The tests only touch files and registry values they create themselves.

## License

[MIT](LICENSE). Bundled components are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md);
their full license texts are bundled into the exe (Settings > Licenses).
