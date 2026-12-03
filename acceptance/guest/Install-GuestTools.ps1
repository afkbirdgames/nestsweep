<#
.SYNOPSIS
  One-time setup inside a Windows 10/11 *test VM* (never on your own PC).

.DESCRIPTION
  Installs what the release checklist's VM sections need, then prepares the candidate checkout:
    * Python 3.11.9 for all users (A1 runs and the acceptance scripts), Git, GitHub CLI
    * Sysinternals Process Monitor and Process Explorer (E4, F1, H4 evidence)
    * x64dbg (G2, G5-G7, G10 breakpoints)
  Then clones the repository at the candidate commit and installs the hash-pinned lockfiles into
  the system Python, so both the admin and the temporary standard user can run the suite.

  Deliberately NOT done: turning on file-name extensions. G2 tests whether a person can follow
  docs/RECOVERY.md, and that includes showing extensions themselves.

  Run in an elevated PowerShell inside the VM:
    Set-ExecutionPolicy -Scope Process Bypass; .\Install-GuestTools.ps1
#>
[CmdletBinding()]
param(
    [string] $Candidate = "10aa1227bed97e3b98e841cfb0270de9b1410b8e",
    [string] $Root = "C:\accept"
)
$ErrorActionPreference = "Stop"
$missing = @()

function Install-Winget([string] $id, [string[]] $extra = @()) {
    Write-Host "== $id"
    & winget install --id $id --exact --silent --accept-package-agreements --accept-source-agreements @extra
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {   # 0x8A15002B: already installed
        $script:missing += $id
    }
}

Install-Winget "Python.Python.3.11" @("--version", "3.11.9", "--scope", "machine")
Install-Winget "Git.Git"
Install-Winget "GitHub.cli"
Install-Winget "Microsoft.Sysinternals.ProcessMonitor"
Install-Winget "Microsoft.Sysinternals.ProcessExplorer"
Install-Winget "x64dbg.x64dbg"

$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
$py = "C:\Program Files\Python311\python.exe"
if (-not (Test-Path $py)) { throw "Python 3.11 isn't at $py; install python-3.11.9-amd64.exe 'for all users' by hand." }
$ver = & $py -c "import sys; print('%d.%d.%d' % sys.version_info[:3])"
if ($ver -ne "3.11.9") { throw "Python is $ver; A1 expects 3.11.9 (the version the releases were built with)." }

New-Item -ItemType Directory -Force -Path $Root | Out-Null
$repo = Join-Path $Root "candidate"
if (-not (Test-Path $repo)) { & git clone https://github.com/afkbirdgames/nestsweep.git $repo }
& git -C $repo fetch origin $Candidate
& git -C $repo checkout --detach $Candidate
$head = & git -C $repo rev-parse HEAD
if ($head -ne $Candidate) { throw "checkout is $head, expected $Candidate" }
& $py -m pip install --require-hashes --no-deps -r (Join-Path $repo "requirements-bootstrap.lock")
& $py -m pip install --require-hashes --no-build-isolation -r (Join-Path $repo "requirements-build.lock")
# The acceptance tooling, next to (never inside) the candidate checkout.
$tooling = Join-Path $Root "tooling"
if (-not (Test-Path $tooling)) {
    & git -C $repo fetch origin release-acceptance
    & git -C $repo worktree add --detach $tooling FETCH_HEAD
}

# Keep the VM awake during long runs.
& powercfg /change standby-timeout-ac 0
& powercfg /change monitor-timeout-ac 0

if ($missing) {
    Write-Warning ("Not installed by winget (install by hand): " + ($missing -join ", "))
} else {
    Write-Host "Guest ready. Candidate $Candidate in $repo."
}
