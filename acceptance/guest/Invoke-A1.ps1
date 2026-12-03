<#
.SYNOPSIS
  Checklist A1: run the audited test suite twice, unmodified, and record who ran it.

.DESCRIPTION
  Run 1 runs as a temporary *standard* user (created here, removed afterwards) through Task
  Scheduler, so it has no administrator token and no link privilege. Run 2 runs in the current,
  elevated session (link privilege available). Both use the exact command A1 names:
      python -m unittest discover -s tests -v
  with GITHUB_ACTIONS=1, from -Repo. Each run writes runN.log and runN-identity.txt (IS_ADMIN=0/1,
  whoami /groups) to -OutDir; acceptance/a1_grade.py grades them.

  Used both by .github/workflows/acceptance.yml and inside the Windows 10/11 VMs. Must be started
  from an elevated PowerShell (it creates the temporary user and runs run 2).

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
    throw "Start this from an elevated PowerShell: it creates a temporary standard user and runs run 2 elevated."
}

# No % signs: this line goes into a .cmd file, where % starts a variable.
$identityPy = "import ctypes; print('IS_ADMIN=' + str(int(bool(ctypes.windll.shell32.IsUserAnAdmin()))))"

function Write-RunScript([string] $n) {
    # A .cmd the run's user executes: identity first, then the exact A1 command, exit code last.
    $cmd = Join-Path $OutDir "run$n.cmd"
    @"
@echo off
set GITHUB_ACTIONS=1
set PYTHONIOENCODING=utf-8
cd /d "$Repo"
"$Python" -c "$identityPy" > "$OutDir\run$n-identity.txt" 2>&1
whoami /groups >> "$OutDir\run$n-identity.txt" 2>&1
"$Python" -m unittest discover -s tests -v > "$OutDir\run$n.log" 2>&1
echo %ERRORLEVEL% > "$OutDir\run$n.exit"
"@ | Set-Content -Path $cmd -Encoding ASCII
    return $cmd
}

function Invoke-Run2 {
    Write-Host "== A1 run 2 (elevated) =="
    $cmd = Write-RunScript "2"
    & cmd.exe /c "`"$cmd`""
    Write-Host ("run 2 exit code: " + (Get-Content (Join-Path $OutDir "run2.exit")).Trim())
}

function Invoke-Run1 {
    Write-Host "== A1 run 1 (temporary standard user) =="
    $user = "nsA1" + (Get-Random -Maximum 99999)
    $chars = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!#%+"
    $pw = -join (1..24 | ForEach-Object { $chars | Get-Random })
    $secure = ConvertTo-SecureString $pw -AsPlainText -Force
    New-LocalUser -Name $user -Password $secure -PasswordNeverExpires -AccountNeverExpires `
        -Description "Nestsweep A1 run 1 (temporary)" | Out-Null
    Add-LocalGroupMember -Group "Users" -Member $user -ErrorAction SilentlyContinue
    $task = "NestsweepA1Run1_$user"
    try {
        # The standard user needs to read the checkout and write logs and test scratch files there.
        & icacls $Repo /grant "${user}:(OI)(CI)M" /T /Q | Out-Null
        & icacls $OutDir /grant "${user}:(OI)(CI)M" /T /Q | Out-Null
        $cmd = Write-RunScript "1"
        $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$cmd`""
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes $TimeoutMinutes) `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        # RunLevel Limited: never the elevated token, even if the account were an administrator.
        Register-ScheduledTask -TaskName $task -Action $action -Settings $settings -User $user -Password $pw `
            -RunLevel Limited | Out-Null
        Start-ScheduledTask -TaskName $task
        $deadline = (Get-Date).AddMinutes($TimeoutMinutes + 2)
        do {
            Start-Sleep -Seconds 5
            $state = (Get-ScheduledTask -TaskName $task).State
        } while ($state -eq "Running" -and (Get-Date) -lt $deadline)
        Start-Sleep -Seconds 2
        if (-not (Test-Path (Join-Path $OutDir "run1.exit"))) {
            $info = Get-ScheduledTaskInfo -TaskName $task
            throw "run 1 didn't finish (task state $state, last result $($info.LastTaskResult))"
        }
        Write-Host ("run 1 exit code: " + (Get-Content (Join-Path $OutDir "run1.exit")).Trim())
    }
    finally {
        Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
        Remove-LocalUser -Name $user -ErrorAction SilentlyContinue
        $prof = Get-CimInstance Win32_UserProfile | Where-Object { $_.LocalPath -like "*\$user" }
        if ($prof) { $prof | Remove-CimInstance -ErrorAction SilentlyContinue }
    }
}

if ($Run -in "1", "both") { Invoke-Run1 }
if ($Run -in "2", "both") { Invoke-Run2 }
Write-Host "Logs in $OutDir. Grade with: python acceptance\a1_grade.py --run1 $OutDir\run1.log --run1-identity $OutDir\run1-identity.txt --run2 $OutDir\run2.log --run2-identity $OutDir\run2-identity.txt"
