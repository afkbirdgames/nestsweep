<#
.SYNOPSIS
  Checklist A1: run the audited test suite twice, unmodified, and record who ran it.

.DESCRIPTION
  Both runs execute as a temporary *standard* user (created here, removed afterwards) through Task
  Scheduler, so neither has an administrator token:
    run 1: as Windows is (no link privilege on a default client install);
    run 2: with Developer Mode switched on for the run, which lets a standard user create
           symbolic links. A1 allows "elevated or Developer Mode"; Developer Mode is used because
           the audited suite assumes a non-elevated user (install() correctly refuses an elevated
           caller, so an elevated run fails those tests). Developer Mode is restored afterwards.
  Both use the exact command A1 names:
      python -m unittest discover -s tests -v
  with GITHUB_ACTIONS=1, from -Repo. Each run writes runN.log and runN-identity.txt (IS_ADMIN=0/1,
  LINK_PRIV=0/1 from a real symlink attempt, whoami /groups) to -OutDir; a1_grade.py grades them.

  Used both by .github/workflows/acceptance.yml and inside the Windows 10/11 VMs. Must be started
  from an elevated PowerShell (it creates the temporary user and toggles Developer Mode).

.EXAMPLE
  .\Invoke-A1.ps1 -Repo C:\accept\candidate -OutDir C:\accept\out
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Repo,
    [Parameter(Mandatory)] [string] $OutDir,
    [string] $Python = (Get-Command python -ErrorAction Stop).Source,
    [ValidateSet("1", "2", "both")] [string] $Run = "both",
    [int] $TimeoutMinutes = 30
)
$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path $Repo).Path
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Start this from an elevated PowerShell: it creates a temporary standard user and toggles Developer Mode."
}

# Who the run really is: admin token or not, and whether it can create a symbolic link.
$identityPy = Join-Path $OutDir "identity.py"
@"
import ctypes, os, tempfile
print('IS_ADMIN=' + str(int(bool(ctypes.windll.shell32.IsUserAnAdmin()))))
d = tempfile.mkdtemp()
t = os.path.join(d, 't')
open(t, 'w').close()
try:
    os.symlink(t, os.path.join(d, 'l'))
    print('LINK_PRIV=1')
except OSError as e:
    print('LINK_PRIV=0 ' + repr(e))
"@ | Set-Content -Path $identityPy -Encoding ASCII

function Write-RunScript([string] $n) {
    # A .cmd the run's user executes: identity first, then the exact A1 command, exit code last.
    $cmd = Join-Path $OutDir "run$n.cmd"
    @"
@echo off
set GITHUB_ACTIONS=1
set PYTHONIOENCODING=utf-8
cd /d "$Repo"
"$Python" "$identityPy" > "$OutDir\run$n-identity.txt" 2>&1
whoami /groups >> "$OutDir\run$n-identity.txt" 2>&1
"$Python" -m unittest discover -s tests -v > "$OutDir\run$n.log" 2>&1
echo %ERRORLEVEL% > "$OutDir\run$n.exit"
"@ | Set-Content -Path $cmd -Encoding ASCII
    return $cmd
}

$devKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock"
function Set-DeveloperMode([object] $value) {
    if (-not (Test-Path $devKey)) { New-Item -Path $devKey -Force | Out-Null }
    if ($null -eq $value) { Remove-ItemProperty -Path $devKey -Name AllowDevelopmentWithoutDevLicense -ErrorAction SilentlyContinue }
    else { New-ItemProperty -Path $devKey -Name AllowDevelopmentWithoutDevLicense -PropertyType DWord -Value $value -Force | Out-Null }
}

function Invoke-Run2 {
    Write-Host "== A1 run 2 (temporary standard user, Developer Mode on) =="
    $before = (Get-ItemProperty -Path $devKey -Name AllowDevelopmentWithoutDevLicense -ErrorAction SilentlyContinue).AllowDevelopmentWithoutDevLicense
    try {
        Set-DeveloperMode 1
        Invoke-AsTempUser "2"
    } finally {
        Set-DeveloperMode $before
    }
}

