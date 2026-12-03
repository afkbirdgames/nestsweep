<#
.SYNOPSIS
  Inside a TEST VM: register a harmless dummy program whose uninstaller leaves a folder and a
  Start Menu shortcut behind, for checklist section H (quarantine).

.DESCRIPTION
  -Scope User    (run as the standard test account) HKCU registration, folder under
                 %LOCALAPPDATA%\Programs, shortcut in the user's Start Menu -> per-user quarantine
  -Scope Machine (run elevated) HKLM registration, folder under Program Files, shortcut in the
                 all-users Start Menu -> machine quarantine
  The "uninstaller" only removes the registration, exactly like a sloppy real one, so Nestsweep
  then finds the folder and the shortcut as leftovers. Contents are a few small text files.
  -Remove deletes whatever of the fixture is left (registration, folder, shortcut).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [ValidateSet("User", "Machine")] [string] $Scope,
    [switch] $Remove
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "NsLabGuard.ps1")
$null = Assert-NsLabMachine          # lab VM or GitHub-hosted runner only
$name = if ($Scope -eq "User") { "NsAccept Tool" } else { "NsAccept Machine Tool" }
$key = if ($Scope -eq "User") { "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\NsAcceptUser" }
       else { "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\NsAcceptMachine" }
$dir = if ($Scope -eq "User") { Join-Path $env:LOCALAPPDATA "Programs\$name" }
       else { Join-Path $env:ProgramFiles $name }
$menu = if ($Scope -eq "User") { Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs" }
        else { Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs" }
$lnk = Join-Path $menu "$name.lnk"

if ($Remove) {
    Remove-Item $key -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $dir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $lnk -Force -ErrorAction SilentlyContinue
    Write-Host "Fixture removed ($Scope)."
    return
}

New-Item -ItemType Directory -Force -Path (Join-Path $dir "data") | Out-Null
"dummy program for Nestsweep acceptance testing" | Set-Content (Join-Path $dir "readme.txt")
1..3 | ForEach-Object { "settings $_" | Set-Content (Join-Path $dir "data\settings$_.ini") }
$uninst = Join-Path $dir "uninstall.cmd"
$regPath = $key -replace "^HKCU:", "HKCU" -replace "^HKLM:", "HKLM"
"@echo off`r`nreg delete `"$regPath`" /f >nul 2>&1`r`nexit /b 0" | Set-Content -Path $uninst -Encoding ASCII

New-Item -Path $key -Force | Out-Null
$props = @{ DisplayName = $name; Publisher = "afkbird acceptance"; DisplayVersion = "1.0.0";
            InstallLocation = $dir; UninstallString = "`"$uninst`""; NoModify = 1; NoRepair = 1 }
foreach ($k in $props.Keys) {
    $type = if ($props[$k] -is [int]) { "DWord" } else { "String" }
    New-ItemProperty -Path $key -Name $k -Value $props[$k] -PropertyType $type -Force | Out-Null
}

$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($lnk)
$s.TargetPath = Join-Path $env:SystemRoot "notepad.exe"
$s.Arguments = "`"" + (Join-Path $dir "readme.txt") + "`""
$s.Save()

Write-Host "Fixture ready ($Scope): '$name' installed in $dir, shortcut $lnk. Uninstall it from Nestsweep's Uninstaller page."
