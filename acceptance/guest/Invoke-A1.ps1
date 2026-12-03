<#
.SYNOPSIS
  Checklist A1: run the audited test suite twice, unmodified, and record the evidence a1_grade.py
  needs: log, exit code, identity and complete test inventory for each run.

.DESCRIPTION
  Runs only on a verified lab VM or a GitHub-hosted runner (NsLabGuard.ps1). Both runs execute as a
  temporary *standard* user through Task Scheduler (RunLevel Limited), so neither has an
  administrator token:
    run 1: Developer Mode explicitly OFF, so a standard user can't create symbolic links;
    run 2: Developer Mode ON, which lets the standard user create them. A1 allows "elevated or
           Developer Mode"; Developer Mode is used because the audited suite assumes a
           non-elevated user (install() correctly refuses an elevated caller).
  Each run executes, in its own user context:
      identity probe     -> runN-identity.txt   IS_ADMIN, LINK_PRIV/LINK_ERR, JUNCTION_PRIV/JUNCTION_ERR, CANDIDATE
      a1_inventory.py    -> runN-inventory.txt  every test id discovery loads
      python -m unittest discover -s tests -v   -> runN.log   (the exact command A1 names)
      exit code          -> runN.exit
  Everything this changes is put back and checked afterwards: Developer Mode (its original value,
  or absent), the temporary user and its profile, the scheduled task, the batch-logon right, and
  the ACL entries granted on -Repo and -OutDir. If any of that can't be verified, the script fails.

  Start it from an elevated PowerShell.

.EXAMPLE
  .\Invoke-A1.ps1 -Repo C:\accept\candidate -OutDir C:\accept\out\a1 -ExpectedCandidate 049d745a836683aa43a644962765544facabd9d1
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Repo,
    [Parameter(Mandatory)] [string] $OutDir,
    [Parameter(Mandatory)] [ValidatePattern('^[0-9a-f]{40}$')] [string] $ExpectedCandidate,
    [string] $Python = (Get-Command python -ErrorAction Stop).Source,
    [int] $TimeoutMinutes = 30
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "NsLabGuard.ps1")
Write-Host ("Machine: " + (Assert-NsLabMachine))

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Start this from an elevated PowerShell: it creates a temporary standard user and sets Developer Mode."
}
$Repo = (Resolve-Path $Repo).Path
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path
Get-ChildItem $OutDir -Filter "run*" -ErrorAction SilentlyContinue | Remove-Item -Force   # no stale evidence

# The checkout must be the expected candidate (commit zip marker in VMs, git in CI).
$marker = Join-Path $Repo "COMMIT_SHA.txt"
$candidate = if (Test-Path $marker) { (Get-Content $marker -Raw).Trim() } else { (& git -C $Repo rev-parse HEAD).Trim() }
if ($candidate -ne $ExpectedCandidate) { throw "the checkout is $candidate, expected $ExpectedCandidate" }

$tooling = Split-Path $PSScriptRoot -Parent                 # ...\acceptance
$identityPy = Join-Path $OutDir "identity.py"
@"
import ctypes, os, tempfile, _winapi
def err(e):
    return str(getattr(e, 'winerror', None) or getattr(e, 'errno', '') or '')
print('IS_ADMIN=' + str(int(bool(ctypes.windll.shell32.IsUserAnAdmin()))))
print('CANDIDATE=' + os.environ.get('NSLAB_CANDIDATE', ''))
d = tempfile.mkdtemp()
t = os.path.join(d, 't')
os.mkdir(t)
try:
    os.symlink(t, os.path.join(d, 'l'), target_is_directory=True)
    print('LINK_PRIV=1'); print('LINK_ERR=')
except OSError as e:
    print('LINK_PRIV=0'); print('LINK_ERR=' + err(e)); print('LINK_DETAIL=' + repr(e))
try:
    _winapi.CreateJunction(t, os.path.join(d, 'j'))
    print('JUNCTION_PRIV=1'); print('JUNCTION_ERR=')
except OSError as e:
    print('JUNCTION_PRIV=0'); print('JUNCTION_ERR=' + err(e)); print('JUNCTION_DETAIL=' + repr(e))
"@ | Set-Content -Path $identityPy -Encoding ASCII

