<#
.SYNOPSIS
  Build, sign (pinned TEST key) and publish one labelled test release on the test feed; build the
  legacy v1.0.4 client (C2); or withdraw a release. Only ever touches afkbirdgames/nestsweep-update-test.

.DESCRIPTION
  Isolation from production, checked before anything is changed:
    * the feed is a constant, not a parameter; every git push names its canonical URL and every gh
      call names it with -R;
    * credentials: a fine-grained personal access token limited to that one repository, given in
      $env:NSLAB_FEED_TOKEN (docs/LAB-SETUP.md). The script uses only that token (stored git
      credentials and your gh sign-in are switched off for its commands) and proves its scope
      first with two non-mutating `git push --dry-run` probes: it must be refused by
      afkbirdgames/nestsweep and accepted by the feed;
    * a fresh clone in a new folder every time (nothing is reset or cleaned); its main must be the
      candidate plus the one labelling commit;
    * signing accepts only the pinned test key (sign_test_release.py).
  Publishing (-Version, -Variant):
    1. make_test_build.py prepare: feed REPO, pinned test key, version, the fixture step in the
       feed's build.yml (after the normal tests, before packaging); the diff is saved as evidence;
    2. commit, annotated tag, push; the feed's build.yml tests, applies the fixture, builds,
       attests and drafts "TEST ONLY v<Version> (<Variant>): not for use";
    3. the draft and its two assets are checked, downloaded and signed with the test key;
    4. the manifest is uploaded, the release published with TEST ONLY title and notes, and then
       read back: not a draft, that title, those notes, exactly the three assets, the same bytes.
  -Legacy104: v1.0.4 with only REPO changed, tagged v1.0.4; its draft is checked and the exe
  downloaded as C2's installed client. It's never signed or published.
  -Withdraw v1.0.6: deletes that release and its tag from the feed.

.EXAMPLE
  $env:NSLAB_FEED_TOKEN = Read-Host -AsSecureString | ConvertFrom-SecureString -AsPlainText   # paste the token
  .\Publish-TestRelease.ps1 -Version 1.0.6 -Variant E2 -TestKey D:\NestsweepLab\testkey\nestsweep-release.key.pem -EvidenceDir D:\NestsweepLab\evidence\builds
  .\Publish-TestRelease.ps1 -Legacy104 -EvidenceDir D:\NestsweepLab\evidence\builds
  .\Publish-TestRelease.ps1 -Withdraw v1.0.6
#>
[CmdletBinding(DefaultParameterSetName = "publish")]
param(
    [Parameter(ParameterSetName = "publish", Mandatory)] [ValidatePattern('^\d+\.\d+\.\d+$')] [string] $Version,
    [Parameter(ParameterSetName = "publish")] [ValidateSet("good", "E1", "E2", "E3a", "E3b")] [string] $Variant = "good",
    [Parameter(ParameterSetName = "publish", Mandatory)] [string] $TestKey,
    [Parameter(ParameterSetName = "legacy", Mandatory)] [switch] $Legacy104,
    [Parameter(ParameterSetName = "publish", Mandatory)] [Parameter(ParameterSetName = "legacy", Mandatory)] [string] $EvidenceDir,
    [Parameter(ParameterSetName = "withdraw", Mandatory)] [ValidatePattern('^v\d+\.\d+\.\d+$')] [string] $Withdraw
)
$ErrorActionPreference = "Stop"
$Feed = "afkbirdgames/nestsweep-update-test"
$FeedUrl = "https://github.com/$Feed.git"
$ProdUrl = "https://github.com/afkbirdgames/nestsweep.git"
$Candidate = "049d745a836683aa43a644962765544facabd9d1"
$Legacy = "05ce9de11464fa842e05566031465a931c2ebc7b"           # v1.0.4
$tooling = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$py = (Get-Command py -ErrorAction Stop).Source

