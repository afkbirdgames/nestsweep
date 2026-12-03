# Nestsweep test lab: Windows 11 first

A reusable, isolated Windows test lab on your PC. Everything that runs Nestsweep, breaks updates or
cuts power happens **inside a VirtualBox VM**; your own Windows only runs VirtualBox and a few
PowerShell scripts that start, stop and snapshot that VM.

**Why VirtualBox.** Your PC runs Windows Home, so Hyper-V isn't available. VirtualBox needs no
account and can install Windows 11 unattended with TPM 2.0 and Secure Boot. Its `VBoxManage`
command handles snapshots, power-off and running commands inside the VM.

**Time:** about 30 minutes of your attention, plus 1–2 hours of waiting while Windows and the
tools install themselves.

## What you'll need

- About 120 GB free on one drive. The examples use `D:\NestsweepLab`; if you only have `C:`, use
  `C:\NestsweepLab` everywhere instead. The folder **must** be named `NestsweepLab`, because the
  scripts refuse to touch a VM stored anywhere else.
- 8 GB of your 32 GB RAM goes to the VM while it runs.
- Virtualization switched on in your PC's BIOS. It almost certainly is: Task Manager > Performance
  > CPU should say **Virtualization: Enabled**.

## Step 1: install VirtualBox (you)

1. If your PC lacks the Microsoft Visual C++ runtime, the installer asks for it. The direct link
   is https://aka.ms/vs/17/release/vc_redist.x64.exe.
2. Download VirtualBox for **Windows hosts**: https://www.virtualbox.org/wiki/Downloads. At the
   time of writing that is 7.2.22, at
   https://download.virtualbox.org/virtualbox/7.2.22/VirtualBox-7.2.22-175245-Win.exe.
3. Run it and accept the defaults. Your network drops for a few seconds while it adds its network
   adapter; that's normal.
4. If VMs run very slowly later, see "Performance" at the end. Don't change Windows security
   settings up front.

## Step 2: download the Windows 11 ISO (you)

1. Open https://www.microsoft.com/en-us/software-download/windows11.
2. Under **Download Windows 11 Disk Image (ISO) for x64 devices**, choose
   **Windows 11 (multi-edition ISO for x64 devices)**, then **Confirm**.
3. Choose **English (United States)**, then **Confirm**. Click **64-bit Download**.
4. The link works for 24 hours. The file (about 7 GB) lands in your Downloads folder, named like
   `Win11_25H2_English_x64.iso`.

No product key is needed. The VM installs Windows 11 **Home**, the edition most Nestsweep users
have, using Microsoft's generic install key. That key picks the edition but doesn't activate it.
Unactivated Windows works fine for testing.

## Step 3: tools on your PC (you)

