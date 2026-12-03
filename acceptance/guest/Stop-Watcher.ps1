<#
.SYNOPSIS
  Checklist G9: terminate ONLY the old (watching) Nestsweep process during an update, leaving the
  new copy running. No VM reset is involved; this is a process-termination test.

.DESCRIPTION
  Nestsweep.exe is a one-file build: each copy is a bootloader process plus its Python child, both
  named Nestsweep.exe. During an update:
      old bootloader R  (parent: Explorer, not a Nestsweep process)
        └─ old child C  (the watcher; it started the new copy)
             └─ new bootloader N
                  └─ new child
  This stops exactly R and C (by PID, not as a tree, so N and its child keep running) and records
  what it did in -EvidenceFile. With -List it only shows the tree.

.EXAMPLE
  .\Stop-Watcher.ps1 -List
  .\Stop-Watcher.ps1 -EvidenceFile C:\accept\out\G9-stop.txt
#>
[CmdletBinding()]
param([string] $EvidenceFile, [switch] $List)
$ErrorActionPreference = "Stop"
$procs = @(Get-CimInstance Win32_Process -Filter "Name = 'Nestsweep.exe'" |
    Select-Object ProcessId, ParentProcessId, CreationDate, ExecutablePath)
$ids = $procs.ProcessId
$lines = $procs | Sort-Object CreationDate | ForEach-Object {
    "PID=$($_.ProcessId) PARENT=$($_.ParentProcessId) CREATED=$($_.CreationDate.ToString('o')) PATH=$($_.ExecutablePath)"
}
if ($List) { $lines; return }

$roots = @($procs | Where-Object { $ids -notcontains $_.ParentProcessId })
if ($roots.Count -ne 1) { throw "expected exactly one root Nestsweep process (the old copy), found $($roots.Count):`n$($lines -join "`n")" }
$r = $roots[0]
$c = @($procs | Where-Object { $_.ParentProcessId -eq $r.ProcessId })
if ($c.Count -ne 1) { throw "expected the old copy to have exactly one Python child, found $($c.Count)" }
$c = $c[0]
$new = @($procs | Where-Object { $_.ParentProcessId -eq $c.ProcessId })
if ($new.Count -lt 1) { throw "no new copy found under the old one: is an update actually in progress?" }

$out = @("BEFORE:") + $lines + @("STOPPING old child PID=$($c.ProcessId) and old bootloader PID=$($r.ProcessId)")
Stop-Process -Id $c.ProcessId -Force
Stop-Process -Id $r.ProcessId -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
$after = @(Get-CimInstance Win32_Process -Filter "Name = 'Nestsweep.exe'" | Sort-Object CreationDate |
    ForEach-Object { "PID=$($_.ProcessId) PARENT=$($_.ParentProcessId)" })
$out += @("AFTER:") + $after
$survivors = $after -join " "
if ($survivors -notmatch "PID=$($new[0].ProcessId)\b") { $out += "WARNING: the new copy is no longer running" }
if ($EvidenceFile) { $out | Set-Content -Path $EvidenceFile -Encoding ASCII }
$out