function X {
    <# Run a command; throw if it fails. Returns its output lines. #>
    $exe, $rest = $args
    if ($exe -eq "git") { $rest = @("-c", "credential.helper=") + $rest }   # stored git credentials off
    $out = & $exe @rest 2>&1
    if ($LASTEXITCODE -ne 0) { throw "$exe $($rest -join ' ') failed ($LASTEXITCODE): $($out -join "`n")" }
    return $out
}

# ---- credentials: the repository-scoped token and nothing else, for this script's commands only
$token = $env:NSLAB_FEED_TOKEN
if ($token -notmatch '^github_pat_\w+$') {
    throw "Set `$env:NSLAB_FEED_TOKEN to a fine-grained token limited to $Feed (docs/LAB-SETUP.md, step 6)."
}
$saved = @{}
$set = @{
    GH_TOKEN = $token; GH_HOST = "github.com"; GH_PROMPT_DISABLED = "1"; GIT_TERMINAL_PROMPT = "0"
    GIT_CONFIG_COUNT = "1"; GIT_CONFIG_KEY_0 = "http.https://github.com/.extraheader"
    GIT_CONFIG_VALUE_0 = "AUTHORIZATION: basic " + [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("x-access-token:$token"))
}
foreach ($k in $set.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k, "Process"); Set-Item "env:$k" $set[$k] }
$work = Join-Path ([IO.Path]::GetTempPath()) ("nslab-feed-" + [guid]::NewGuid().ToString("N"))
try {
    if ($PSCmdlet.ParameterSetName -eq "withdraw") {
        X gh release delete $Withdraw -R $Feed --yes --cleanup-tag | Out-Null
        & gh release view $Withdraw -R $Feed *> $null
        if ($LASTEXITCODE -eq 0) { throw "$Withdraw is still on the feed" }
        Write-Host "Withdrew $Withdraw from $Feed."
        return
    }

    # ---- fresh clone, checked
    X git clone --quiet --branch main $FeedUrl $work | Out-Null
    $fetchUrl = (X git -C $work remote get-url origin) -join ""
    $pushUrl = (X git -C $work remote get-url --push origin) -join ""
    if ($fetchUrl -ne $FeedUrl -or $pushUrl -ne $FeedUrl) { throw "the clone's origin is $fetchUrl / $pushUrl, not $FeedUrl" }
    $parent = (X git -C $work rev-parse "HEAD^") -join ""
    $labelled = @(X git -C $work diff --name-only "HEAD^" HEAD) | Sort-Object
    if ($parent -ne $Candidate -or (($labelled -join ",") -ne "README.md,TESTING-ONLY.md")) {
        throw "the feed's main isn't the candidate plus the labelling commit (parent $parent; changed $($labelled -join ', '))"
    }
    X git -C $work config user.name "Nestsweep acceptance" | Out-Null
    X git -C $work config user.email "acceptance@invalid" | Out-Null

    # ---- token scope, proven without changing anything
    $probe = "HEAD:refs/heads/nslab-scope-probe"
    $prod = & git -c credential.helper= -C $work push --dry-run --porcelain $ProdUrl $probe 2>&1
    if ($LASTEXITCODE -eq 0 -or ($prod -join " ") -notmatch "403|[Pp]ermission to .* denied|not granted|Authentication failed") {
        throw "Refusing: the token isn't limited to the test feed (a dry-run push to afkbirdgames/nestsweep wasn't refused for lack of permission): $($prod -join ' ')"
    }
    X git -C $work push --dry-run --porcelain $FeedUrl $probe | Out-Null
    Write-Host "Token: refused by afkbirdgames/nestsweep, accepted by $Feed."

    if ($Legacy104) { $tag = "v1.0.4"; $what = "legacy"; $branch = "legacy-1.0.4" }
    else { $tag = "v$Version"; $what = $Variant; $branch = "test-$Version-$Variant" }
    $label = if ($Legacy104) { "TEST ONLY v1.0.4 (legacy client, REPO changed): not for use" } else { "TEST ONLY $tag ($Variant): not for use" }
    $ev = Join-Path $EvidenceDir "$tag-$what"
    if (Test-Path $ev) { throw "$ev already exists: use a new evidence folder (or withdraw and archive the old one)" }
    New-Item -ItemType Directory -Path $ev | Out-Null
    if ((X git ls-remote --tags $FeedUrl "refs/tags/$tag") -or $(& gh release view $tag -R $Feed *> $null; $LASTEXITCODE -eq 0)) {
        throw "$tag already exists on the feed: withdraw it first (-Withdraw $tag)"
    }

    # ---- 1. the test-build source
    if ($Legacy104) {
        X git -C $work fetch --quiet $ProdUrl "refs/tags/v1.0.4:refs/tags/prod-v1.0.4" | Out-Null
        if (((X git -C $work rev-parse "prod-v1.0.4^{commit}") -join "") -ne $Legacy) { throw "production v1.0.4 isn't $Legacy" }
        X git -C $work checkout --quiet -b $branch "prod-v1.0.4^{commit}" | Out-Null
        X git -C $work tag -d prod-v1.0.4 | Out-Null
        X $py -3.11 "$tooling\acceptance\feed\make_test_build.py" prepare-legacy --checkout $work --diff-out "$ev\source.diff" | Out-Null
    } else {
        X git -C $work checkout --quiet -b $branch | Out-Null
        X $py -3.11 "$tooling\acceptance\feed\make_test_build.py" prepare --checkout $work --version $Version --variant $Variant `
            --diff-out "$ev\source.diff" | Out-Null
    }
    X git -C $work commit --quiet -m "TEST ONLY: $tag $what (acceptance test build, not for use)" | Out-Null
    X git -C $work tag -a $tag -m $label | Out-Null
    $commit = (X git -C $work rev-parse "$tag^{commit}") -join ""
    X git -C $work push --quiet $FeedUrl "refs/heads/${branch}:refs/heads/$branch" "refs/tags/${tag}:refs/tags/$tag" | Out-Null
    Write-Host "Pushed $tag ($commit). Waiting for the feed's build: https://github.com/$Feed/actions"

    # ---- 2. the draft the feed's workflow creates
    $deadline = (Get-Date).AddMinutes(45)
    do {
        Start-Sleep -Seconds 30
        $rel = $null
        $json = & gh release view $tag -R $Feed --json isDraft,name,tagName,assets 2>$null
        if ($LASTEXITCODE -eq 0) { $rel = $json | ConvertFrom-Json }
        $runs = (& gh run list -R $Feed --branch $tag --json conclusion 2>$null) | ConvertFrom-Json
        if ($runs | Where-Object { $_.conclusion -in "failure", "cancelled" }) { throw "the feed's build of $tag failed: https://github.com/$Feed/actions" }
    } while (-not ($rel -and (@($rel.assets.name) -contains "Nestsweep.exe")) -and (Get-Date) -lt $deadline)
    if (-not $rel) { throw "no draft for $tag after 45 minutes: https://github.com/$Feed/actions" }
    $names = @($rel.assets.name) | Sort-Object
    if (-not $rel.isDraft -or ($names -join ",") -ne "Nestsweep.exe,Nestsweep.exe.sha256" -or $rel.tagName -ne $tag) {
        throw "unexpected release for ${tag}: draft=$($rel.isDraft) assets=$($names -join ',')"
    }
    if (-not $Legacy104 -and $rel.name -ne $label) { throw "the draft isn't titled '$label' (it is '$($rel.name)')" }
    X gh release download $tag -R $Feed -p Nestsweep.exe -p Nestsweep.exe.sha256 -D $ev | Out-Null
    $expect = ((Get-Content "$ev\Nestsweep.exe.sha256" -Raw) -split '\s+')[0].ToLower()
    $actual = (Get-FileHash "$ev\Nestsweep.exe" -Algorithm SHA256).Hash.ToLower()
    if ($expect -ne $actual) { throw "downloaded exe is $actual, the build reported $expect" }

    if ($Legacy104) {
        X gh release edit $tag -R $Feed --title $label --notes "TEST BUILD (legacy v1.0.4 client, REPO changed), NOT FOR USE. Never published." | Out-Null
        "v1.0.4 legacy client: exe sha256 $actual, commit $commit, draft kept unpublished" | Set-Content "$ev\client.txt"
        Write-Host "Legacy client ready (unpublished draft): $ev\Nestsweep.exe  sha256 $actual"
        return
    }

    # ---- 3. sign with the pinned TEST key
    $warning = "TEST BUILD ($Variant), NOT FOR USE. Built only for Nestsweep release acceptance testing" +
        $(if ($Variant -ne "good") { "; deliberately broken" } else { "" }) + ". Real Nestsweep: https://github.com/afkbirdgames/nestsweep"
    Set-Content -Path "$ev\notes.txt" -Value $warning -Encoding utf8
    X git -C $work checkout --quiet $tag | Out-Null
    & $py -3.11 "$tooling\acceptance\feed\sign_test_release.py" --checkout $work --key $TestKey `
        -- --exe "$ev\Nestsweep.exe" --version $Version --notes-file "$ev\notes.txt" --expect-sha256 $expect --commit $commit
    if ($LASTEXITCODE -ne 0) { throw "test signing failed" }

    # ---- 4. upload, publish labelled, read back
    X gh release upload $tag -R $Feed "$ev\Nestsweep.release.json" | Out-Null
    X gh release edit $tag -R $Feed --title $label --notes $warning --draft=false | Out-Null
    $pub = (X gh release view $tag -R $Feed --json isDraft,name,body,assets) | ConvertFrom-Json
    $names = @($pub.assets.name) | Sort-Object
    if ($pub.isDraft -or $pub.name -ne $label -or $pub.body -notmatch "NOT FOR USE" -or
            ($names -join ",") -ne "Nestsweep.exe,Nestsweep.exe.sha256,Nestsweep.release.json") {
        throw "the published release doesn't read back as labelled (draft=$($pub.isDraft), title '$($pub.name)', assets $($names -join ','))"
    }
    $back = Join-Path $work "readback"
    X gh release download $tag -R $Feed -p Nestsweep.exe -p Nestsweep.release.json -D $back | Out-Null
    foreach ($f in "Nestsweep.exe", "Nestsweep.release.json") {
        if ((Get-FileHash "$back\$f").Hash -ne (Get-FileHash "$ev\$f").Hash) { throw "$f on the feed differs from what was signed" }
    }
    "$tag $Variant exe sha256 $actual commit $commit published $(Get-Date -Format o)" | Set-Content "$ev\published.txt"
    Write-Host "Published and verified: https://github.com/$Feed/releases/tag/$tag  (exe sha256 $actual)"
}
finally {
    foreach ($k in $set.Keys) { Set-Item "env:$k" $saved[$k] -ErrorAction SilentlyContinue; if ($null -eq $saved[$k]) { Remove-Item "env:$k" -ErrorAction SilentlyContinue } }
    if (Test-Path $work) { Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue }
}
