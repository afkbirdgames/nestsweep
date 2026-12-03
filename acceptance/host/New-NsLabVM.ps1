<#
.SYNOPSIS
  Build a Nestsweep test VM (VirtualBox) from a Windows ISO, unattended, and prepare it for
  acceptance testing. Run on your PC in a normal (not elevated) PowerShell.

.DESCRIPTION
  1. Checks VirtualBox, the ISO, the lab folder (must be named ...\NestsweepLab) and free space.
  2. Generates VM-only passwords for three accounts and saves them, encrypted for your Windows
     account, as <lab>\NsLab-<OS>\lab-credentials.xml:
        labadmin       the account Windows setup creates (administrator)
        Administrator  the VM's built-in administrator, enabled for scripted elevated steps
        tester         a standard user: Nestsweep is used and tested as this account
  3. Creates the VM: UEFI, TPM 2.0, 8 GB RAM, 4 vCPUs, 80 GB disk, NAT network, no shared folders,
     drag-and-drop off, clipboard host-to-guest only.
  4. Installs Windows unattended (VBoxManage unattended install) with Guest Additions. This takes
     30-60 minutes; the VM window opens so you can watch. Nothing needs pressing.
  5. Runs acceptance\guest\Install-GuestTools.ps1 in the VM (Python, Sysinternals, x64dbg, the
     candidate at -CandidateSha and the tooling at -ToolingSha), then takes snapshot "base".

.EXAMPLE
  .\New-NsLabVM.ps1 -IsoPath "$env:USERPROFILE\Downloads\Win11_25H2_English_x64.iso" -LabRoot D:\NestsweepLab
#>
[CmdletBinding()]
param(
    [string] $IsoPath,
    [string] $LabRoot = "D:\NestsweepLab",
    [ValidateSet("Win11", "Win10")] [string] $OS = "Win11",
    [ValidateSet("Home", "Pro")] [string] $Edition = "Home",
    [string] $CandidateSha = "049d745a836683aa43a644962765544facabd9d1",
    [string] $ToolingSha = "",
    [int] $MemoryMB = 8192,
    [int] $Cpus = 4,
    [int] $DiskGB = 80,
    [switch] $Resume        # Windows is already installed: only finish steps 5-6 (after a manual fix)
)
$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "NestsweepLab.psm1") -Force

# ---- checks
$vbox = "$env:ProgramFiles\Oracle\VirtualBox\VBoxManage.exe"
if (-not (Test-Path $vbox)) { throw "VirtualBox isn't installed (docs/LAB-SETUP.md, step 1)." }
$name = "NsLab-$OS"
if (-not $ToolingSha) {
    $ToolingSha = (Invoke-RestMethod "https://api.github.com/repos/afkbirdgames/nestsweep/commits/release-acceptance").sha
}
if ($Resume) {
    Use-NsLab $name -LabRoot $LabRoot
    Wait-NsLabGuest -TimeoutSeconds 600
} else {
if (-not $IsoPath) { throw "-IsoPath is required (or use -Resume after a manual fix)." }
$IsoPath = (Resolve-Path $IsoPath).Path
if ($LabRoot -notmatch '\\NestsweepLab$') { throw "The lab folder must be named NestsweepLab (got $LabRoot)." }
New-Item -ItemType Directory -Force -Path $LabRoot | Out-Null
$drive = (Get-Item $LabRoot).PSDrive
if ($drive.Free -lt 100GB) { throw ("Need at least 100 GB free on {0}: (has {1:N0} GB)." -f $drive.Name, ($drive.Free / 1GB)) }
& $vbox showvminfo $name *> $null
if ($LASTEXITCODE -eq 0) { throw "$name already exists. Remove it in VirtualBox (Remove > Delete all files) to rebuild." }
Write-Host "Candidate $CandidateSha, tooling $ToolingSha"

# ---- VM-only passwords (letters and digits only, so they survive every quoting layer)
function New-LabPassword { -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 20 | ForEach-Object { [char]$_ }) }
$plain = @{ labadmin = (New-LabPassword); Administrator = (New-LabPassword); tester = (New-LabPassword) }
$creds = @{}
foreach ($k in $plain.Keys) { $creds[$k] = ConvertTo-SecureString $plain[$k] -AsPlainText -Force }