Open **PowerShell** (normal, not as administrator) and run:

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
```

Install **Python 3.11.9** from https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe,
and tick **"Add python.exe to PATH"** on the first screen. It's used to grade results and, later,
to sign *test* releases with the *test* key. Then close and reopen PowerShell and run:

```powershell
py -3.11 -m pip install cryptography==51.0.0 pefile==2023.2.7
gh auth login                # GitHub.com > HTTPS > log in with a web browser
git clone -b release-acceptance https://github.com/afkbirdgames/nestsweep.git D:\NestsweepLab\tooling
```

## Step 4: build the Windows 11 VM (automatic)

```powershell
cd D:\NestsweepLab\tooling
Set-ExecutionPolicy -Scope Process Bypass        # only for this PowerShell window
.\acceptance\host\New-NsLabVM.ps1 -IsoPath (Resolve-Path "$env:USERPROFILE\Downloads\Win11_*_x64*.iso") -LabRoot D:\NestsweepLab
```

What happens, with nothing for you to press:

1. **Checks:** VirtualBox, the ISO, the folder name and free space.
2. **Passwords:** three VM-only passwords are generated, for `labadmin`, the VM's built-in
   `Administrator` and the standard user `tester`. They're saved encrypted to your Windows account
   in `D:\NestsweepLab\NsLab-Win11\lab-credentials.xml`. You never type them; the scripts read them.
3. **The VM:** `NsLab-Win11` is created with UEFI, TPM 2.0, Secure Boot, 8 GB RAM, 4 CPUs, an 80 GB
   disk and NAT networking. It has no shared folders, drag-and-drop is off, and the clipboard
   works from your PC into the VM only.
4. **Windows 11 Home installs unattended** with VirtualBox Guest Additions. The VM window opens so
   you can watch; this takes 30–60 minutes.
5. **Inside the VM:**
   - the built-in Administrator is enabled (so scripts can run elevated) and `tester` is created
     as a standard user;
   - `Install-GuestTools.ps1` downloads Python 3.11.9, Process Monitor, Process Explorer, x64dbg,
     the candidate `049d745` and this tooling, and installs the pinned packages;
   - Python and the Sysinternals tools are signature-checked; x64dbg isn't signed by its project.
6. **Snapshot `base`** is taken. Every test starts from it, or from a later snapshot built on it.

If the script stops with "didn't answer as Administrator", the post-install step didn't run. Do this
once:
1. In the VM window, sign in as `labadmin`. Its password is shown by this command in PowerShell 7:
   `(Import-Clixml D:\NestsweepLab\NsLab-Win11\lab-credentials.xml).labadmin | ConvertFrom-SecureString -AsPlainText`
2. Open **Command Prompt as administrator** and run:
   - `net user Administrator <its password> /active:yes`
   - `net user tester <its password> /add`
3. Back in your PowerShell, run
   `.\acceptance\host\New-NsLabVM.ps1 -LabRoot D:\NestsweepLab -Resume`. It finishes the guest
   setup and takes the `base` snapshot.

## Step 5: first acceptance run in the VM, A1 (automatic)

```powershell
Import-Module .\acceptance\host\NestsweepLab.psm1
Use-NsLab NsLab-Win11
Invoke-NsLabA1 -HostOutDir D:\NestsweepLab\evidence\win11\A1
```

This runs the unmodified suite twice inside the VM:
- run 1 as a temporary standard user;
- run 2 as a temporary standard user with Developer Mode switched on for the run.

The logs are copied back, and `A1-grade.md` in that folder says PASS or FAIL against the
checklist's A1 rules. On real Windows 11, run 1 shouldn't be able to create links, so the named
link tests should skip there and pass in run 2. That is the part GitHub's servers can't show.

## Step 6: label and create the test feed (you, once, before sections B4/C–G)

```powershell
.\acceptance\feed\Initialize-TestFeed.ps1 -WorkDir D:\NestsweepLab\feed
py -3.11 tools\release_sign.py keygen --dir D:\NestsweepLab\testkey      # a TEST passphrase, not your real one
```

- `Initialize-TestFeed.ps1` creates the public repository `afkbirdgames/nestsweep-update-test` and
  labels it as a testing artifact wherever a visitor might land: the description, a README warning
  banner, a TESTING-ONLY.md, and the topics `testing` and `not-for-production`.
- Copy the `PUBLIC_KEYS: ...` line that keygen prints into
  `D:\NestsweepLab\testkey\public-keys.txt`.
- Then open the feed's **Settings > General > Releases** and check that **Enable release
  immutability** is **off** there. It should be **on** for `afkbirdgames/nestsweep` (checklist A4).

Each test release is then one command, for example:
```powershell
.\acceptance\feed\Publish-TestRelease.ps1 -FeedCheckout D:\NestsweepLab\feed `
    -TestKey D:\NestsweepLab\testkey\nestsweep-release.key.pem -TestKeysFile D:\NestsweepLab\testkey\public-keys.txt `
    -Version 1.0.6 -Variant E2 -EvidenceDir D:\NestsweepLab\evidence\builds
.\acceptance\feed\Publish-TestRelease.ps1 -Withdraw v1.0.6       # before serving the next broken 1.0.6
```

Every release it publishes is titled **"TEST ONLY v1.0.6 (E2): not for use"**. The same warning is
in the release notes and in the signed manifest notes, so it also shows in the test VM's update
prompt.

## Safety rules that the scripts enforce

- **Nothing under test runs on your PC.**
  - The host scripts only act on VMs named `NsLab-*` stored under a `NestsweepLab` folder.
  - They never run Nestsweep on your PC, and never change its files or settings.
- **Hard reset = VirtualBox power-off** of the VM (`VBoxManage controlvm poweroff`). Your PC's
  power is never involved.
- **Snapshots:** every destructive row starts from a snapshot and is reverted after.
- **Keys:**
  - The test key lives only in `D:\NestsweepLab\testkey`.
  - The signing helper refuses the real key folder (`%USERPROFILE%\.nestsweep-release-key`) and the
    real repository.
  - The real key doesn't exist yet and is never created inside the lab.
- **No personal accounts in the VM:** don't sign into Microsoft, Google or GitHub inside it.

## Performance

On Windows 11 Home with **Core isolation > Memory integrity** on, VirtualBox runs through Windows'
own hypervisor layer and is slower, but it works. Leave that security setting on: slower tests
beat a weaker PC. If the VM is unusably slow, give it fewer CPUs
(`VBoxManage modifyvm NsLab-Win11 --cpus 2`) before changing anything else.

## Windows 10 later

Download its ISO from https://www.microsoft.com/en-us/software-download/windows10ISO, then run
step 4 with `-OS Win10`. Everything else is the same.
