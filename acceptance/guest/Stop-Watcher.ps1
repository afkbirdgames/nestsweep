<#
.SYNOPSIS
  Checklist G9: during an update, terminate ONLY the old (watching) Nestsweep and show the new copy
  survives. A process-termination test; no VM reset is involved.

.DESCRIPTION
  Identities come from the update itself, not from process names:
    * the active transaction is Nestsweep's own update_pending record (read with state.py, which
      works on a copy of state.db). It must be in phase "launched" and names the watcher exactly:
      its process id and creation time (FILETIME);
    * the watcher W is the process with that id AND that creation time;
    * the old bootloader R is W's parent, a Nestsweep.exe created no later than W;
    * the new copy N is the one Nestsweep.exe whose parent is W, started after W, running from the
      record's install path.
  Each is opened once (a .NET Process object holds a handle, so a reused id can't be mistaken for
  it). W is killed, then R if it hasn't already exited because its child ended. N must still be
  running -SurviveSeconds later with the same creation time, or G9 fails.

  Run as the test user (the same account as Nestsweep) BEFORE clicking "Install update": it
  polls (up to -WaitSeconds) until the record reaches "launched" and the new copy exists, then
  acts at once, before the new copy can acknowledge the update.
  Prints and writes G9-STOP: PASS or FAIL to -EvidenceFile; exit code 0 only on PASS.

.EXAMPLE
  .\Stop-Watcher.ps1 -InstallFolder C:\Users\tester\Apps -EvidenceFile C:\accept\out\G9-stop.txt
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $InstallFolder,
    [Parameter(Mandatory)] [string] $EvidenceFile,
    [string] $Python = "C:\Program Files\Python311\python.exe",
    [int] $SurviveSeconds = 15,
    [int] $WaitSeconds = 600
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "NsLabGuard.ps1")
$null = Assert-NsLabMachine
$log = [Collections.Generic.List[string]]::new()
function Say([string] $s) { $log.Add($s); Write-Host $s }
function Finish([bool] $ok, [string] $why) {
    Say ("G9-STOP: " + $(if ($ok) { "PASS" } else { "FAIL" }) + " - $why")
    $log | Set-Content -Path $EvidenceFile -Encoding ascii
    exit $(if ($ok) { 0 } else { 1 })
}
function Describe($p) {
    $c = Get-CimInstance Win32_Process -Filter "ProcessId = $($p.Id)"
    "PID=$($p.Id) CREATED=$($p.StartTime.ToFileTimeUtc()) PARENT=$($c.ParentProcessId) PATH=$($c.ExecutablePath)"
}

# 1. the active transaction: wait for "launched" with the new copy present
function Read-Pending {
    $snap = Join-Path $env:TEMP ("g9-" + [guid]::NewGuid().ToString("N") + ".json")
    & $Python (Join-Path $PSScriptRoot "..\state.py") snapshot --folder $InstallFolder --out $snap 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { return $null }
    $st = (Get-Content $snap -Raw -Encoding utf8 | ConvertFrom-Json).settings
    Remove-Item $snap -ErrorAction SilentlyContinue
    if ($st._db) { return $null }
    return $st.update_pending
}
Write-Host "Waiting for an update to reach 'launched' (start it in Nestsweep now)..."
$deadline = (Get-Date).AddSeconds($WaitSeconds)
do {
    $rec = Read-Pending
    $ready = $rec -and $rec.phase -eq "launched" -and
        @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $([int]$rec.watcher.pid) AND Name = 'Nestsweep.exe'").Count -ge 1
    if (-not $ready) { Start-Sleep -Milliseconds 200 }
} until ($ready -or ($rec -and $rec.phase -eq "committed") -or (Get-Date) -gt $deadline)
if (-not $rec) { Finish $false "no readable update record within $WaitSeconds s" }
Say "TRANSACTION txn=$($rec.txn) phase=$($rec.phase) from=$($rec.from) to=$($rec.to) exe=$($rec.exe)"
if ($rec.phase -ne "launched") { Finish $false "the update is in phase '$($rec.phase)', not 'launched' (the new copy hasn't been started yet, or it's already committed)" }
$wantPid = [int]$rec.watcher.pid
$wantCreated = [int64]$rec.watcher.created

# 2. the three processes, each opened once and checked
try { $w = [Diagnostics.Process]::GetProcessById($wantPid) } catch { Finish $false "the watcher (pid $wantPid) isn't running" }
if ($w.StartTime.ToFileTimeUtc() -ne $wantCreated -or $w.ProcessName -ne "Nestsweep") {
    Finish $false "pid $wantPid is not the recorded watcher (created $($w.StartTime.ToFileTimeUtc()), recorded $wantCreated, name $($w.ProcessName))"
}
$wInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $wantPid"
try { $r = [Diagnostics.Process]::GetProcessById([int]$wInfo.ParentProcessId) } catch { Finish $false "the watcher's parent (old bootloader) isn't running" }
if ($r.ProcessName -ne "Nestsweep" -or $r.StartTime -gt $w.StartTime) { Finish $false "the watcher's parent isn't the old Nestsweep bootloader: $(Describe $r)" }
$kids = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $wantPid AND Name = 'Nestsweep.exe'")
if ($kids.Count -ne 1) { Finish $false "expected exactly one new copy started by the watcher, found $($kids.Count)" }
$n = [Diagnostics.Process]::GetProcessById([int]$kids[0].ProcessId)
$nCreated = $n.StartTime.ToFileTimeUtc()
if ($n.StartTime -le $w.StartTime -or -not [string]::Equals($kids[0].ExecutablePath, [string]$rec.exe, [StringComparison]::OrdinalIgnoreCase)) {
    Finish $false "the watcher's child isn't the new copy at $($rec.exe): $(Describe $n)"
}
Say "OLD BOOTLOADER $(Describe $r)"
Say "WATCHER        $(Describe $w)  (matches the record)"
Say "NEW COPY       $(Describe $n)"
Get-CimInstance Win32_Process -Filter "ParentProcessId = $($n.Id)" | ForEach-Object { Say "NEW COPY CHILD PID=$($_.ProcessId) PATH=$($_.ExecutablePath)" }

# 3. stop only the old copy (handles from step 2, so ids can't have been reused in between)
$w.Kill(); [void]$w.WaitForExit(10000)
Say "STOPPED watcher pid $($w.Id): exited=$($w.HasExited)"
[void]$r.WaitForExit(3000)
if (-not $r.HasExited) { $r.Kill(); [void]$r.WaitForExit(10000); Say "STOPPED old bootloader pid $($r.Id): exited=$($r.HasExited)" }
else { Say "old bootloader pid $($r.Id) exited by itself when its child ended" }
if (-not ($w.HasExited -and $r.HasExited)) { Finish $false "the old copy didn't stop" }

# 4. the new copy must survive
Start-Sleep -Seconds $SurviveSeconds
$n.Refresh()
if ($n.HasExited) { Finish $false "the new copy (pid $($n.Id)) exited within $SurviveSeconds s after the old one was stopped (exit code $($n.ExitCode))" }
if ($n.StartTime.ToFileTimeUtc() -ne $nCreated) { Finish $false "the new copy's identity changed" }
Say "NEW COPY still running after $SurviveSeconds s: $(Describe $n)"
Finish $true "only the old copy was stopped; the new copy survived. Now grade with state.py (ACCEPTANCE-PLAN G9)."