# ---- the VM
$keys = @{ Home = "YTMG3-N6DKC-DKB77-7M9GH-8HVX7"; Pro = "VK7JG-NPHTM-C97JM-9MPGT-3V66T" }   # Microsoft's generic install keys: pick the edition, don't activate
$ostype = if ($OS -eq "Win11") { "Windows11_64" } else { "Windows10_64" }
& $vbox createvm --name $name --ostype $ostype --basefolder $LabRoot --register | Out-Host
$vmDir = Join-Path $LabRoot $name
$creds | Export-Clixml (Join-Path $vmDir "lab-credentials.xml")
& $vbox modifyvm $name --memory $MemoryMB --cpus $Cpus --firmware efi --tpm-type 2.0 `
    --graphicscontroller vboxsvga --vram 128 --nic1 nat `
    --clipboard-mode hosttoguest --drag-and-drop disabled --audio-enabled off | Out-Host
foreach ($nv in @("inituefivarstore", "enrollmssignatures", "enrollorclpk")) { & $vbox modifynvram $name $nv 2>&1 | Out-Null }
& $vbox modifynvram $name secureboot --enable 2>&1 | Out-Null
$vdi = Join-Path $vmDir "$name.vdi"
& $vbox createmedium disk --filename $vdi --size ($DiskGB * 1024) --format VDI | Out-Host
& $vbox storagectl $name --name SATA --add sata --controller IntelAhci --portcount 4 --bootable on | Out-Host
& $vbox storageattach $name --storagectl SATA --port 0 --device 0 --type hdd --medium $vdi | Out-Host

# After Windows is installed, as SYSTEM: enable the built-in Administrator (scripted elevated steps),
# add the standard "tester" account, never expire lab passwords, keep the VM awake.
$post = "cmd /c net user Administrator $($plain.Administrator) /active:yes & " +
        "net user tester $($plain.tester) /add & net accounts /maxpwage:unlimited & " +
        "powercfg /change standby-timeout-ac 0 & powercfg /change monitor-timeout-ac 0"
& $vbox unattended install $name --iso=$IsoPath --user=labadmin --password=$($plain.labadmin) `
    --full-user-name="Lab Admin" --key=$($keys[$Edition]) --install-additions --locale=en_US `
    --country=US --time-zone=UTC --hostname="nslab-$($OS.ToLower())" `
    --post-install-command=$post --start-vm=gui | Out-Host
if ($LASTEXITCODE -ne 0) { throw "unattended install failed to start" }

Write-Host "Windows is installing in the VM window (30-60 min). Waiting for it to finish..."
Use-NsLab $name -LabRoot $LabRoot
try {
    Wait-NsLabGuest -TimeoutSeconds 5400
} catch {
    Write-Warning @"
The VM didn't answer as Administrator. If Windows finished installing, the post-install step may not
have run. In the VM window, sign in as labadmin (password in lab-credentials.xml: run
  (Import-Clixml '$vmDir\lab-credentials.xml').labadmin | ConvertFrom-SecureString -AsPlainText
in PowerShell 7 to see it), open Command Prompt as administrator and run the two 'net user' lines
from docs/LAB-SETUP.md, then run:  .\New-NsLabVM.ps1 -OS $OS -LabRoot $LabRoot -Resume
"@
    throw
}
}   # end of the fresh-install branch

# ---- guest tools, candidate, tooling
Copy-NsLabToGuest (Join-Path $PSScriptRoot "..\guest\Install-GuestTools.ps1") "C:\accept"
Invoke-NsLabGuest -Exe "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" -TimeoutSeconds 3600 `
    -Arguments @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "C:\accept\Install-GuestTools.ps1",
                 "-Candidate", $CandidateSha, "-Tooling", $ToolingSha) | Out-Host

Save-NsLabSnapshot "base" "Fresh $OS $Edition + guest tools; candidate $CandidateSha; tooling $ToolingSha"
Write-Host "`n$name is ready and saved as snapshot 'base'. Next: docs/LAB-SETUP.md step 5 (A1 in the VM)."