function Write-RunScript([string] $n) {
    $cmd = Join-Path $OutDir "run$n.cmd"
    @"
@echo off
set GITHUB_ACTIONS=1
set PYTHONIOENCODING=utf-8
set NSLAB_CANDIDATE=$candidate
cd /d "$Repo"
"$Python" "$identityPy" > "$OutDir\run$n-identity.txt" 2>&1
whoami /groups >> "$OutDir\run$n-identity.txt" 2>&1
"$Python" "$tooling\a1_inventory.py" --repo "$Repo" --out "$OutDir\run$n-inventory.txt" > "$OutDir\run$n-inventory.log" 2>&1
"$Python" -m unittest discover -s tests -v > "$OutDir\run$n.log" 2>&1
echo %ERRORLEVEL% > "$OutDir\run$n.exit"
"@ | Set-Content -Path $cmd -Encoding ASCII
    return $cmd
}

$script:CleanupErrors = @()
function Note-Cleanup([string] $what) { $script:CleanupErrors += $what; Write-Warning $what }

# ---- Developer Mode: remembered once, restored once, verified
$devKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock"
$devName = "AllowDevelopmentWithoutDevLicense"
function Get-DeveloperMode { (Get-ItemProperty -Path $devKey -Name $devName -ErrorAction SilentlyContinue).$devName }
function Set-DeveloperMode([object] $value) {
    if (-not (Test-Path $devKey)) { New-Item -Path $devKey -Force | Out-Null }
    if ($null -eq $value) { Remove-ItemProperty -Path $devKey -Name $devName -ErrorAction SilentlyContinue }
    else { New-ItemProperty -Path $devKey -Name $devName -PropertyType DWord -Value $value -Force | Out-Null }
    if ("$(Get-DeveloperMode)" -ne "$value") { throw "couldn't set Developer Mode to '$value'" }
}

