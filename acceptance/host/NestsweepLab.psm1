<#
  Host-side control of the Nestsweep test VMs through Oracle VirtualBox's VBoxManage.

  Safety:
    * Bound to one VM by its UUID. New-NsLabVM.ps1 records the UUID, config file and the pinned
      candidate/tooling commits in <lab>\NsLab-<OS>\lab-vm.json. Use-NsLab loads that record, and
      every operation re-checks that VBoxManage still reports the same UUID, name and config file
      under a folder named NestsweepLab, then addresses the VM by UUID, never by name.
    * Isolated: before every operation the VM must have clipboard sharing and drag-and-drop
      disabled and no shared folders (destructive rows run with nothing shared with your PC).
    * Pinned: this host checkout must be the tooling commit the VM was built with, and the guest
      must report the same tooling and lab marker (C:\ProgramData\NsLab\lab-vm.txt = VM UUID).
    * Nothing here runs Nestsweep, changes files or alters settings on the host itself.

    Import-Module .\acceptance\host\NestsweepLab.psm1
    Use-NsLab NsLab-Win11
    Save-NsLabSnapshot "with-1.0.5"
    Invoke-NsLabHardReset                       # a power cut: VBoxManage controlvm poweroff, then start
    Get-NsLabState -Folder C:\Users\tester\Apps -OutFile .\evidence\win11\D3.json
#>
$script:Lab = $null
$script:VBox = $null

function Get-VBoxManage {
    if ($script:VBox) { return $script:VBox }
    foreach ($p in @("$env:ProgramFiles\Oracle\VirtualBox\VBoxManage.exe",
                     "${env:ProgramFiles(x86)}\Oracle\VirtualBox\VBoxManage.exe")) {
        if (Test-Path $p) { $script:VBox = $p; return $p }
    }
    throw "VBoxManage.exe not found: install VirtualBox (see docs/LAB-SETUP.md)."
}

