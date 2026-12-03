<#
.SYNOPSIS
  Build, sign (TEST key) and publish one labelled test release on the test feed; or withdraw one.

.DESCRIPTION
  -Variant good|E1|E2|E3a|E3b  -Version 1.0.5|1.0.6|1.0.7
    1. resets the feed working copy to its labelled main, applies make_test_build.py (feed REPO,
       test key, version, the declared failure) and saves the diff as evidence;
    2. commits on a branch, tags v<Version>, pushes; the feed's own build.yml builds, attests and
       drafts the release (waits for it);
    3. downloads the draft's exe and CI checksum, signs with the TEST key (sign_test_release.py,
       which refuses the production key and repository);
    4. uploads the manifest and publishes the release titled
       "TEST ONLY v<Version> (<Variant>): not for use", with notes saying so. The same warning is
       the signed manifest's notes, so the test VM's update prompt shows it too.
  -Withdraw v1.0.6  deletes that release and its tag from the feed (to serve the next variant).

.EXAMPLE
  .\Publish-TestRelease.ps1 -FeedCheckout D:\NestsweepLab\feed -TestKey D:\NestsweepLab\testkey\nestsweep-release.key.pem `
      -TestKeysFile D:\NestsweepLab\testkey\public-keys.txt -Version 1.0.6 -Variant E2 -EvidenceDir D:\NestsweepLab\evidence\builds
  .\Publish-TestRelease.ps1 -Withdraw v1.0.6
#>
[CmdletBinding(DefaultParameterSetName = "publish")]
param(
    [string] $Feed = "afkbirdgames/nestsweep-update-test",
    [Parameter(ParameterSetName = "publish", Mandatory)] [string] $FeedCheckout,
    [Parameter(ParameterSetName = "publish", Mandatory)] [string] $TestKey,
    [Parameter(ParameterSetName = "publish", Mandatory)] [string] $TestKeysFile,
    [Parameter(ParameterSetName = "publish", Mandatory)] [ValidatePattern('^\d+\.\d+\.\d+$')] [string] $Version,
    [Parameter(ParameterSetName = "publish")] [ValidateSet("good", "E1", "E2", "E3a", "E3b")] [string] $Variant = "good",
    [Parameter(ParameterSetName = "publish", Mandatory)] [string] $EvidenceDir,
    [Parameter(ParameterSetName = "withdraw", Mandatory)] [string] $Withdraw
)
$ErrorActionPreference = "Stop"
if ($Feed -ieq "afkbirdgames/nestsweep") { throw "Refusing: never publish test releases to the production repository." }
$tooling = Resolve-Path (Join-Path $PSScriptRoot "..\..")

if ($PSCmdlet.ParameterSetName -eq "withdraw") {
    & gh release delete $Withdraw -R $Feed --yes --cleanup-tag
    Write-Host "Withdrew $Withdraw from $Feed."
    return
}

$tag = "v$Version"
$label = "TEST ONLY $tag ($Variant): not for use"
$warning = "TEST BUILD ($Variant), NOT FOR USE. Built only for Nestsweep release acceptance testing" +
    $(if ($Variant -ne "good") { "; deliberately broken" } else { "" }) + ". Real Nestsweep: https://github.com/afkbirdgames/nestsweep"
New-Item -ItemType Directory -Force -Path $EvidenceDir | Out-Null

# 1. the test build source
& git -C $FeedCheckout fetch feed main
& git -C $FeedCheckout checkout -B "test-$Version-$Variant" feed/main
& git -C $FeedCheckout reset --hard feed/main
& git -C $FeedCheckout clean -fdx
$diff = Join-Path $EvidenceDir "$tag-$Variant.diff"
& python (Join-Path $tooling "acceptance\feed\make_test_build.py") --checkout $FeedCheckout --feed $Feed `
    --test-keys-file $TestKeysFile --version $Version --variant $Variant --diff-out $diff | Out-Null
if ($LASTEXITCODE -ne 0) { throw "make_test_build.py failed" }
& git -C $FeedCheckout commit -am "TEST ONLY: $tag $Variant (acceptance test build, not for use)"
& git -C $FeedCheckout tag -a $tag -m $label
& git -C $FeedCheckout push feed "test-$Version-$Variant" $tag
$commit = (& git -C $FeedCheckout rev-parse "$tag^{commit}").Trim()

# 2. wait for the feed's build to draft the release
Write-Host "Waiting for the feed's build of $tag..."
$deadline = (Get-Date).AddMinutes(40)
do {
    Start-Sleep -Seconds 30
    $state = & gh release view $tag -R $Feed --json isDraft,assets 2>$null | ConvertFrom-Json
} while ((-not $state -or -not ($state.assets.name -contains "Nestsweep.exe")) -and (Get-Date) -lt $deadline)
if (-not $state) { throw "no draft for $tag after 40 minutes: check https://github.com/$Feed/actions" }

# 3. sign with the TEST key
$work = Join-Path $EvidenceDir "$tag-$Variant"
New-Item -ItemType Directory -Force -Path $work | Out-Null
& gh release download $tag -R $Feed -p Nestsweep.exe -p Nestsweep.exe.sha256 -D $work --clobber
$expect = ((Get-Content (Join-Path $work "Nestsweep.exe.sha256") -Raw) -split '\s+')[0].ToLower()
$notes = Join-Path $work "notes.txt"
Set-Content -Path $notes -Value $warning -Encoding utf8
& python (Join-Path $tooling "acceptance\feed\sign_test_release.py") --checkout $FeedCheckout --feed $Feed --key $TestKey `
    -- --exe (Join-Path $work "Nestsweep.exe") --version $Version --notes-file $notes --expect-sha256 $expect --commit $commit
if ($LASTEXITCODE -ne 0) { throw "test signing failed" }

# 4. publish, labelled
& gh release upload $tag -R $Feed (Join-Path $work "Nestsweep.release.json") --clobber
# No "[optional]" marker: test releases must be enforced the same way the real v1.0.5 will be.
& gh release edit $tag -R $Feed --title $label --notes $warning --draft=false
"$tag $Variant exe sha256 $expect commit $commit" | Set-Content (Join-Path $work "published.txt")
Write-Host "Published: https://github.com/$Feed/releases/tag/$tag  (exe sha256 $expect)"
