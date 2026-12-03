<#
  Host-side control of the Nestsweep test VMs through Oracle VirtualBox's VBoxManage.

  Safety: every function acts only on a VM whose name starts with "NsLab-" and whose files live in
  a folder named NestsweepLab. Nothing here runs Nestsweep, changes files or alters settings on the
  host itself; the host only starts, stops, snapshots and talks to the VM.

    Import-Module .\acceptance\host\NestsweepLab.psm1
    Use-NsLab NsLab-Win11                       # picks the VM and its saved lab credentials
    Save-NsLabSnapshot "with-1.0.5"
    Invoke-NsLabHardReset                       # a power cut: VBoxManage controlvm poweroff, then start
    Get-NsLabState -Folder C:\Users\tester\Apps -OutFile .\evidence\win11\D3.json

  Credentials: New-NsLabVM.ps1 generates the VM-only passwords and saves them next to the VM as
  lab-credentials.xml (Export-Clixml: readable only by your Windows account on this PC).
#>
$script:Lab = $null
$script:VBox = $null

function Get-VBoxManage {
    if ($script:VBox) { return $script:VBox }
    foreach ($p in @("$env:ProgramFiles\Oracle\VirtualBox\VBoxManage.exe",
                     "${env:ProgramFiles(x86)}\Oracle\VirtualBox\VBoxManage.exe")) {
        if (Test-Path $p) { $script:VBox = $p; return $p }
    }
    throw "VBoxManage.exe not found: install VirtualBox (see docs/LAB-SETUP.md)."
}

