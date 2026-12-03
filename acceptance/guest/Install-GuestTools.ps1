<#
.SYNOPSIS
  One-time setup INSIDE a Nestsweep test VM (never on your own PC). Started by
  acceptance\host\New-NsLabVM.ps1 as the VM's built-in Administrator; can also be run by hand from
  an elevated PowerShell in the VM.

.DESCRIPTION
  Downloads directly from the publishers (no winget, no Git needed), checks signatures where the
  publisher signs, and prepares C:\accept:
    Python 3.11.9 for all users          python.org (Authenticode: Python Software Foundation)
    Process Monitor / Process Explorer   download.sysinternals.com (Authenticode: Microsoft)
    x64dbg                               latest snapshot from github.com/x64dbg/x64dbg (unsigned)
    candidate source at -Candidate       codeload.github.com zip of that exact commit
    acceptance tooling at -Tooling       codeload.github.com zip of that exact commit
  then installs the candidate's hash-pinned lockfiles into the system Python, so the admin and the
  standard test users run the same packages.

  Deliberately NOT done: turning on file-name extensions. Checklist G2 tests whether a person can
  follow docs/RECOVERY.md, and that includes showing extensions themselves.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Candidate,
    [Parameter(Mandatory)] [string] $Tooling,
    [string] $Root = "C:\accept"
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "NsLabGuard.ps1")
$null = Assert-NsLabMachine          # lab VM or GitHub-hosted runner only
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
foreach ($sha in $Candidate, $Tooling) { if ($sha -notmatch '^[0-9a-f]{40}$') { throw "commit ids must be full 40-character SHAs: $sha" } }
$dl = Join-Path $Root "downloads"; $tools = Join-Path $Root "tools"
New-Item -ItemType Directory -Force -Path $Root, $dl, $tools, (Join-Path $Root "out") | Out-Null

function Get-File([string] $url, [string] $name) {
    $p = Join-Path $dl $name
    if (-not (Test-Path $p)) { Write-Host "Downloading $url"; Invoke-WebRequest -Uri $url -OutFile $p -UseBasicParsing }
    return $p
}
function Assert-Signed([string] $path, [string] $signer) {
    $s = Get-AuthenticodeSignature $path
    if ($s.Status -ne "Valid" -or $s.SignerCertificate.Subject -notmatch [regex]::Escape($signer)) {
        throw "$path isn't validly signed by $signer (status $($s.Status), signer $($s.SignerCertificate.Subject))"
    }
}
function Expand-Commit([string] $sha, [string] $target) {
    if (Test-Path $target) { Remove-Item -Recurse -Force $target }
    $zip = Get-File "https://codeload.github.com/afkbirdgames/nestsweep/zip/$sha" "nestsweep-$sha.zip"
    $tmp = Join-Path $dl "x-$sha"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Expand-Archive $zip $tmp
    $top = @(Get-ChildItem $tmp -Directory)
    if ($top.Count -ne 1 -or $top[0].Name -ne "nestsweep-$sha") { throw "unexpected archive layout for $sha" }
    Move-Item $top[0].FullName $target
    "$sha" | Set-Content (Join-Path $target "COMMIT_SHA.txt")
}

# ---- Python 3.11.9 (the version every release so far was built with)
$py = "C:\Program Files\Python311\python.exe"
if (-not (Test-Path $py)) {
    $inst = Get-File "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe" "python-3.11.9-amd64.exe"
    Assert-Signed $inst "Python Software Foundation"
    $p = Start-Process $inst -ArgumentList "/quiet InstallAllUsers=1 PrependPath=1 Include_test=0 Include_launcher=1" -Wait -PassThru
    if ($p.ExitCode -ne 0) { throw "Python installer exited $($p.ExitCode)" }
}
$ver = & $py -c "import sys; print('.'.join(map(str, sys.version_info[:3])))"
if ($ver -ne "3.11.9") { throw "Python is $ver; expected 3.11.9" }

# ---- Sysinternals
foreach ($z in "ProcessMonitor", "ProcessExplorer") {
    $zip = Get-File "https://download.sysinternals.com/files/$z.zip" "$z.zip"
    Expand-Archive $zip (Join-Path $tools $z) -Force
}
Assert-Signed (Join-Path $tools "ProcessMonitor\Procmon64.exe") "Microsoft"
Assert-Signed (Join-Path $tools "ProcessExplorer\procexp64.exe") "Microsoft"

# ---- x64dbg (latest snapshot; the project doesn't Authenticode-sign its builds)
try {
    $rel = Invoke-RestMethod "https://api.github.com/repos/x64dbg/x64dbg/releases/latest" -Headers @{ "User-Agent" = "nslab" }
    $asset = $rel.assets | Where-Object { $_.name -like "snapshot_*.zip" } | Select-Object -First 1
    if (-not $asset) { throw "no snapshot asset" }
    $zip = Get-File $asset.browser_download_url $asset.name
    Expand-Archive $zip (Join-Path $tools "x64dbg") -Force
} catch {
    Write-Warning "x64dbg wasn't downloaded ($_). Get it by hand from https://github.com/x64dbg/x64dbg/releases (needed for G2, G5-G7, G10)."
}

# ---- candidate and tooling, each exactly at its commit
Expand-Commit $Candidate (Join-Path $Root "candidate")
Expand-Commit $Tooling (Join-Path $Root "tooling")
$repo = Join-Path $Root "candidate"
& $py -m pip install --require-hashes --no-deps -r (Join-Path $repo "requirements-bootstrap.lock")
if ($LASTEXITCODE -ne 0) { throw "bootstrap lockfile install failed" }
& $py -m pip install --require-hashes --no-build-isolation -r (Join-Path $repo "requirements-build.lock")
if ($LASTEXITCODE -ne 0) { throw "build lockfile install failed" }

# ---- keep the VM awake; let the standard test user write evidence
& powercfg /change standby-timeout-ac 0
& powercfg /change monitor-timeout-ac 0
& icacls (Join-Path $Root "out") /grant "Users:(OI)(CI)M" /Q | Out-Null

Write-Host "Guest ready: candidate $Candidate, tooling $Tooling, Python $ver."
