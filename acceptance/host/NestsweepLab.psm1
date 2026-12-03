<#
  Host-side control of the Windows 10/11 test VMs through VMware Workstation's vmrun.
  Everything here acts on a VM (.vmx) inside a lab folder named "NestsweepLab"; nothing runs
  Nestsweep, changes files or alters settings on the host itself.

  Import-Module .\NestsweepLab.psm1
  Set-NsLab -Vmx "D:\NestsweepLab\Win11\Win11.vmx" -GuestUser Administrator -GuestPassword (Read-Host -AsSecureString)
  Save-NsLabSnapshot "clean-1.0.5"
  Invoke-NsLabHardReset                      # power cut: vmrun stop hard, then start
  Get-NsLabState -Folder "C:\Users\tester\Downloads" -OutFile .\G2-after.json

  The guest account must be an administrator whose token isn't filtered by UAC (the VM's built-in
  Administrator, enabled for testing) so scripts run elevated; use a password you use nowhere else:
  vmrun passes it on its command line.
#>
$script:Lab = $null

function Set-NsLab {
    param(
        [Parameter(Mandatory)] [string] $Vmx,
        [Parameter(Mandatory)] [string] $GuestUser,
        [Parameter(Mandatory)] [securestring] $GuestPassword,
        [string] $Vmrun = "${env:ProgramFiles(x86)}\VMware\VMware Workstation\vmrun.exe"
    )
    $full = (Resolve-Path $Vmx).Path
    if ($full -notmatch '\\NestsweepLab\\' -or $full -notlike "*.vmx") {
        throw "Refusing: the VM must be a .vmx inside a folder named NestsweepLab (got $full)."
    }
    if (-not (Test-Path $Vmrun)) { throw "vmrun not found at $Vmrun (install VMware Workstation Pro)." }
    $script:Lab = @{ Vmx = $full; User = $GuestUser; Pass = $GuestPassword; Vmrun = $Vmrun }
}

function Invoke-Vmrun([string[]] $argsList, [switch] $Guest) {
    if (-not $script:Lab) { throw "Call Set-NsLab first." }
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($script:Lab.Pass))
    $all = @("-T", "ws")
    if ($Guest) { $all += @("-gu", $script:Lab.User, "-gp", $plain) }
    $out = & $script:Lab.Vmrun @all @argsList 2>&1
    if ($LASTEXITCODE -ne 0) { throw "vmrun $($argsList[0]) failed: $out" }
    return $out
}

function Wait-NsLabGuest([int] $TimeoutSeconds = 600) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        Start-Sleep -Seconds 5
        $state = & $script:Lab.Vmrun -T ws checkToolsState $script:Lab.Vmx 2>&1
    } while ($state -notmatch "running" -and (Get-Date) -lt $deadline)
    if ($state -notmatch "running") { throw "guest didn't come up (VMware Tools: $state)" }
    Start-Sleep -Seconds 20       # let the desktop and services settle
}

function Save-NsLabSnapshot([Parameter(Mandatory)] [string] $Name) {
    Invoke-Vmrun @("snapshot", $script:Lab.Vmx, $Name) | Out-Null
}

function Restore-NsLabSnapshot([Parameter(Mandatory)] [string] $Name) {
    Invoke-Vmrun @("revertToSnapshot", $script:Lab.Vmx, $Name) | Out-Null
    Invoke-Vmrun @("start", $script:Lab.Vmx, "nogui") | Out-Null
    Wait-NsLabGuest
}

function Invoke-NsLabHardReset {
    <# A power cut, not a shutdown: the VM is switched off with no chance to flush or close
       anything, then started again. #>
    Invoke-Vmrun @("stop", $script:Lab.Vmx, "hard") | Out-Null
    Start-Sleep -Seconds 3
    Invoke-Vmrun @("start", $script:Lab.Vmx, "nogui") | Out-Null
    Wait-NsLabGuest
}

function Invoke-NsLabGuest {
    param([Parameter(Mandatory)] [string] $Program, [string] $Arguments = "", [switch] $NoWait, [switch] $Interactive)
    $a = @("runProgramInGuest", $script:Lab.Vmx)
    if ($NoWait) { $a += "-noWait" }
    if ($Interactive) { $a += "-interactive" }
    $a += @($Program)
    if ($Arguments) { $a += $Arguments }
    Invoke-Vmrun $a -Guest
}

function Invoke-NsLabPowerShell([Parameter(Mandatory)] [string] $Command, [switch] $NoWait) {
    Invoke-NsLabGuest -Program "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" `
        -Arguments "-NoProfile -ExecutionPolicy Bypass -Command $Command" -NoWait:$NoWait
}

function Copy-NsLabToGuest([string] $HostPath, [string] $GuestPath) {
    Invoke-Vmrun @("copyFileFromHostToGuest", $script:Lab.Vmx, $HostPath, $GuestPath) -Guest | Out-Null
}

function Copy-NsLabFromGuest([string] $GuestPath, [string] $HostPath) {
    Invoke-Vmrun @("copyFileFromGuestToHost", $script:Lab.Vmx, $GuestPath, $HostPath) -Guest | Out-Null
}

function Get-NsLabState {
    <# Snapshot of the install folder, update records and quarantine (acceptance/state.py), copied
       back to the host as JSON evidence. #>
    param([Parameter(Mandatory)] [string] $Folder, [Parameter(Mandatory)] [string] $OutFile,
          [string] $GuestRoot = "C:\accept")
    $guestOut = "$GuestRoot\out\state-$([guid]::NewGuid().ToString('N')).json"
    Invoke-NsLabPowerShell "& 'C:\Program Files\Python311\python.exe' '$GuestRoot\tooling\acceptance\state.py' snapshot --folder '$Folder' | Set-Content -Encoding utf8 '$guestOut'" | Out-Null
    Copy-NsLabFromGuest $guestOut $OutFile
}

function Invoke-NsLabA1 {
    <# Checklist A1 inside the VM: both runs, graded, logs copied back. #>
    param([Parameter(Mandatory)] [string] $HostOutDir, [string] $GuestRoot = "C:\accept")
    New-Item -ItemType Directory -Force -Path $HostOutDir | Out-Null
    Invoke-NsLabPowerShell "& '$GuestRoot\tooling\acceptance\guest\Invoke-A1.ps1' -Repo '$GuestRoot\candidate' -OutDir '$GuestRoot\out\a1' -Python 'C:\Program Files\Python311\python.exe'" | Out-Null
    foreach ($f in "run1.log", "run1-identity.txt", "run2.log", "run2-identity.txt") {
        Copy-NsLabFromGuest "$GuestRoot\out\a1\$f" (Join-Path $HostOutDir $f)
    }
}

Export-ModuleMember -Function Set-NsLab, Wait-NsLabGuest, Save-NsLabSnapshot, Restore-NsLabSnapshot,
    Invoke-NsLabHardReset, Invoke-NsLabGuest, Invoke-NsLabPowerShell, Copy-NsLabToGuest, Copy-NsLabFromGuest,
    Get-NsLabState, Invoke-NsLabA1