function Invoke-VBox {
    param([Parameter(Mandatory)] [string[]] $Arguments, [switch] $AllowFail)
    $out = & (Get-VBoxManage) @Arguments 2>&1
    if ($LASTEXITCODE -ne 0 -and -not $AllowFail) {
        throw "VBoxManage $($Arguments[0]) $($Arguments[1]) failed ($LASTEXITCODE): $($out -join "`n")"
    }
    return $out
}

function Use-NsLab {
    param([Parameter(Mandatory)] [string] $Name, [string] $LabRoot = "D:\NestsweepLab")
    if ($Name -notlike "NsLab-*") { throw "Refusing: lab VMs are named NsLab-* (got $Name)." }
    $info = Invoke-VBox @("showvminfo", $Name, "--machinereadable")
    $cfg = ($info | Where-Object { $_ -like 'CfgFile=*' }) -replace '^CfgFile="(.*)"$', '$1'
    if ($cfg -notmatch '\\NestsweepLab\\') { throw "Refusing: $Name isn't stored under a NestsweepLab folder ($cfg)." }
    $credFile = Join-Path (Split-Path $cfg) "lab-credentials.xml"
    if (-not (Test-Path $credFile)) { throw "No lab credentials at $credFile (created by New-NsLabVM.ps1)." }
    $script:Lab = @{ Name = $Name; Folder = (Split-Path $cfg); Creds = Import-Clixml $credFile }
    Write-Host "Using $Name ($cfg)"
}

function Get-LabPassword([string] $which) {
    $sec = $script:Lab.Creds[$which]
    [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
}

function Assert-Lab { if (-not $script:Lab) { throw "Call Use-NsLab first." } }

function Get-NsLabRunState {
    Assert-Lab
    $info = Invoke-VBox @("showvminfo", $script:Lab.Name, "--machinereadable")
    (($info | Where-Object { $_ -like 'VMState=*' }) -replace '^VMState="(.*)"$', '$1')
}

function Wait-NsLabGuest([int] $TimeoutSeconds = 900) {
    <# Until Guest Additions answer and the Administrator can run a command. #>
    Assert-Lab
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $r = Invoke-VBox @("guestcontrol", $script:Lab.Name, "run", "--exe", "C:\Windows\System32\cmd.exe",
                           "--username", "Administrator", "--password", (Get-LabPassword "Administrator"),
                           "--wait-stdout", "--timeout", "20000", "--", "cmd.exe", "/c", "echo", "ready") -AllowFail
        if ($LASTEXITCODE -eq 0 -and ($r -join "") -match "ready") { Start-Sleep -Seconds 10; return }
        Start-Sleep -Seconds 10
    }
    throw "the guest didn't become ready within $TimeoutSeconds s"
}

function Start-NsLab([switch] $Headless) {
    Assert-Lab
    if ((Get-NsLabRunState) -ne "running") {
        Invoke-VBox @("startvm", $script:Lab.Name, "--type", $(if ($Headless) { "headless" } else { "gui" })) | Out-Null
    }
    Wait-NsLabGuest
}

function Save-NsLabSnapshot([Parameter(Mandatory)] [string] $Name, [string] $Description = "") {
    Assert-Lab
    Invoke-VBox @("snapshot", $script:Lab.Name, "take", $Name, "--description", $Description) | Out-Null
}

function Restore-NsLabSnapshot([Parameter(Mandatory)] [string] $Name, [switch] $Headless) {
    Assert-Lab
    if ((Get-NsLabRunState) -in "running", "paused") {
        Invoke-VBox @("controlvm", $script:Lab.Name, "poweroff") | Out-Null
        Start-Sleep -Seconds 3
    }
    Invoke-VBox @("snapshot", $script:Lab.Name, "restore", $Name) | Out-Null
    Start-NsLab -Headless:$Headless
}

function Invoke-NsLabHardReset([switch] $Headless) {
    <# A power cut, not a shutdown: the VM is switched off with no chance to flush or close
       anything (VBoxManage controlvm poweroff), then started again. #>
    Assert-Lab
    Invoke-VBox @("controlvm", $script:Lab.Name, "poweroff") | Out-Null
    Start-Sleep -Seconds 3
    Start-NsLab -Headless:$Headless
}

function Invoke-NsLabGuest {
    <# Run a program in the guest as the VM's built-in Administrator (elevated; UAC doesn't filter
       that account), or as the standard test user with -AsTester. Returns its output. #>
    param([Parameter(Mandatory)] [string] $Exe, [string[]] $Arguments = @(), [switch] $AsTester,
          [switch] $NoWait, [int] $TimeoutSeconds = 3600)
    Assert-Lab
    $user = if ($AsTester) { "tester" } else { "Administrator" }
    $a = @("guestcontrol", $script:Lab.Name, "run", "--exe", $Exe, "--username", $user,
           "--password", (Get-LabPassword $user), "--timeout", ([string]($TimeoutSeconds * 1000)))
    if (-not $NoWait) { $a += @("--wait-stdout", "--wait-stderr") }
    $a += @("--", (Split-Path $Exe -Leaf)) + $Arguments
    Invoke-VBox $a
}

function Invoke-NsLabPowerShell([Parameter(Mandatory)] [string] $Command, [switch] $AsTester, [switch] $NoWait) {
    Invoke-NsLabGuest -Exe "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" `
        -Arguments @("-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $Command) -AsTester:$AsTester -NoWait:$NoWait
}

function Copy-NsLabToGuest([string] $HostPath, [string] $GuestDirectory) {
    Assert-Lab
    Invoke-VBox @("guestcontrol", $script:Lab.Name, "mkdir", "--parents", $GuestDirectory, "--username", "Administrator",
                  "--password", (Get-LabPassword "Administrator")) -AllowFail | Out-Null
    Invoke-VBox @("guestcontrol", $script:Lab.Name, "copyto", "--username", "Administrator",
                  "--password", (Get-LabPassword "Administrator"), "--target-directory", $GuestDirectory, $HostPath) | Out-Null
}

function Copy-NsLabFromGuest([string] $GuestPath, [string] $HostDirectory) {
    Assert-Lab
    New-Item -ItemType Directory -Force -Path $HostDirectory | Out-Null
    Invoke-VBox @("guestcontrol", $script:Lab.Name, "copyfrom", "--username", "Administrator",
                  "--password", (Get-LabPassword "Administrator"), "--target-directory", $HostDirectory, $GuestPath) | Out-Null
}

function Get-NsLabState {
    <# acceptance/state.py snapshot of the install folder, update records and quarantine, copied
       back to the host as JSON evidence. Read-only in the guest. #>
    param([Parameter(Mandatory)] [string] $Folder, [Parameter(Mandatory)] [string] $OutFile,
          [string] $TesterProfile = "C:\Users\tester")
    $name = "state-" + [guid]::NewGuid().ToString("N") + ".json"
    # Run as the tester so %LOCALAPPDATA% is the tester's (where Nestsweep keeps its records).
    Invoke-NsLabPowerShell -AsTester ("& 'C:\Program Files\Python311\python.exe' 'C:\accept\tooling\acceptance\state.py' " +
        "snapshot --folder '$Folder' | Set-Content -Encoding utf8 'C:\accept\out\$name'") | Out-Null
    $tmp = Join-Path $env:TEMP "nslab-state"
    Copy-NsLabFromGuest "C:\accept\out\$name" $tmp
    New-Item -ItemType Directory -Force -Path (Split-Path $OutFile) | Out-Null
    Move-Item -Force (Join-Path $tmp $name) $OutFile
}

function Invoke-NsLabA1 {
    <# Checklist A1 inside the VM: both runs (Invoke-A1.ps1), logs copied back and graded. #>
    param([Parameter(Mandatory)] [string] $HostOutDir, [string] $Python = "C:\Program Files\Python311\python.exe")
    Invoke-NsLabPowerShell ("& 'C:\accept\tooling\acceptance\guest\Invoke-A1.ps1' -Repo 'C:\accept\candidate' " +
        "-OutDir 'C:\accept\out\a1' -Python '$Python'") | Out-Null
    foreach ($f in "run1.log", "run1-identity.txt", "run2.log", "run2-identity.txt") {
        Copy-NsLabFromGuest "C:\accept\out\a1\$f" $HostOutDir
    }
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($py) {
        & $py (Join-Path $PSScriptRoot "..\a1_grade.py") --run1 "$HostOutDir\run1.log" --run1-identity "$HostOutDir\run1-identity.txt" `
            --run2 "$HostOutDir\run2.log" --run2-identity "$HostOutDir\run2-identity.txt" --markdown "$HostOutDir\A1-grade.md"
    } else {
        Write-Warning "Python isn't on this PC's PATH: grade later with acceptance\a1_grade.py."
    }
}

Export-ModuleMember -Function Use-NsLab, Get-NsLabRunState, Wait-NsLabGuest, Start-NsLab, Save-NsLabSnapshot,
    Restore-NsLabSnapshot, Invoke-NsLabHardReset, Invoke-NsLabGuest, Invoke-NsLabPowerShell, Copy-NsLabToGuest,
    Copy-NsLabFromGuest, Get-NsLabState, Invoke-NsLabA1
