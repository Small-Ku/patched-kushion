# F-Droid repository

The `Publish F-Droid` workflow publishes a signed repository on the `fdroid` branch.
It contains patched APKs built by this repository and selected unchanged APKs from external GitHub Releases.
Root module ZIP files are not published to F-Droid.

## Application sources

`config.toml` is the only application catalog.

A patched app uses `.build`:

```toml
[apps.KnitTube]
package-name = "de.kwoo.shion.youtube"
upstream-package = "com.google.android.youtube"

[apps.KnitTube.build]
build-mode = "both"
```

An unchanged external app uses `.release`:

```toml
[apps.example]
display-name = "Example"
package-name = "org.example.app"

[apps.example.release]
repository = "OWNER/REPOSITORY"
asset-patterns = ["example-*.apk"]
include-prereleases = false
certificates = ["A1B2C3D4..."]
```

The synchronizer converts `.release` entries into release fetch jobs internally.
There is no separate F-Droid source catalog.

`[fdroid]` contains only repository-wide policy:

```toml
[fdroid]
max-repo-asset-size = 104857600
include-built-releases = true
version-limit = 3
```

When `include-built-releases` is true, F-Droid also imports patched APKs from this repository's own Releases.

## Add an external release app

Install GitHub CLI, Android `aapt`, and `apksigner`, then authenticate GitHub CLI.
Run:

```sh
./scripts/add-release-app.sh OWNER/REPOSITORY
```

The command inspects the newest matching release assets, reads the Android package name and signer certificate, and appends a pinned `[apps.<name>.release]` entry to `config.toml`.

Use `--pattern` to narrow the accepted assets:

```sh
./scripts/add-release-app.sh OWNER/REPOSITORY \
  --name example-app \
  --pattern '*-arm64-v8a.apk' \
  --pattern '*-universal.apk' \
  --version-limit 3
```

One app entry represents one Android package.
If matching assets contain several package names, narrow the pattern and add them separately.

For a private repository, store a read-only token in an Actions secret and reference only its environment variable name:

```sh
EXTERNAL_RELEASE_TOKEN=github_pat_... \
  ./scripts/add-release-app.sh OWNER/PRIVATE_REPOSITORY \
  --token-env EXTERNAL_RELEASE_TOKEN
```

## Repository signing identity

Create the F-Droid repository identity once:

```sh
./scripts/generate-fdroid-identity.sh
```

The generated files live under the ignored directory:

```text
signing/fdroid/
├── config.yml
├── keystore.p12
├── repository-certificate.pem
├── repository-fingerprint.sha256
└── github-actions-secrets.env
```

Set the `CONFIG_YML` and `KEYSTORE_P12` repository secrets from `github-actions-secrets.env`.
Back up the complete `signing/fdroid/` directory.
Replacing this key creates a different F-Droid repository identity.

## Tool environment

The workflow uses root-level [`pixi.toml`](../pixi.toml) and the committed `pixi.lock` as its dependency authority. setup-pixi restores the locked environment, including Python, GraalVM 25, `fdroidserver`, and `puremagic`; repository publication therefore does not install a second JDK or Ubuntu's `libmagic1`.

Android APK tools remain official Android SDK components, but Pixi owns their configured lifecycle. `ANDROID_BUILD_TOOLS_VERSION` is a Pixi activation value and the `android-tools` task runs `scripts/ensure-android-build-tools.sh`. The F-Droid job does not run `apt-get update` or install distro copies of `aapt`/`apksigner`. If the locked Build Tools component is absent from the runner, the SDK-manager fallback is bounded by a timeout instead of waiting indefinitely on a package mirror.

## Update behavior

GitHub release queries and asset downloads share a three-attempt transport retry policy.
HTTP 429 and 5xx responses, connection resets, broken pipes, timeouts, HTTP/2 peer CANCEL errors, and unexpected EOF failures can be retried.
Empty JSON responses and JSON containers cut off at EOF can also be retried; other JSON syntax errors and decoded schema errors fail immediately.
Explicit HTTP 401, 403 (including rate-limit responses), 404, and other permanent errors are never retried, even if their diagnostic text contains a transient error phrase.
Authentication, configuration, APK identity, certificate, and digest failures still fail closed.

Ordinary retries wait 2 then 4 seconds, each with up to one second of jitter (at most 8 seconds of total backoff).
HTTP 429 retries use 60 then 120 seconds plus the same jitter, since the CLI invocation does not expose rate-limit headers (at most 182 seconds of total backoff).
Each JSON request has a 60-second timeout; each asset download has a 180-second timeout.
Exhaustion fails the operation with the final error and attempt count; it never returns an empty release list or accepts a partial asset.

Each download attempt writes a fresh temporary file beside the destination.
Empty downloads and downloads shorter than GitHub's advertised byte size are retried; oversized downloads and digest mismatches fail immediately.
The destination is replaced only after the command succeeds and the available size and digest checks pass.
Failed attempts remove their temporary files and preserve any existing destination.
APK package, signer, and ABI validation still runs before repository publication.

