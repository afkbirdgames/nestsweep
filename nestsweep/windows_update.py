"""Thin wrapper over the Windows Update Agent COM API (Microsoft.Update.Session).

Used by App updates (Type='Software' patches) and Drivers (Type='Driver').

An update is identified by its UpdateID *and* revision number: the same ID can be re-issued with
different content, so install() only installs the exact revision that was shown and approved.
Every requested update gets an explicit outcome, with Windows' own error code.
"""
from __future__ import annotations

import re

from . import common

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def search(kind: str) -> list[dict]:
    if kind not in ("Driver", "Software"):
        raise ValueError(kind)
    script = f"""
$s = New-Object -ComObject Microsoft.Update.Session
$r = $s.CreateUpdateSearcher().Search("IsInstalled=0 and IsHidden=0 and Type='{kind}'")
foreach ($u in $r.Updates) {{
  [pscustomobject]@{{
    Id = $u.Identity.UpdateID; Rev = [int]$u.Identity.RevisionNumber; Title = $u.Title; KB = ($u.KBArticleIDs -join ',')
    Severity = [string]$u.MsrcSeverity; Size = [int64]$u.MaxDownloadSize
    Categories = (($u.Categories | ForEach-Object {{ $_.Name }}) -join ', ')
    Optional = -not $u.AutoSelectOnWebSites; BrowseOnly = [bool]$u.BrowseOnly
    DriverModel = [string]$u.DriverModel; DriverManufacturer = [string]$u.DriverManufacturer
    DriverClass = [string]$u.DriverClass
    DriverVerDate = if ($u.DriverVerDate) {{ ([datetime]$u.DriverVerDate).ToString('yyyy-MM-dd') }} else {{ '' }}
    DriverHardwareID = [string]$u.DriverHardwareID
  }}
}}"""
    return common.powershell_json(script, timeout=900)


def managed_by_organization() -> bool:
    """Windows Update is pointed at an organization's server (WSUS) by policy."""
    import winreg
    return bool(common.reg_get(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate", "WUServer"))


def install(updates: list[tuple[str, int]]) -> list[dict]:
    """Download + install the exact (UpdateID, revision) pairs given. Requires administrator.
    Returns one row per requested update: Id, Rev, Title, Found, DownloadCode, ResultCode,
    HResult, RebootRequired. Found=False means Windows no longer offers that exact revision."""
    if not common.is_admin():
        raise PermissionError("Installing Windows updates requires administrator rights.")
    if not updates or not all(_GUID.match(str(i or "")) and isinstance(r, int) and r >= 0 for i, r in updates):
        raise ValueError("unexpected Windows Update id")
    want = ",".join(f"'{i}#{r}'" for i, r in updates)     # validated GUIDs and integers only
    script = f"""
$want = @({want})
$s = New-Object -ComObject Microsoft.Update.Session
$r = $s.CreateUpdateSearcher().Search("IsInstalled=0 and IsHidden=0")
$col = New-Object -ComObject Microsoft.Update.UpdateColl
foreach ($u in $r.Updates) {{
  $k = "$($u.Identity.UpdateID)#$($u.Identity.RevisionNumber)"
  if ($want -contains $k) {{ if (-not $u.EulaAccepted) {{ $u.AcceptEula() }}; [void]$col.Add($u) }}
}}
$found = @{{}}
for ($n = 0; $n -lt $col.Count; $n++) {{ $found["$($col.Item($n).Identity.UpdateID)#$($col.Item($n).Identity.RevisionNumber)"] = $n }}
$dres = $null; $ires = $null
if ($col.Count -gt 0) {{
  $d = $s.CreateUpdateDownloader(); $d.Updates = $col; $dres = $d.Download()
  $ok = New-Object -ComObject Microsoft.Update.UpdateColl
  for ($n = 0; $n -lt $col.Count; $n++) {{ if ($col.Item($n).IsDownloaded) {{ [void]$ok.Add($col.Item($n)) }} }}
  if ($ok.Count -gt 0) {{ $i = $s.CreateUpdateInstaller(); $i.Updates = $ok; $ires = $i.Install() }}
}}
foreach ($k in $want) {{
  $id, $rev = $k -split '#'
  if (-not $found.ContainsKey($k)) {{
    [pscustomobject]@{{ Id = $id; Rev = [int]$rev; Title = ''; Found = $false; DownloadCode = 0; ResultCode = 4; HResult = 0; RebootRequired = $false }}
    continue
  }}
  $n = $found[$k]; $u = $col.Item($n)
  $dr = $dres.GetUpdateResult($n)
  $rc = 4; $hr = $dr.HResult; $rb = $false
  if ($u.IsDownloaded -and $ires) {{
    $idx = -1; for ($m = 0; $m -lt $ok.Count; $m++) {{ if ($ok.Item($m).Identity.UpdateID -eq $id) {{ $idx = $m }} }}
    if ($idx -ge 0) {{ $ir = $ires.GetUpdateResult($idx); $rc = [int]$ir.ResultCode; $hr = $ir.HResult; $rb = [bool]$ir.RebootRequired }}
  }}
  [pscustomobject]@{{ Id = $id; Rev = [int]$rev; Title = $u.Title; Found = $true; DownloadCode = [int]$dr.ResultCode
    ResultCode = $rc; HResult = [int64]$hr; RebootRequired = $rb }}
}}"""
    return common.powershell_json(script, timeout=3600)


RESULT = {0: "not_started", 1: "in_progress", 2: "successfully_updated", 3: "succeeded_with_errors", 4: "failed", 5: "aborted"}