function Invoke-VBox {
    param([Parameter(Mandatory)] [string[]] $Arguments, [switch] $AllowFail)
    $out = & (Get-VBoxManage) @Arguments 2>&1
    if ($LASTEXITCODE -ne 0 -and -not $AllowFail) {
        throw "VBoxManage $($Arguments[0]) $($Arguments[1]) failed ($LASTEXITCODE): $($out -join "`n")"
    }
    return $out
}

function Get-VmInfo([string] $id) {
    $info = @{}
    foreach ($l in (Invoke-VBox @("showvminfo", $id, "--machinereadable"))) {
        if ("$l" -match '^"?([^"=]+)"?="?(.*?)"?$') {
            $v = $Matches[2]
            if ($v.Contains('\\')) { $v = $v -replace '\\(.)', '$1' }   # VirtualBox 6.1+ escapes \ and " here
            $info[$Matches[1]] = $v
        }
    }
    return $info
}

function Get-HostToolingSha {
    $root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
    $head = (& git -C $root rev-parse HEAD 2>$null)
    if ($LASTEXITCODE -ne 0) { throw "this tooling folder isn't a git checkout: clone it as docs/LAB-SETUP.md says" }
    if (& git -C $root status --porcelain --untracked-files=no) { throw "this tooling checkout has local changes; it must be exactly the pinned commit" }
    return "$head".Trim()
}

function Assert-NsLabVm {
    <# Re-checks identity and isolation before every operation. #>
    if (-not $script:Lab) { throw "Call Use-NsLab first." }
    $r = $script:Lab.Record
    $i = Get-VmInfo $r.Uuid
    if ($i["UUID"] -ne $r.Uuid -or $i["name"] -ne $r.Name -or $i["CfgFile"] -ne $r.CfgFile) {
        throw "Refusing: VirtualBox reports UUID $($i['UUID']) name $($i['name']) config $($i['CfgFile']), not the lab VM recorded in lab-vm.json."
    }
    $bad = @()
    if ($i["clipboard"] -ne "disabled") { $bad += "clipboard sharing is '$($i['clipboard'])'" }
    if ($i["draganddrop"] -ne "disabled") { $bad += "drag-and-drop is '$($i['draganddrop'])'" }
    if ($i.Keys | Where-Object { $_ -like "SharedFolder*" }) { $bad += "it has shared folders" }
    if ($bad) {
        throw ("Refusing: the lab VM must share nothing with this PC, but " + ($bad -join ", ") +
               ". Fix with: VBoxManage modifyvm $($r.Uuid) --clipboard-mode disabled --drag-and-drop disabled (and remove shared folders), while it's powered off.")
    }
    return $i
}

function Use-NsLab {
    param([Parameter(Mandatory)] [string] $Name, [string] $LabRoot = "D:\NestsweepLab")
    if ($Name -notmatch '^NsLab-[A-Za-z0-9]+$') { throw "Refusing: lab VMs are named NsLab-* (got $Name)." }
    if ($LabRoot -notmatch '\\NestsweepLab$') { throw "Refusing: the lab folder must be named NestsweepLab (got $LabRoot)." }
    $dir = Join-Path $LabRoot $Name
    $recFile = Join-Path $dir "lab-vm.json"
    if (-not (Test-Path $recFile)) { throw "No lab record at $recFile (created by New-NsLabVM.ps1)." }
    $rec = Get-Content $recFile -Raw | ConvertFrom-Json
    if ($rec.Name -ne $Name -or $rec.Uuid -notmatch '^[0-9a-f-]{36}$' -or
            -not "$($rec.CfgFile)".StartsWith($dir + "\", [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing: $recFile doesn't describe a VM stored in $dir."
    }
    $hostSha = Get-HostToolingSha
    if ($hostSha -ne $rec.ToolingSha) {
        throw "Refusing: this tooling checkout is $hostSha, but $Name was built with tooling $($rec.ToolingSha). Run: git -C $(Resolve-Path (Join-Path $PSScriptRoot '..\..')) checkout $($rec.ToolingSha)"
    }
    $credFile = Join-Path $dir "lab-credentials.xml"
    if (-not (Test-Path $credFile)) { throw "No lab credentials at $credFile (created by New-NsLabVM.ps1)." }
    $script:Lab = @{ Name = $Name; Folder = $dir; Record = $rec; Creds = Import-Clixml $credFile }
    Assert-NsLabVm | Out-Null
    Write-Host "Using $Name, UUID $($rec.Uuid); candidate $($rec.CandidateSha); tooling $($rec.ToolingSha)"
}

function Get-LabPassword([string] $which) {
    $sec = $script:Lab.Creds[$which]
    [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
}

function Get-NsLabRunState { (Assert-NsLabVm)["VMState"] }

function Invoke-GuestCmd([string] $Line, [int] $TimeoutMs = 20000) {
    Invoke-VBox @("guestcontrol", $script:Lab.Record.Uuid, "run", "--exe", "C:\Windows\System32\cmd.exe",
                  "--username", "Administrator", "--password", (Get-LabPassword "Administrator"),
                  "--wait-stdout", "--timeout", "$TimeoutMs", "--", "cmd.exe", "/c", $Line) -AllowFail
}

function Wait-NsLabGuest {
    <# Until Guest Additions answer and the Administrator can run a command; then (unless
       -NoGuestChecks, used only while New-NsLabVM.ps1 is still setting the guest up) the guest's
       lab marker must name this VM's UUID and its tooling must be the pinned commit. #>
    param([int] $TimeoutSeconds = 900, [switch] $NoGuestChecks)
    Assert-NsLabVm | Out-Null
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        $r = Invoke-GuestCmd "echo ready"
        if ($LASTEXITCODE -eq 0 -and ($r -join "") -match "ready") { $ready = $true; Start-Sleep -Seconds 10; break }
        Start-Sleep -Seconds 10
    }
    if (-not $ready) { throw "the guest didn't become ready within $TimeoutSeconds s" }
    if ($NoGuestChecks) { return }
    $marker = (Invoke-GuestCmd "type C:\ProgramData\NsLab\lab-vm.txt") -join "`n"
    if ($marker -notmatch "NSLAB_VM_UUID=$([regex]::Escape($script:Lab.Record.Uuid))") {
        throw "Refusing: the guest's lab marker doesn't name this VM ($($script:Lab.Record.Uuid)): $marker"
    }
    $tooling = ((Invoke-GuestCmd "type C:\accept\tooling\COMMIT_SHA.txt") -join "").Trim()
    if ($tooling -ne $script:Lab.Record.ToolingSha) {
        throw "Refusing: the guest's tooling is '$tooling', not the pinned $($script:Lab.Record.ToolingSha)."
    }
}

function Start-NsLab([switch] $Headless) {
    if ((Get-NsLabRunState) -ne "running") {
        Invoke-VBox @("startvm", $script:Lab.Record.Uuid, "--type", $(if ($Headless) { "headless" } else { "gui" })) | Out-Null
    }
    Wait-NsLabGuest
}

function Save-NsLabSnapshot([Parameter(Mandatory)] [string] $Name, [string] $Description = "") {
    Assert-NsLabVm | Out-Null
    Invoke-VBox @("snapshot", $script:Lab.Record.Uuid, "take", $Name, "--description", $Description) | Out-Null
}

function Restore-NsLabSnapshot([Parameter(Mandatory)] [string] $Name, [switch] $Headless) {
    if ((Get-NsLabRunState) -in "running", "paused") {
        Invoke-VBox @("controlvm", $script:Lab.Record.Uuid, "poweroff") | Out-Null
        Start-Sleep -Seconds 3
    }
    Invoke-VBox @("snapshot", $script:Lab.Record.Uuid, "restore", $Name) | Out-Null
    Start-NsLab -Headless:$Headless         # re-checks isolation: a snapshot carries its own settings
}

function Invoke-NsLabHardReset([switch] $Headless) {
    <# A power cut, not a shutdown: the VM is switched off with no chance to flush or close
       anything (VBoxManage controlvm poweroff), then started again. #>
    Assert-NsLabVm | Out-Null
    Invoke-VBox @("controlvm", $script:Lab.Record.Uuid, "poweroff") | Out-Null
    Start-Sleep -Seconds 3
    Start-NsLab -Headless:$Headless
}

function Invoke-NsLabGuest {
    <# Run a program in the guest as the VM's built-in Administrator (elevated; UAC doesn't filter
       that account), or as the standard test user with -AsTester. Returns its output. #>
    param([Parameter(Mandatory)] [string] $Exe, [string[]] $Arguments = @(), [switch] $AsTester,
          [switch] $NoWait, [int] $TimeoutSeconds = 3600)
    Assert-NsLabVm | Out-Null
    $user = if ($AsTester) { "tester" } else { "Administrator" }
    $a = @("guestcontrol", $script:Lab.Record.Uuid, "run", "--exe", $Exe, "--username", $user,
           "--password", (Get-LabPassword $user), "--timeout", ([string]($TimeoutSeconds * 1000)))
    if (-not $NoWait) { $a += @("--wait-stdout", "--wait-stderr") }
    $a += @("--", (Split-Path $Exe -Leaf)) + $Arguments
    Invoke-VBox $a
}

