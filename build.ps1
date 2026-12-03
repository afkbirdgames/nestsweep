# Builds dist\Nestsweep.exe. Run from this folder in PowerShell:  ./build.ps1
# Needs Python 3.11 (64-bit) from python.org or the Microsoft Store; uses an isolated .venv-build.
# Every step's exit code is checked, and dist\ is emptied first, so a failed build can never print
# a checksum for an older exe left over from a previous run.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Step([string]$what, [scriptblock]$run) {
    & $run
    if ($LASTEXITCODE -ne 0) { throw "Build failed while ${what} (exit code $LASTEXITCODE)" }
}

if (Get-Command py -ErrorAction SilentlyContinue) { $py = "py"; $pyArgs = @("-3.11") } else { $py = "python"; $pyArgs = @() }
if (-not (Test-Path .venv-build)) { Step "creating .venv-build" { & $py @pyArgs -m venv .venv-build } }
$vpy = ".\.venv-build\Scripts\python.exe"
Step "installing setuptools" { & $vpy -m pip install --require-hashes --no-deps -r requirements-bootstrap.lock }
Step "installing dependencies" { & $vpy -m pip install --require-hashes --no-build-isolation -r requirements-build.lock }
Step "collecting license notices" { & $vpy tools/gen_notices.py }

$start = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
if (Test-Path dist) { Remove-Item -Recurse -Force dist }
Step "running PyInstaller" { & $vpy -m PyInstaller --noconfirm --clean nestsweep.spec }

$exe = Join-Path $PSScriptRoot "dist\Nestsweep.exe"
# Exists, was written by this run, and carries this source's version number.
Step "checking the built exe" { & $vpy tools/check_release.py --exe $exe --since $start }
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
"Built $exe"
"SHA256 $hash"
"$hash  Nestsweep.exe" | Set-Content (Join-Path $PSScriptRoot "dist\Nestsweep.exe.sha256")