The `Update` workflow checks F-Droid after it publishes patched app release assets.
`Check F-Droid Apps` also checks external release apps every six hours.

Immediately after `Release`, the update pipeline first checks the publication handoff containing the exact asset IDs and sizes uploaded by that job. Any newly published APK at or below `fdroid.max-repo-asset-size` triggers F-Droid without waiting for a second GitHub Releases API read. Oversized APKs remain available on GitHub Release and are intentionally omitted from the Git-backed repository.

The release summary marks each APK as `eligible` or `excluded-oversize`. For oversized final APKs it reports compressed and uncompressed ZIP entry bytes for native libraries, DEX, assets, `res/`, `resources.arsc`, `META-INF`, and other entries, plus native library bytes by ABI. Container bytes outside ZIP entries are reported separately because alignment padding and the APK signing block are not ZIP entries. This is descriptive evidence only: no content is removed, and the configured size guard is not bypassed. An oversized-only handoff still triggers an F-Droid provenance update when built releases are enabled, without importing the APK. The same decision and composition are retained under `publicationDiagnostics` in `fdroid/provenance.json`.

The normal check compares a digest of the eligible release inventory and retention policy with `fdroid/provenance.json`, without downloading APKs. This second path catches external releases and any earlier missed publication. If either source changes, it calls `Publish F-Droid`.

The `fdroid` branch is a replaceable publication snapshot, not an archival history.
The workflow shallow-fetches the previous snapshot, verifies the new publication, and replaces the branch with a parentless commit using an explicit force-with-lease against the fetched commit.
An unchanged single-commit snapshot is retained; an unchanged legacy history is still replaced.
The repository URL, signed indexes, and APK verification are unchanged. Each app retains up to three distinct verified version names, including the newest eligible stable version for prerelease-enabled sources. Candidate discovery scans eligible release metadata beyond the previous shared release window; all eligible ABI assets in a selected built-version or external release batch are verified. Oversized assets do not consume the quota.
Removing old commits from the branch does not guarantee immediate server-side Git object reclamation.

## APK verification

Before an APK enters the repository, the synchronizer verifies the applicable properties:

- APK structure.
- Android package name.
- APK signer certificate.
- SHA-256 hash.
- Native ABI list.
- GitHub `sha256:` asset digest when GitHub provides one.

External apps must match the `certificates` array in their `.release` table.
Patched APKs from this repository are trusted through the package-signing workflow and are not given a second certificate pin in `config.toml`.

The synchronizer rejects conflicting APKs with the same package name, version code, and ABI set.
It replaces the staged repository only after all selected apps pass verification.

Minimal split standalone builds preserve the upstream base version code and version name. They do not encode an ABI into the version code. APKs with the same package and version code can coexist when their verified native ABI sets differ; the repository filenames and both index formats retain those ABI sets. A changed APK with the same package, version code, and ABI set follows the existing built-release replacement rule. The minimal composition report states `versionCodePolicy = "preserve-upstream"`.

`max-repo-asset-size = 104857600` is a repository-wide 100 MiB limit matching GitHub's Git blob limit for the published branch.
Oversized external assets are skipped before download, and the final publish tree is checked again before push.
An individual external app can set a lower `max-asset-size`, but it cannot increase the repository-wide limit.

## Provenance

Each successful publication writes `fdroid/provenance.json` to the `fdroid` branch.
It records the GitHub repository, release tag, immutable asset ID, package and version, APK hash, signer certificate, native ABI list, and final repository filename. Schema version 4 also records oversized built APK publication decisions and their final APK ZIP composition in `publicationDiagnostics`; these records explain why the GitHub Release APK was omitted from the F-Droid branch.

Existing verified APKs can be reused from the `fdroid` branch when their immutable asset IDs still match.
Actions cache is not required for correctness.

## Run synchronization locally

```sh
GH_TOKEN="$(gh auth token)" \
GITHUB_REPOSITORY=OWNER/REPOSITORY \
  ./scripts/sync-fdroid-releases.sh /tmp/fdroid/repo /tmp/fdroid/provenance.json
```

## Client URL

After the first publication, use the URL containing the repository fingerprint:

```text
https://raw.githubusercontent.com/OWNER/REPOSITORY/fdroid/fdroid/repo?fingerprint=SHA256_FINGERPRINT
```

The workflow reads this fingerprint from the signed `index-v1.jar`.


## Store presentation

`fdroid/store.toml` defines user-facing English summaries, descriptions,
categories and artwork by stable package identity. Patched apps retain their
unofficial-build and applicable patch-license notices; APK provenance and
source links remain separate from the store copy.

Publication reuses the validated Knit artwork cache (xxxhdpi legacy PNG).
External apps use their original upstream launcher/store artwork, pinned by
source commit and SHA-256 in the catalog. Only packages in verified APK
provenance receive explicit icons in `repo/<package>/en-US/`; the metadata
does not make an unavailable APK installable. F-Droid generates the
content-addressed icon files, and publication checks the indexed metadata and
icon digests before pushing the snapshot. Newly configured external apps
without a curated entry retain the existing generated metadata fallback.