function Invoke-NsLabPowerShell([Parameter(Mandatory)] [string] $Command, [switch] $AsTester, [switch] $NoWait) {
    Invoke-NsLabGuest -Exe "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" `
        -Arguments @("-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $Command) -AsTester:$AsTester -NoWait:$NoWait
}

function Copy-NsLabToGuest([string] $HostPath, [string] $GuestDirectory) {
    Assert-NsLabVm | Out-Null
    Invoke-VBox @("guestcontrol", $script:Lab.Record.Uuid, "mkdir", "--parents", $GuestDirectory, "--username", "Administrator",
                  "--password", (Get-LabPassword "Administrator")) -AllowFail | Out-Null
    Invoke-VBox @("guestcontrol", $script:Lab.Record.Uuid, "copyto", "--username", "Administrator",
                  "--password", (Get-LabPassword "Administrator"), "--target-directory", $GuestDirectory, $HostPath) | Out-Null
}

function Copy-NsLabFromGuest([string] $GuestPath, [string] $HostDirectory) {
    Assert-NsLabVm | Out-Null
    New-Item -ItemType Directory -Force -Path $HostDirectory | Out-Null
    Invoke-VBox @("guestcontrol", $script:Lab.Record.Uuid, "copyfrom", "--username", "Administrator",
                  "--password", (Get-LabPassword "Administrator"), "--target-directory", $HostDirectory, $GuestPath) | Out-Null
}

function Get-NsLabState {
    <# acceptance/state.py snapshot of the install folder, update records and quarantine, written by
       state.py itself (UTF-8, no BOM) and copied back to the host. Changes nothing in the guest. #>
    param([Parameter(Mandatory)] [string] $Folder, [Parameter(Mandatory)] [string] $OutFile)
    $name = "state-" + [guid]::NewGuid().ToString("N") + ".json"
    # Run as the tester so %LOCALAPPDATA% is the tester's (where Nestsweep keeps its records).
    # Throws if state.py exits non-zero (guestcontrol returns the guest's exit code).
    Invoke-NsLabPowerShell -AsTester ("& 'C:\Program Files\Python311\python.exe' 'C:\accept\tooling\acceptance\state.py' " +
        "snapshot --folder '$Folder' --out 'C:\accept\out\$name'; exit `$LASTEXITCODE") | Out-Null
    $tmp = Join-Path $env:TEMP "nslab-state"
    Copy-NsLabFromGuest "C:\accept\out\$name" $tmp
    New-Item -ItemType Directory -Force -Path (Split-Path $OutFile) | Out-Null
    Move-Item -Force (Join-Path $tmp $name) $OutFile
}