# ---- "Log on as a batch job" for the temporary user, with exit codes and the result checked
function Invoke-Secedit([string[]] $a) {
    & secedit @a /quiet | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "secedit $($a[0]) failed with exit code $LASTEXITCODE" }
}
function Get-BatchLogonLine([string] $dir) {
    $inf = Join-Path $dir "r.inf"
    Invoke-Secedit @("/export", "/cfg", $inf, "/areas", "USER_RIGHTS")
    return @(Get-Content $inf)
}
function Test-Holder([string] $token, [string] $sid, [string] $user) {
    # secedit lists an account as *SID or by name (COMPUTER\name or name)
    $t = $token.Trim()
    return $t -ieq "*$sid" -or $t -ieq $user -or $t -ieq "$env:COMPUTERNAME\$user"
}
function Test-BatchLogonRight([string] $sid, [string] $user) {
    $dir = Join-Path $env:TEMP ("a1-rights-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $dir | Out-Null
    try {
        $line = Get-BatchLogonLine $dir | Where-Object { $_ -match '^SeBatchLogonRight\s*=' } | Select-Object -First 1
        if (-not $line) { return $false }
        return [bool](($line -replace '^SeBatchLogonRight\s*=', '').Split(",") | Where-Object { Test-Holder $_ $sid $user })
    } finally { Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue }
}
function Set-BatchLogonRight([string] $sid, [string] $user, [bool] $grant) {
    $dir = Join-Path $env:TEMP ("a1-rights-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $dir | Out-Null
    try {
        $lines = Get-BatchLogonLine $dir
        $i = [Array]::FindIndex([string[]]$lines, [Predicate[string]]{ param($l) $l -match '^SeBatchLogonRight\s*=' })
        $holders = if ($i -ge 0) { @(($lines[$i] -replace '^SeBatchLogonRight\s*=', '').Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ }) } else { @() }
        $others = @($holders | Where-Object { -not (Test-Holder $_ $sid $user) })
        $new = "SeBatchLogonRight = " + ((@($others) + $(if ($grant) { @("*$sid") } else { @() })) -join ",")
        if ($i -ge 0) { $lines[$i] = $new }
        else {
            $p = [Array]::IndexOf([string[]]$lines, "[Privilege Rights]")
            if ($p -lt 0) { throw "secedit export has no [Privilege Rights] section" }
            $lines = $lines[0..$p] + @($new) + $lines[($p + 1)..($lines.Count - 1)]
        }
        $inf = Join-Path $dir "rights.inf"
        Set-Content -Path $inf -Value $lines -Encoding Unicode
        Invoke-Secedit @("/configure", "/db", (Join-Path $dir "a1.sdb"), "/cfg", $inf, "/areas", "USER_RIGHTS")
    } finally {
        Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue
    }
    if ((Test-BatchLogonRight $sid $user) -ne $grant) { throw "the batch-logon right for $user ($sid) isn't $(if ($grant) {'granted'} else {'removed'})" }
}

# ---- ACL entries for the temporary user on the checkout and output folder
function Grant-Folder([string] $path, [string] $sid) {
    & icacls $path /grant "*${sid}:(OI)(CI)M" /T /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls /grant on $path failed ($LASTEXITCODE)" }
}
function Revoke-Folder([string] $path, [string] $sid, [string] $user) {
    & icacls $path /remove:g "*$sid" /T /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { Note-Cleanup "icacls /remove on $path failed ($LASTEXITCODE)"; return }
    $left = & icacls $path /T /Q 2>$null | Select-String -SimpleMatch -Pattern $sid, "\${user}:"
    if ($left) { Note-Cleanup "ACL entries for $user ($sid) remain under $path" }
}

function Invoke-AsTempUser([string] $n) {
    $user = "nsA1" + (Get-Random -Maximum 99999)
    $chars = [char[]]"ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!#%+"
    $pw = -join (1..24 | ForEach-Object { $chars | Get-Random })
    New-LocalUser -Name $user -Password (ConvertTo-SecureString $pw -AsPlainText -Force) -PasswordNeverExpires `
        -AccountNeverExpires -Description "Nestsweep A1 run $n (temporary)" | Out-Null
    $sid = (New-Object Security.Principal.NTAccount($user)).Translate([Security.Principal.SecurityIdentifier]).Value
    $task = "NestsweepA1Run${n}_$user"
    $exitFile = Join-Path $OutDir "run$n.exit"
    $granted = @()
    try {
        Add-LocalGroupMember -Group "Users" -Member $user -ErrorAction SilentlyContinue
        Set-BatchLogonRight $sid $user $true
        foreach ($p in $Repo, $OutDir) { Grant-Folder $p $sid; $granted += $p }
        $cmd = Write-RunScript $n
        $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$cmd`""
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes $TimeoutMinutes) `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        # RunLevel Limited: never the elevated token.
        Register-ScheduledTask -TaskName $task -Action $action -Settings $settings -User $user -Password $pw `
            -RunLevel Limited | Out-Null
        Start-ScheduledTask -TaskName $task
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
            throw "run $n didn't finish (task state $((Get-ScheduledTask -TaskName $task).State), last result $($info.LastTaskResult))"
        }
        Write-Host ("run $n exit code: " + (Get-Content $exitFile).Trim())
    }
    finally {
        Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
        if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) { Note-Cleanup "scheduled task $task remains" }
        foreach ($p in $granted) { Revoke-Folder $p $sid $user }
        try { Set-BatchLogonRight $sid $user $false } catch { Note-Cleanup "batch-logon right: $_" }
        Remove-LocalUser -Name $user -ErrorAction SilentlyContinue
        if (Get-LocalUser -Name $user -ErrorAction SilentlyContinue) { Note-Cleanup "temporary user $user remains" }
        $prof = Get-CimInstance Win32_UserProfile | Where-Object { $_.SID -eq $sid }
        if ($prof) { $prof | Remove-CimInstance -ErrorAction SilentlyContinue }
        if (Get-CimInstance Win32_UserProfile | Where-Object { $_.SID -eq $sid }) { Note-Cleanup "profile of $user remains" }
    }
}

$devBefore = Get-DeveloperMode
Write-Host "Developer Mode before: $(if ($null -eq $devBefore) { '(not set)' } else { $devBefore })"
try {
    Write-Host "== A1 run 1 (temporary standard user, Developer Mode off) =="
    Set-DeveloperMode 0
    Invoke-AsTempUser "1"
    Write-Host "== A1 run 2 (temporary standard user, Developer Mode on) =="
    Set-DeveloperMode 1
    Invoke-AsTempUser "2"
}
finally {
    try { Set-DeveloperMode $devBefore } catch { Note-Cleanup "Developer Mode wasn't restored to '$devBefore': $_" }
}
if ($script:CleanupErrors) {
    throw "A1 ran, but cleanup isn't verified: $($script:CleanupErrors -join '; ')"
}
Write-Host "Cleanup verified (Developer Mode, user, profile, task, batch-logon right, ACLs)."
Write-Host "Evidence in $OutDir. Grade with: python acceptance\a1_grade.py --dir $OutDir"
