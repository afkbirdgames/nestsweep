<#
.SYNOPSIS
  Checklist F3: hold Nestsweep's single-instance mutex the way another running copy would, and
  prove it is held, until told to let go.

.DESCRIPTION
  Nestsweep's lock (common.acquire_instance_lock) creates the named mutex
  "Local\Nestsweep.SingleInstance" without taking ownership and treats "it already exists" as
  "another copy holds the lock". So a copy holds the lock by keeping a handle to that mutex open.
  This helper does that AND takes ownership (WaitOne), so it holds the lock under either reading,
  and writes evidence of both to -StatusFile:
      HANDLE_OPEN=1  CREATED_NEW=<0|1>  OWNED=<0|1>  PID=<n>  SESSION=<n>
  It keeps holding until -ReleaseFile appears (or -Seconds pass), then releases ownership, closes
  the handle and writes RELEASED=1.

  Must run in the same Windows session as Nestsweep ("Local\" names are per session): in the VM,
  start it from the test user's own PowerShell window while Nestsweep is open.

.EXAMPLE
  .\Hold-InstanceMutex.ps1 -StatusFile C:\accept\out\F3-hold.txt -ReleaseFile C:\accept\out\F3-release
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $StatusFile,
    [string] $ReleaseFile,
    [int] $Seconds = 900
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "NsLabGuard.ps1")
$null = Assert-NsLabMachine          # lab VM or GitHub-hosted runner only
$name = "Local\Nestsweep.SingleInstance"
$createdNew = $false
$m = New-Object System.Threading.Mutex($false, $name, [ref] $createdNew)
$owned = $false
try {
    $owned = $m.WaitOne(5000)
} catch [System.Threading.AbandonedMutexException] {
    $owned = $true                    # a previous owner exited without releasing: we own it now
}
$session = (Get-Process -Id $PID).SessionId
"HANDLE_OPEN=1 CREATED_NEW=$([int]$createdNew) OWNED=$([int]$owned) PID=$PID SESSION=$session NAME=$name TIME=$((Get-Date).ToString('o'))" |
    Set-Content -Path $StatusFile -Encoding ASCII
Write-Host "Holding $name (owned=$owned). Create $ReleaseFile or wait $Seconds s to release."
$deadline = (Get-Date).AddSeconds($Seconds)
try {
    while ((Get-Date) -lt $deadline) {
        if ($ReleaseFile -and (Test-Path $ReleaseFile)) { break }
        Start-Sleep -Milliseconds 500
    }
} finally {
    if ($owned) { $m.ReleaseMutex() }
    $m.Dispose()
    Add-Content -Path $StatusFile -Value "RELEASED=1 TIME=$((Get-Date).ToString('o'))"
}