function Invoke-NsLabA1 {
    <# Checklist A1 inside the VM: both runs (Invoke-A1.ps1), evidence copied back and graded. #>
    param([Parameter(Mandatory)] [string] $HostOutDir, [string] $Python = "C:\Program Files\Python311\python.exe")
    try {
        Invoke-NsLabPowerShell ("& 'C:\accept\tooling\acceptance\guest\Invoke-A1.ps1' -Repo 'C:\accept\candidate' " +
            "-OutDir 'C:\accept\out\a1' -ExpectedCandidate '$($script:Lab.Record.CandidateSha)' -Python '$Python'; exit `$LASTEXITCODE") | Out-Host
    } catch {
        Write-Warning "Invoke-A1.ps1 reported a problem; whatever evidence exists is still graded (and fails if incomplete): $_"
    }
    foreach ($n in 1, 2) {
        foreach ($f in "run$n.log", "run$n.exit", "run$n-identity.txt", "run$n-inventory.txt") {
            try { Copy-NsLabFromGuest "C:\accept\out\a1\$f" $HostOutDir } catch { Write-Warning "missing in the guest: $f" }
        }
    }
    $py = (Get-Command py -ErrorAction SilentlyContinue).Source
    if (-not $py) { throw "Python launcher 'py' isn't on this PC: grade with  python acceptance\a1_grade.py --dir $HostOutDir" }
    & $py -3.11 (Join-Path $PSScriptRoot "..\a1_grade.py") --dir $HostOutDir --markdown "$HostOutDir\A1-grade.md"
    if ($LASTEXITCODE -ne 0) { Write-Warning "A1: FAIL (see $HostOutDir\A1-grade.md)" } else { Write-Host "A1: PASS" }
}

Export-ModuleMember -Function Use-NsLab, Assert-NsLabVm, Get-NsLabRunState, Wait-NsLabGuest, Start-NsLab, Save-NsLabSnapshot,
    Restore-NsLabSnapshot, Invoke-NsLabHardReset, Invoke-NsLabGuest, Invoke-NsLabPowerShell, Copy-NsLabToGuest,
    Copy-NsLabFromGuest, Get-NsLabState, Invoke-NsLabA1
