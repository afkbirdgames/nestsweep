<#
.SYNOPSIS
  Create the PUBLIC test-feed repository for release acceptance and label it, everywhere a visitor
  could land, as a testing artifact that ordinary users must not use.

.DESCRIPTION
  Run once on your PC (GitHub CLI signed in as you). It:
    1. creates <Feed> as a public repository whose description says TEST FEED ONLY, with issues,
       wiki and projects off and the homepage pointing at the real Nestsweep repository;
    2. pushes the candidate history to it, plus ONE labelling commit that adds a warning banner to
       README.md and a TESTING-ONLY.md (README/docs only: nothing that goes into the exe);
    3. adds topics "testing" and "not-for-production".
  Release immutability is left OFF in the feed (a new repository's default) so each deliberately
  broken 1.0.6 can be withdrawn and the next one served. Check it in the feed's
  Settings > General > Releases: "Enable release immutability" must stay unticked there (and ticked
  on afkbirdgames/nestsweep).

  This is the one step that uses your own GitHub sign-in (creating a repository needs it). It works
  in a new, empty temporary folder and pushes only to the feed's fixed URL. Afterwards, create the
  repository-scoped token that Publish-TestRelease.ps1 uses (docs/LAB-SETUP.md step 6).

.EXAMPLE
  .\Initialize-TestFeed.ps1
#>
[CmdletBinding()]
param()
$ErrorActionPreference = "Stop"
$Feed = "afkbirdgames/nestsweep-update-test"
$FeedUrl = "https://github.com/$Feed.git"
$Candidate = "049d745a836683aa43a644962765544facabd9d1"
$WorkDir = Join-Path ([IO.Path]::GetTempPath()) ("nslab-feed-init-" + [guid]::NewGuid().ToString("N"))
foreach ($t in "git", "gh") { if (-not (Get-Command $t -ErrorAction SilentlyContinue)) { throw "$t isn't installed (docs/LAB-SETUP.md)." } }

$desc = "TEST FEED ONLY: deliberately broken Nestsweep builds for release acceptance testing. Do not download or use. Real Nestsweep: github.com/afkbirdgames/nestsweep"
& gh repo create $Feed --public --description $desc --homepage "https://github.com/afkbirdgames/nestsweep" `
    --disable-issues --disable-wiki
if ($LASTEXITCODE -ne 0) { throw "couldn't create $Feed (does it exist already?)" }
& gh repo edit $Feed --enable-projects=false --add-topic testing --add-topic not-for-production | Out-Null

& git clone --quiet --no-checkout https://github.com/afkbirdgames/nestsweep.git $WorkDir
if ($LASTEXITCODE -ne 0) { throw "couldn't clone the candidate" }
& git -C $WorkDir checkout -B main $Candidate
if ((& git -C $WorkDir rev-parse HEAD) -ne $Candidate) { throw "checkout isn't $Candidate" }

$banner = @"
> [!CAUTION]
> **TEST FEED: NOT FOR USE.** This repository exists only to test Nestsweep's updater during release
> acceptance. Its releases are signed with a throwaway *test* key, many are **deliberately broken**,
> and the installed Nestsweep never trusts them. **Download Nestsweep from
> https://github.com/afkbirdgames/nestsweep instead.**

"@
$readme = Join-Path $WorkDir "README.md"
Set-Content -Path $readme -Value ($banner + (Get-Content $readme -Raw)) -Encoding utf8
@"
# Testing only

This is the public update feed used by Nestsweep's release acceptance checklist
(docs/RELEASE-CHECKLIST.md and docs/ACCEPTANCE-PLAN.md in afkbirdgames/nestsweep).

* Every release here is titled **TEST ONLY** and signed with a test key that real Nestsweep copies
  don't trust.
* Builds named E1, E2, E3a, E3b are **intentionally broken** (they crash, hang or are missing files)
  to prove that a failed update puts the previous version back.
* Releases are deleted and replaced while testing.

Nobody should install anything from here. The real project is https://github.com/afkbirdgames/nestsweep.
"@ | Set-Content -Path (Join-Path $WorkDir "TESTING-ONLY.md") -Encoding utf8
& git -C $WorkDir add README.md TESTING-ONLY.md
& git -C $WorkDir commit -m "Test feed: label this repository as a testing artifact (README/docs only)"
if ($LASTEXITCODE -ne 0) { throw "couldn't commit the label" }
& git -C $WorkDir push $FeedUrl "HEAD:refs/heads/main"
if ($LASTEXITCODE -ne 0) { throw "couldn't push to $FeedUrl" }
Remove-Item -Recurse -Force $WorkDir
Write-Host "Feed ready: https://github.com/$Feed (labelled)."
Write-Host "Check: https://github.com/$Feed/settings  > Releases: 'Enable release immutability' must be OFF here."