function Set-BatchLogonRight([string] $sid, [bool] $grant) {
    # Password-based scheduled tasks need "Log on as a batch job". A new standard account doesn't
    # always have it, so the temporary user gets it for this run only; the original policy is put
    # back afterwards. Only ever done on a disposable machine (CI runner or test VM).
    $dir = Join-Path $env:TEMP ("a1-rights-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $dir | Out-Null
    try {
        $inf = Join-Path $dir "rights.inf"
        & secedit /export /cfg $inf /areas USER_RIGHTS /quiet | Out-Null
        $lines = Get-Content $inf
        $i = [Array]::FindIndex([string[]]$lines, [Predicate[string]]{ param($l) $l -match '^SeBatchLogonRight\s*=' })
        $entry = "*$sid"
        if ($grant) {
            if ($i -ge 0) { if ($lines[$i] -notmatch [regex]::Escape($entry)) { $lines[$i] = $lines[$i] + ",$entry" } }
            else {
                $p = [Array]::IndexOf([string[]]$lines, "[Privilege Rights]")
                $lines = $lines[0..$p] + @("SeBatchLogonRight = $entry") + $lines[($p + 1)..($lines.Count - 1)]
            }
        } elseif ($i -ge 0) {
            $lines[$i] = ($lines[$i] -replace (",?" + [regex]::Escape($entry)), "") -replace "=\s*,", "= "
        }
        Set-Content -Path $inf -Value $lines -Encoding Unicode
        & secedit /configure /db (Join-Path $dir "a1.sdb") /cfg $inf /areas USER_RIGHTS /quiet | Out-Null
    } finally {
        Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue
    }
}

function Invoke-Run1 {
    Write-Host "== A1 run 1 (temporary standard user) =="
    Invoke-AsTempUser "1"
}

function Invoke-AsTempUser([string] $n) {
    $user = "nsA1" + (Get-Random -Maximum 99999)
    $chars = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!#%+"
    $pw = -join (1..24 | ForEach-Object { $chars | Get-Random })
    $secure = ConvertTo-SecureString $pw -AsPlainText -Force
    New-LocalUser -Name $user -Password $secure -PasswordNeverExpires -AccountNeverExpires `
        -Description "Nestsweep A1 run $n (temporary)" | Out-Null
    Add-LocalGroupMember -Group "Users" -Member $user -ErrorAction SilentlyContinue
    $sid = (New-Object Security.Principal.NTAccount($user)).Translate([Security.Principal.SecurityIdentifier]).Value
    $task = "NestsweepA1Run${n}_$user"
    $exitFile = Join-Path $OutDir "run$n.exit"
    Remove-Item $exitFile -ErrorAction SilentlyContinue
    try {
        Set-BatchLogonRight $sid $true
        # The standard user needs to read the checkout and write logs and test scratch files there.
        & icacls $Repo /grant "${user}:(OI)(CI)M" /T /Q | Out-Null
        & icacls $OutDir /grant "${user}:(OI)(CI)M" /T /Q | Out-Null
        $cmd = Write-RunScript $n
        $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$cmd`""
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes $TimeoutMinutes) `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        # RunLevel Limited: never the elevated token, even if the account were an administrator.
        Register-ScheduledTask -TaskName $task -Action $action -Settings $settings -User $user -Password $pw `
            -RunLevel Limited | Out-Null
        Start-ScheduledTask -TaskName $task
        # Wait for the run's own exit file, not the task state: a task can still show "Ready" for a
        # moment after Start-ScheduledTask, before Task Scheduler has actually started it.
        $deadline = (Get-Date).AddMinutes($TimeoutMinutes + 2)
        while (-not (Test-Path $exitFile) -and (Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 5
            $info = Get-ScheduledTaskInfo -TaskName $task
            $state = (Get-ScheduledTask -TaskName $task).State
            if ($state -ne "Running" -and $info.LastTaskResult -notin 267011, 267009, 267045 -and
                    (Get-Date) -gt $info.LastRunTime.AddSeconds(20) -and -not (Test-Path $exitFile)) {
                break                       # it ran and ended without writing the exit file
            }
        }
        if (-not (Test-Path $exitFile)) {
            $info = Get-ScheduledTaskInfo -TaskName $task
            $diag = Join-Path $OutDir "run$n-task-diagnostics.txt"
            "state=$((Get-ScheduledTask -TaskName $task).State) lastResult=$($info.LastTaskResult) lastRun=$($info.LastRunTime)" |
                Set-Content $diag
            Get-ChildItem $OutDir | Format-Table -AutoSize | Out-String | Add-Content $diag
            throw "run $n didn't finish (last result $($info.LastTaskResult)); see $diag"
        }
        Write-Host ("run $n exit code: " + (Get-Content $exitFile).Trim())
    }
    finally {
        Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
        Set-BatchLogonRight $sid $false
        Remove-LocalUser -Name $user -ErrorAction SilentlyContinue
        $prof = Get-CimInstance Win32_UserProfile | Where-Object { $_.LocalPath -like "*\$user" }
        if ($prof) { $prof | Remove-CimInstance -ErrorAction SilentlyContinue }
    }
}

if ($Run -in "1", "both") { Invoke-Run1 }
if ($Run -in "2", "both") { Invoke-Run2 }
Write-Host "Logs in $OutDir. Grade with: python acceptance\a1_grade.py --run1 $OutDir\run1.log --run1-identity $OutDir\run1-identity.txt --run2 $OutDir\run2.log --run2-identity $OutDir\run2-identity.txt"
