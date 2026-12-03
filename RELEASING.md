# Releasing Nestsweep

Releases are built by CI and signed by the maintainer on their own PC. CI can't sign anything and
can't change a published release.

## One-time setup

1. **Signing key** (on your PC, never in the repo or CI):
   ```powershell
   py -3.11 -m pip install cryptography==51.0.0 pefile==2023.2.7
   py -3.11 tools/release_sign.py keygen
   ```
   Install the GitHub CLI (`winget install GitHub.cli`, then `gh auth login`): signing checks
   GitHub's build attestation with it.
   Paste the printed `PUBLIC_KEYS` line into `nestsweep/updater.py` and commit it (it's the public
   half). Back up `%USERPROFILE%\.nestsweep-release-key` offline (a USB stick kept somewhere safe)
   and remember the passphrase. Losing the key means installed copies can't verify updates until
   they're updated by hand.
2. **Publish the fingerprint** the tool printed in the README's Download section and on
   afkbird.com, so people can verify downloads independently.
3. **GitHub settings** for `afkbirdgames/nestsweep`:
   - Settings → General → Releases: turn on **release immutability** (published releases and
     their files can't be changed or deleted).
   - Settings → Rules → Rulesets: a tag ruleset for `v*` that only you can create, update or delete.
   - Your account: two-factor authentication on.

## Each release

1. Bump `nestsweep/__init__.py` and `version_info.txt` (CI refuses a mismatch with the tag).
2. Merge to `main` once docs/RELEASE-CHECKLIST.md sections A–I pass for that exact commit (test releases use a
   separate test key and a public test feed, never the production key).
3. Tag it:
   ```powershell
   git tag v1.0.5
   git push origin v1.0.5
   ```
   CI builds, tests, records a build attestation and creates a **new draft** release with
   `Nestsweep.exe` and `Nestsweep.exe.sha256`. The run summary shows the exe's SHA-256. If a
   release for that tag already exists, CI uploads nothing and fails.
4. Download `Nestsweep.exe` from the draft.
5. Write the notes to a file, then sign. The tool refuses unless the exe's SHA-256 matches the
   run summary, its embedded version matches, and GitHub's attestation shows it was built by this
   repository's `build.yml` for that tag; all of that is checked before your key is opened:
   ```powershell
   $commit = git rev-parse "v1.0.5^{commit}"
   py -3.11 tools/release_sign.py sign --exe Nestsweep.exe --version 1.0.5 --notes-file notes.txt --expect-sha256 <SHA-256 from the run summary> --commit $commit
   ```
   It works on a private copy of the exe, so every check and the signature cover the same bytes,
   and the attestation must name exactly that commit.
   By default the release is a **required safety update**. For an optional release add
   `--min-safe <previous minimum>`, e.g. `--min-safe 1.0.5` for a non-critical 1.0.6.
6. Upload the generated `Nestsweep.release.json` to the draft. Keep `Nestsweep.exe.sha256` there:
   copies older than 1.0.5 need it to update.
7. Release notes on GitHub: write `[optional]` only for optional releases (copies older than 1.0.5
   read it). Never for 1.0.5.
8. Publish **last**: only once the CI run is green and the draft lists exactly `Nestsweep.exe`,
   `Nestsweep.exe.sha256` and `Nestsweep.release.json` (`gh release view v1.0.5 --json assets`).
   Immutability then locks the release, so nothing can be added afterwards.
9. Check: `py -3.11 tools/release_sign.py verify --manifest Nestsweep.release.json --exe Nestsweep.exe`,
   then run checklist section K straight away (real v1.0.4 and v1.0.3 on fresh VMs).

## If something goes wrong

- **Bad build in the draft:** delete the draft and the tag, fix, bump the version, tag again.
- **Bad published release:** publish a newer fixed version with `--min-safe` set to it.
  Installed copies refuse anything older than what they've already seen, so you can't roll back
  by re-publishing an old version.
- **Key lost or exposed:** generate a new key, ship a release signed with the *old* key that adds
  the new one to `PUBLIC_KEYS` (and removes the old one if it was exposed), then sign with the new
  one. If the old key is gone, users have to download the next version by hand.
