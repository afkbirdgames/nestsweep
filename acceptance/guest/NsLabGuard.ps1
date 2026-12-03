<#
  Dot-sourced by every guest script that changes the machine. Assert-NsLabMachine stops the script
  unless this is a verified, disposable test machine:

    * a GitHub-hosted Actions runner (GITHUB_ACTIONS=true and RUNNER_ENVIRONMENT=github-hosted;
      self-hosted runners don't qualify), or
    * a lab VM: VirtualBox hardware AND the marker C:\ProgramData\NsLab\lab-vm.txt that
      New-NsLabVM.ps1 writes, whose NSLAB_VM_UUID equals this machine's SMBIOS UUID (VirtualBox
      sets that to the VM's own UUID, so a copied marker on another machine doesn't match).

  Anything else (your own PC, a colleague's VM, a self-hosted runner) is refused.
#>
function Get-NsLabSmbiosUuidForms([string] $uuid) {
    # SMBIOS 2.6+ stores the first three fields little-endian; accept either reading of them.
    $u = $uuid.ToLowerInvariant()
    if ($u -notmatch '^([0-9a-f]{8})-([0-9a-f]{4})-([0-9a-f]{4})-([0-9a-f]{4}-[0-9a-f]{12})$') { return @() }
    $swap = { param($h) $p = @([regex]::Matches($h, '..') | ForEach-Object Value); [array]::Reverse($p); -join $p }
    @($u, ((& $swap $Matches[1]) + "-" + (& $swap $Matches[2]) + "-" + (& $swap $Matches[3]) + "-" + $Matches[4]))
}

function Assert-NsLabMachine {
    if ($env:GITHUB_ACTIONS -eq "true" -and $env:RUNNER_ENVIRONMENT -eq "github-hosted") {
        return "github-hosted runner"
    }
    $cs = Get-CimInstance Win32_ComputerSystem
    $smbios = (Get-CimInstance Win32_ComputerSystemProduct).UUID
    $marker = "C:\ProgramData\NsLab\lab-vm.txt"
    $why = $null
    if ($cs.Model -ne "VirtualBox") { $why = "this isn't a VirtualBox VM (model '$($cs.Model)')" }
    elseif (-not (Test-Path -LiteralPath $marker)) { $why = "the lab marker $marker is missing" }
    else {
        $m = Select-String -LiteralPath $marker -Pattern '^NSLAB_VM_UUID=([0-9a-fA-F-]{36})\s*$' | Select-Object -First 1
        if (-not $m) { $why = "the lab marker has no NSLAB_VM_UUID" }
        elseif ((Get-NsLabSmbiosUuidForms $m.Matches[0].Groups[1].Value) -notcontains "$smbios".ToLowerInvariant()) {
            $why = "the lab marker's UUID doesn't match this machine ($smbios)"
        }
    }
    if ($why) {
        throw "Refusing to run: $why. These scripts change Windows settings and only run inside a Nestsweep lab VM or on a GitHub-hosted runner."
    }
    return "lab VM $smbios"
}
