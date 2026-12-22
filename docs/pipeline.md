# Update pipeline

The update workflow builds only variants that need work. A variant is one `app × architecture × mode` output. The matrix still calls the selected app key a `target`, but there is no separate target catalog in `config.toml`.

The pipeline deliberately separates network acquisition, stock materialization, patching, final packaging, and publication:

1. `Plan` resolves patch-supported version candidates, architecture policy, immutable patch assets, and pending output variants. For the normal `version = "auto"` path it does not query stock providers; that network boundary belongs to Source.
2. `Source` discovers metadata once per app and ranks eligible versions per ABI. For `version = "auto"`, this includes all provider-advertised versions newer than the declared boundary. The Update controller dispatches exact-version candidate runs on the same commit, with only the unresolved variants selected for that wave. Every child retains the Source / Stock / Patch / Package stages and existing signer and cross-source gates. Only the parent publishes. Candidate incompatibility advances the ranking; temporary and security failures do not cause an exhaustive scan.
3. `Stock` fans out by architecture. It has no primary stock network path and no signing secret. It validates the prepared source payload and applies a size policy: smaller inputs become a fingerprinted standalone APK; inputs of at least 64 MiB remain a verified normalized source handoff.
4. `Patch` fans out by patch profile. It verifies the stock handoff and checks its result cache before materialization. On a miss it materializes any deferred input, applies the selected patch bundle and the same-source Kushion Patches pass for both Knit APK and module targets, including the required account-scoped backup patch for Photos, then emits `patched.apk` plus a checksummed `patch.json` contract.
5. `Package` applies required notices, packs modules, runs `zipalign`, signs final APKs, verifies signatures and alignment, and checks package and Knit launcher identities.
6. `Release` combines successful results with compatible previous assets, applies publication consistency, updates the GitHub Release, and only then advances build state.
7. `Release` also emits a compact publication handoff containing the assets uploaded by this run. F-Droid consumes that handoff before its normal Release-API/provenance comparison, so newly published APKs do not depend on immediate API consistency.
8. F-Droid is checked and published independently when either the publication handoff contains an eligible APK or its persisted provenance is stale.

Candidate rejection is data until final publication evaluation. Source/Stock/Patch candidate commands are captured into diagnostic artifacts and report status handoffs rather than failing every downstream matrix node. The handoff also classifies recognized failures and retains bounded evidence/provider attempts, so later stages do not have to reinterpret the raw log. Each stage emits a compact GitHub job summary. After every compatible version/source candidate has finished, one final `Check Publication Results` job aggregates only small metadata handoffs and fails when planning/build infrastructure, publication infrastructure, or a required publication variant is incomplete. Its summary separates the logical requirement from the candidate that reached the furthest stage and lists the complete candidate-attempt history, so a failure belongs to one domain instead of cascading through later stages or requiring manual log archaeology.

## Minimal standalone composition

The source inventory preserves every split and its dimension, selector, bytes, hash, and provider provenance. Selection for a standalone APK occurs at the existing `merge_split_dir_unsigned` boundary. The direct-container, shared partition, prepared branch, and deferred Stock import paths pass the requested architecture to that boundary.

For a concrete ABI, `scripts/stock_bundle.py standalone` reads compiled manifests and resource tables with `aapt2`. It requires one base APK and pure base-owned configuration splits with matching package and version code. It selects base, the requested ABI, and configurations required by resource coverage or declared split types. It omits locales with complete base default coverage. It selects the highest complete density, or keeps the density set if coverage requires it. No ZIP entry is deleted from a retained split.

APKEditor merges only that selected directory. The merge retains original signing metadata for primary patches that consume upstream certificates; it does not preserve a valid signature on the modified APK. The original input APKs remain the signer-verification authority. Every primary patch receives the prepared Stock directly, with original retention disabled. For non-root APKs, Morphe's rebuild-time ABI filter excludes unwanted native library entries. Morphe Desktop treats a keep-set with no input ABI in common as no trimming. A root module therefore patches intact Stock and then removes native entries from the intermediate patched base only; the original Stock remains unchanged. The base is independently checked for zero native libraries before handoff, and the final package is aligned and signed again. Knitstagram's Piko v3.12 signer contract validates the two static DER certificate strings in the injected InstagramSignature DEX class against the independently recorded original and rotated certificate fingerprints. The original must also match the configured upstream signer pin; the rotated runtime certificate does not grant trust to additional Stock signing identities. The legacy manifest metadata is no longer required. Both patch handoff and final APK run this validation. Final distribution signing is unchanged. `verify-standalone` then verifies package/version identity, the complete resource ID set, and removal of split requirements. Unknown topology fails before patching. The full source inventory remains available for signature checks and module split embedding. Explicit universal builds use the existing full-set composition path. They are independent outputs, not prerequisites for concrete ABI outputs.

`stock.standalone-selection.json` accompanies immediate Stock and Patch handoffs. It records the input and selected byte counts, member hashes, omission reasons, and the explicit `preserve-upstream` version-code policy. Deferred Stock keeps its existing normalized input contract and creates the same report when Patch materializes it. The planner already includes these source files in its input/profile digests, so changed composition invalidates prior output identities.

Locale omission selects the base language fallback. Density omission uses Android scaling from the highest complete retained density. This path does not guarantee an APK below 100 MiB: base code, assets, or required splits can exceed the publication limit. Feature modules, custom assets in configs, mixed qualifiers, and unproven dependencies remain unsupported in the minimal path.

## Build plan

`scripts/pipeline_plan.py` reads `config.toml` and the current build state. The workflow reads `update/build-state.json` through the GitHub Contents API; it does not fetch the `update` branch merely to inspect one file. The branch is shallow-fetched only when a successful release actually needs to write new state.

For patch-pinned/`auto` targets, the planner does not query Archive, APKMirror, APKFab, Aptoide, APKPure, or Uptodown for stock availability. It resolves the patch-declared candidate set and a forward-probe budget; Source performs the cross-provider comparison later. Provider-advertised versions newer than the declared boundary are therefore evidence-driven probes rather than versions guessed by the planner. (`latest`/`beta` still require lightweight pre-plan version discovery because the current state schema needs a concrete version before an `inputId` can be constructed, and forward probing is disabled for those explicit policies.)

The planner calculates an `inputId` for each desired variant. The ID covers inputs that can change the output, including stock/version policy, split-normalization code, patch assets, patcher, configuration, and package identity. It also calculates two patch-specific hashes:

- `patchAssetHash` identifies the resolved CLI/patch release assets and the same-source Kushion MPP for both Knit APK and module targets. It is suitable for a verified prebuilt cache key.
- `patchProfileHash` identifies mode-dependent patch semantics, stock preprocessing, package-identity/GmsCore policy, patch configuration, and patch assets. A Package job refuses a patch handoff produced for another profile.

APK and module profiles currently differ: the patched module base removes native libraries after primary patching while the APK retains the selected architecture (all for universal), and their package-identity/GmsCore policies differ. They therefore remain separate patch jobs. The hash contract makes future deduplication safe if two profiles ever become genuinely identical instead of assuming that two modes can share patched bytes.

### Architecture priorities

Source planning distinguishes publication optionality from acquisition priority. Explicitly configured architectures are `required`: a compatible version is rejected when one is missing. Auto-discovered architectures remain optional publication capabilities, but their source priority is `desired`: the broad-source planner tries to cover as many of them as possible before accepting a narrower candidate. A true `optional` source priority is supported for capabilities that should have even lower acquisition weight.

With no explicit architecture configuration, `auto` probes `universal`, `arm64-v8a`, `arm-v7a`, `x86_64`, and `x86`. A currently unavailable auto ABI is probed again on a later update rather than being marked permanently satisfied.

## Source acquisition DAG and Bundle-first planning

`Source` does not use the downloader adapter array as a first-success fallback chain. Before stock payload transfer it probes **every configured provider** for version metadata in parallel and persists the observations plus the resulting dependency graph as `source-graph.json`. The graph has discovery nodes, patch-compatible version nodes, reusable broad-acquisition nodes, and per-ABI branch nodes. Edges make the intended order inspectable instead of hiding it in nested shell loops.

`Plan` defines the patch-declared version candidate set. Source compares provider observations first and may prepend a bounded set of advertised versions newer than the newest declared candidate. These nodes are marked `forward-probe`, not silently promoted into the patch compatibility declaration. Declared versions explicitly advertised by at least one provider outrank declared versions that can only be blind-probed. A provider whose metadata endpoint fails or cannot enumerate versions remains an explicit low-priority probe node, because an exact-version download endpoint can still work. This avoids both extremes: a flaky listing endpoint does not erase a viable transport, but an adapter's position in a shell array no longer decides the chosen version.

For each version node, the DAG traverses reusable broad candidates before expanding ABI-specific nodes. Broad candidates are still shape-first: APKMirror can plan release-wide Bundle/APKM/APKS rows without payload transfer, APKPure can request multiple ABIs through `apkeep`, and Archive/Uptodown/direct transports can expose reusable containers when available. APKFab is intentionally absent from this broad set: its inventory is device-profile-specific, so it participates only in exact-version ABI branch traversal. A complete one-artifact candidate terminates broad traversal because later nodes cannot improve requested coverage or download count. If a broad node only covers part of the desired auto-ABI set, Source continues to later broad nodes before falling back to branch acquisition.

APKMirror is especially useful because its release page can be inventoried before payload transfer. `scripts/source_plan.py` evaluates release rows, hard-gates required architecture coverage, then ranks plans by desired coverage, true optional coverage, total requested coverage, fewer artifacts, Bundle breadth, Android compatibility, and density breadth. It can therefore choose one broad Bundle rather than independent ABI APKs when both exist.

Other providers return a broad candidate when their transport supports it. The generic source evaluator accepts either a split container or a reusable standalone APK, but **runtime ABI compatibility is not treated as derivability**. A flattened standalone APK has lost the split boundaries required for clean ABI-selective normalization: an ABI-independent or genuinely multi-ABI APK can back only `universal`, while a standalone APK with exactly one native ABI can back only that ABI. Split containers may back each ABI that can actually be materialized. `universal` is advertised only for ABI-independent containers or containers with more than one concrete ABI; a single-ABI APKM is therefore never relabeled as universal. APKMirror-planned standalone artifacts are re-inspected after download, so incorrect store metadata cannot turn a fat APK into a fake ABI-specific branch.

A partial broad result is useful rather than terminal. Source preserves the branches it can derive (for example an APKPure fat APK as `universal`) and continues the DAG only for the missing desired/optional architectures. Partitioned broad containers are materialized into self-contained branches before results from another provider are mixed in, producing one hybrid branch plan with per-branch provenance. Within each missing architecture, Source evaluates every successful provider candidate instead of stopping at the first runnable APK. Source ranks each candidate with these rules:

1. Reject a candidate if Stock cannot build the requested architecture.
2. Prefer candidates that cover required architectures and keep required configuration splits.
3. Prefer usable split topology (`BUNDLE`) over a flat standalone APK (`APK`).
4. Within the same topology class, prefer the lower `estimatedStandaloneBytes`.
5. Use provider priority only to break exact-size ties.

`branch.json` and `source.json` record `estimatedStandaloneBytes`, `sizeEstimateBasis`, `sizeEstimatePolicy`, and `sizeEstimateEvidence`. The estimate follows the configured `stock-split-policy`. `preserve` counts the complete target-ABI install set. `minimal` calls the same Stock minimal-split proof used during materialization; a proof failure rejects that Source candidate instead of falling back to preserve bytes. The policy is part of the Source cache key because it can change candidate ranking. The prepared-Stock storage threshold and module embedding policy belong to Stock identity instead; changing them does not invalidate acquired Source payloads. These fields show which APK bytes the estimate counts and which split rule produced the estimate. A YouTube arm-v7a bundle can exclude foreign ABI splits. An Instagram arm64 bundle keeps its required density split and therefore reports no false saving. APKFab exact-version XAPKs use the same pinned-signer, package/version, split-shape, and security checks as other third-party transports.

If no broad DAG path satisfies the required capabilities, that version's acquisition job expands its architecture nodes. Each architecture traverses only providers represented by the discovery graph for that version: positive version advertisements first, then explicit probe nodes. Acquisition-time metadata failures are negatively memoized for that provider/locator, so a listing endpoint blocked by a WAF is not retried once per missing ABI. A downloaded payload that is proven unusable for a requested branch (for example a store returns an arm-v7a split bundle for an arm64 request) is also memoized by provider/version/architecture/content SHA within that acquisition run; the identical payload is not re-inspected as the same architecture candidate. The rejection stays branch-specific and does not poison another ABI/provider or weaken signer/security checks. This is search-graph traversal after a global discovery phase, not a provider-array fallback policy. Candidate versions are separate matrix nodes, so an acquisition or patch failure on one version does not cancel siblings; only source-ready versions fan out into Stock/Patch/Package. Ranked execution advances an individual ABI/mode after a confirmed source acquisition failure or an explicit compatibility rejection, including partial source coverage. Unavailability is not recorded as incompatibility or persisted as a negative cache. Security, identity, unknown input and infrastructure failures block that requirement; other verified results remain usable. The finite ranking and existing workflow timeout bound traversal.

`source.json` schema v2 records the selected path's status, requested/available capabilities, required/desired/optional coverage and misses, chosen source/strategy, and acquisition-time verification. `source-graph.json` records the wider search that led to that choice, including versions discovered outside the current patch-compatibility boundary for diagnostics. Stage-only execution checks `source.json.status`; the existence of metadata alone is never success.

## Source trust and provenance

Every third-party upstream package has a pinned Android signing certificate. Split containers are checked split-by-split before merge. Source acquisition then produces a canonical stock security fingerprint from package/version metadata, permissions, exposed manifest components, DEX content, and native libraries. ZIP metadata and signing-block bytes are intentionally excluded from the comparison digest.

Cross-source verification belongs to `Source`, because it answers whether the acquired upstream bytes are credible. For a source that requires corroboration, the source stage tries an independently configured provider of the same exact version/architecture. Independence is based on normalized provenance family/domain rather than downloader label, so two URLs that ultimately use the same provider do not count as two votes. A matching canonical fingerprint is recorded; no independent source is non-fatal when the upstream signer pin and local fingerprint are valid; a real fingerprint disagreement quarantines that candidate and can cause source selection to try another candidate/version.

There is intentionally no separate `Verify` matrix job. Stock does not re-download another store, and provenance checking can no longer accidentally invoke split acquisition, merge, or signing on every ABI runner.

## Offline stock materialization

After Source, each architecture job downloads only its prepared handoff. A partition strategy downloads the dimension-classified common inventory (`core`, `density`, `locale`, `feature`, and `other`) plus its ABI bucket; `universal` downloads the common inventory and every ABI bucket that Source actually advertised. A branch strategy downloads only that branch payload.

The inventory reports each outer container member's original path, APK payload size, compressed container-member size, uncompressed APK ZIP-entry totals when the payload is a readable APK, and SHA-256. Dimension byte totals distinguish APK payload bytes from the store container's compressed transfer bytes. Classification uses exact base names and ABI library/layout evidence first, then conventional split-name patterns for density, locale, and feature selectors; it does not decode binary Android manifests or infer categories from APK contents beyond native libraries. Unrecognized members remain in `common/other` and are included in every architecture's install set. These categories support diagnostics and cache grouping; they do not establish that a split can be published independently.

APKEditor merge is explicitly unsigned at this stage. `merge_split_dir_unsigned` does not call `sign_apk`, so Source and Stock do not need package signing secrets. The Stock job runs with `BUILD_STOCK_OFFLINE=true`, validates the source verification handoff, normalizes the selected split set, calculates a security fingerprint for the exact merged bytes, and exports `stock.apk`, `stock.json`, and `stock.security.json`. Only the selected split set is retained when a module explicitly needs embedded stock splits.

Cache v3 uses the selected raw APK payload size as an offline decision boundary. At **64 MiB or larger**, Stock exports `stock.json` schema v2 and a `source/` directory containing only the selected normalized install set and its bound acquisition metadata. This handoff has an `inputSha256` over its axes, policy, Source cache identity and exact file digests. It contains no merged `stock.apk` and is never saved as another prepared-stock Actions cache. Common and per-ABI Source state remains the reusable boundary. Universal selects every advertised ABI bucket; a concrete ABI selects common plus that ABI. Large standalone source branches follow the same policy and need no merger.

Below the threshold, Stock keeps schema v1 `stock.apk`, `stock.json` and `stock.security.json`. Only complete handoff directories smaller than 64 MiB may be cached, including any embedded stock splits. An input that expands past the cap during merge is handed off for this run without persisting prepared stock.

`BUILD_STOCK_ONLY` completes after the stock handoff passes `stock_cache.py identity` for the requested target, version, architecture, and Source cache key. This check accepts both the prepared APK and the normalized source representation. A deferred handoff must pass the exact file digest, policy, signer/security state, and provenance checks without materialization. Metadata or payload presence alone is insufficient. The optional `skip.json` completion path remains available.

Patch verifies the normalized handoff before deriving its cache key; a valid Patch-result hit needs no standalone stock APK. A miss rechecks the original signer pins, selects the install set, merges it with APKEditor, applies the current deny-hash/indicator/package/version fingerprint gates to the exact merged bytes, and inherits acquisition-time corroboration offline. Modules materialize stock again in Package when they need to embed it. Package APK mode consumes the verified Patch handoff without materializing stock.

Source retains its existing representative merge/security check at acquisition time. Large normalized Stock handoffs defer their per-architecture merge; cold Source acquisition still performs its trust checks. The preceding standalone-stock description applies to the smaller-input path.

The old hidden `merge → release sign` side effect is forbidden because it made Source, Stock, and provenance checks depend on `APK_KEYSTORE_PASSWORD` merely to inspect a split set.

## Patch and package handoffs

Patch verifies the SHA-256 and metadata of the Stock handoff before using it. Morphe still signs its intermediate as part of patch execution, but that intermediate is not a published artifact. Patch stops before NOTICE injection, APK final alignment, release finalization, or module packing.

A successful Patch job uploads `patched.apk` and `patch.json`. The metadata contains target, package, version, architecture, mode, SHA-256, patch source/version, auxiliary NOTICE requirements, and `patchProfileHash`. Package verifies all of these fields before accepting the handoff. Package-only execution does not reacquire the Morphe CLI or patch bundle and cannot silently re-run the patcher if the handoff is missing. If patch execution exits successfully with a schema v1 `skip.json`, Patch reports `skipped/unavailable` for an optional variant and Package does not run; a skip for a required variant remains a failure. Skip handoffs are not saved as successful Patch cache entries.

Package then performs all final ZIP mutations and runs:

```text
required NOTICE mutation
→ zipalign -P 16 -f 4
→ final package signature
→ apksigner verify
→ zipalign -c -P 16 4
```

CI resolves `zipalign` and `apksigner` from the same Android Build Tools version. The bundled apksigner JAR remains only a local fallback. This keeps patch fingerprint failures in Patch and alignment/signing failures in Package.

`fail-fast: false` applies to architecture and patch/package matrices. Package uses `always()` with a Stock-success gate and independently attempts to download each matching patch artifact, so one failed patch mode does not suppress a successful sibling mode.

## Publication consistency and fallback

Successful variants are combined with known-good previous assets. A previous asset counts as reusable only when its version-specific `inputId` is still compatible with the current plan and the release asset still exists. One base variant (`app × architecture × mode`) may have several successful app versions in the same Release: all are retained as assets, while `build-state.json::variants` points at the newest compatible version for consumers that need one preferred result. `artifactsByInputId` indexes every compatible published result so a later scheduler run can skip Stock/Patch/Package for an already-built input.

`publish-consistency` supports `variant`, `target`, and `global`. The repository default is `target`. If any **required** variant for an app has neither a new success nor a compatible previous fallback, newly successful results for that same app are held rather than publishing an accidental half-update. Auto-discovered optional ABIs do not block the target. Other apps remain independent, so one broken target still does not prevent unrelated releases.

Held outputs are reported separately from unavailable auto variants and pending failures in `build-state.json` and the Release notes. State advances only after the corresponding assets have been published.

A retry for the same generation reuses the same numeric release tag. The Release also carries `patched-kushion-build-state.json`, so a later run can recover after an asset upload succeeded but the `update` branch write failed.

## Cache policy

Actions cache is a disposable cross-run acceleration layer; every restored handoff is validated before it can enter the next DAG stage:

- `apkeep` and APKEditor use a helper cache under `PATCHED_KUSHION_CACHE_DIR/tools`. Automatically downloaded entries are looked up from pinned GitHub release metadata and revalidated against the release SHA-256 before execution. An executable without a usable release digest is job-local and is not persisted.
  The workflow also uses a runner/architecture restore prefix, so harmless helper-code edits can reuse older versioned entries; digest validation still gates execution and a valid hit is not downloaded again.
- Morphe/Piko/De-Vanced CLI and patch assets use `PATCHED_KUSHION_CACHE_DIR/patches`, keyed by the planner's `patchAssetHash`. Cached release assets are revalidated against GitHub's release digest; assets whose release metadata has no digest remain job-local.
- Successful Source payloads use v3 keys by app/version, requested architecture coverage, source URLs/policy, signer pins, stock-security policy, and implementation digest. Patch release metadata is excluded, so changing only patch releases does not redownload upstream bytes. `source.cache.json` binds the expected Source cache identity to SHA-256/size records for source, partition/branch and security metadata and payloads. Restores validate these records before reuse. A mismatch fails; actual eviction after planner discovery retains the explicit cache-race recovery path.
- Small prepared Stock handoffs use v3 keys per version/architecture, Source cache identity and `stockPolicyHash`. The planner hashes the 64 MiB policy and merger choice; workflow keys also hash the materialization and validation code. `stock.apk`, its SHA-256, and its security fingerprint must agree before a hit can bypass normalization. Large normalized handoffs are excluded from this cache.
- Successful Patch handoffs are cached by version/architecture branch, `patchProfileHash` (including Patch implementation inputs), validated Stock input identity, and a composite digest of the configured BKS and PKCS#12 keystores, key alias and signer name. The Stock identity also binds the standalone composition report when present. This conservative identity is computable before the locked JVM is restored, so a Patch-result cache hit can bypass the large Pixi/toolchain cache entirely. A new patch bundle/profile changes `patchProfileHash`; changed stock bytes change the stock digest; rotating or re-encoding the signing identity changes the signing digest. Any of those naturally misses the cache. Manual `force_build=true` bypasses the Patch-result cache but may still reuse already verified Source/Stock inputs. Final Package still runs for a new generation, which is important because module `versionCode` follows the numeric Release tag.
- Stage caches are restored before heavyweight toolchain caches whenever their identity can be computed from checkout metadata and small handoff inputs. Source, Stock, and Patch cache hits therefore validate and hand off without restoring the ~hundreds-of-megabytes Pixi environment; Package also delays toolchain setup until after reuse/patch-status gates. Cache misses still enter the same setup-pixi project cache. `pixi.lock` pins Python, GraalVM 25, `fdroidserver`, and transitive packages. Android Build Tools stay official SDK components, but their version and bounded `sdkmanager` lifecycle are exposed through the Pixi `android-tools` task.

Patch-result v4 keys separate the Patch recipe from final publication `inputId`. They use the prepared APK SHA-256 (and any composition report digest) for schema v1, or `inputSha256` for schema v2. The normalized identity binds exact selected source bytes and metadata to the current policy; changed input, patch profile or signing identity misses the cache. A warm normalized Patch hit bypasses both APKEditor and heavyweight toolchain restoration.

Source, Stock and Patch cache actions emit `cache-metrics.json` with action wall time, logical restored/requested bytes, hit state, exact cache key and compressed archive bytes when GitHub cache inventory exposes them. API visibility/telemetry failures record an explicit unavailable observation and do not change validation. Action logs retain transfer details. Stage artifacts and summaries retain `cache-policy.json`, `preparation.json` and `materialization.json` for input bytes, preparation cost, deferred state, materialization cost/bytes and merge count. Cached historical merge timings are replaced with zero current work on a hit.

The [cache-v3 evidence](cache-v3-evidence.md) records the local benchmark procedure and its limits. Patch caching still stores a full patched APK. Replaying a delta against merged stock would require materialization on the warm Patch path that v3 now skips; no measured paired-input result currently justifies adding that dependency.

Private signing material is never cached; only the composite signing-input digest participates in a Patch cache key. GitHub Release assets remain the publication/state boundary rather than being treated as an Actions cache. Pixi cache reuse restores the JVM distribution and environment, not GraalJIT-compiled machine code from a previous runner process.

## F-Droid publication

F-Droid state is independent of whether the current run built an APK. `pipeline.yml` and `fdroid-watch.yml` read `fdroid/provenance.json` with the GitHub Contents API rather than fetching the `fdroid` branch just to inspect one file. The F-Droid workflow still performs a shallow fetch/worktree only when it must update and push that branch.

`scripts/fdroid_release_gate.py` first checks the exact APK assets uploaded by the current `Release` job. Assets over `max-repo-asset-size` stay on GitHub Release but do not trigger the Git-backed F-Droid repository. This direct handoff closes the short consistency window in which an immediately repeated GitHub Releases API query may not yet expose a just-uploaded asset. `scripts/fdroid_sources.py check` still compares the full selected Release asset set with F-Droid provenance, covering external releases, old missed publications, and later state refreshes. If neither check changes anything, publication stops. Otherwise the reusable F-Droid workflow verifies the selected assets, updates the repository, and pushes state. Its Pixi environment is cached, but the F-Droid repository signing identity is never cached.

## Failure behavior

Only successful writes advance state. The effective flow is:

```text
Plan
  → Source + provenance verification
  → offline Stock materialization
  → Patch
  → Package
  → Release publication / target consistency
  → save update state
  → check F-Droid state
  → publish F-Droid when needed
  → final publication health
```

Targets run independently. Source discovery runs once per target; candidate versions then acquire in parallel, each source-ready version fans out architecture Stock jobs, and each stock branch fans out its required Patch/Package modes. Routine candidate misses and compatibility rejections remain ordinary diagnostic output; their full stage logs are retained in handoff artifacts while the console prints only a bounded tail. Downstream stages read explicit ready/failed handoffs and skip rejected candidates instead of repeating the same error. Compact Source/Variant metadata is uploaded separately from large payload artifacts, and `Check Publication Results` renders a Markdown/JSON summary before evaluating the exit status. A failed publication check therefore states which required publication output remains pending and why.

### Native ranked wave scheduling

The Update and ranked validation workflows call the same generated `ranked-target.yml` DAG. `evaluate-wave.yml` selects candidates with `next_ranked_wave`, preserving per-ABI ranking, exact reuse, source availability and security/identity gates. A wave uses a matrix of exact-version `build.yml` calls; completed requirements do not enter later matrices. All source and build artifacts are handed off within the same run. The wave namespace is separate from the cache and build-input identities. Each exact-version build records its completion from its own native `needs` results. Evaluate uses that identity-bound completion, not the aggregate matrix result, when interpreting missing or unavailable variants. A missing completion is an infrastructure failure; a failed sibling candidate cannot prevent a proven source fallback. Evaluate checks the bytes and identities of new artifacts, emits normalized publisher handoffs, and keeps a compact same-run ledger. Publication independently validates artifact digests. There are no workflow dispatch or run-status API calls in the scheduler.

Generate the checked-in topology with `python scripts/generate-ranked-workflow.py`. The initial capacity is 32 waves (the observed production graph had up to 29 ranked versions). Pending candidates at the last wave explicitly fail the workflow; capacity exhaustion is not a successful search or compatibility rejection. Later skipped jobs do not allocate runners. Increase the generated capacity if actual ranking requires it; do not truncate the graph.

`Test Candidate Scheduling` runs on changes to the scheduler and its affected build workflows. A controlled scenario creates small real Android APKs, exercises native scheduling, partial coverage, source fallback, a concurrent controlled infrastructure failure, security stop, and artifact validation. `Test APK Build` runs a representative KnitMusic ARM64 build that uses the actual discovery, Source, Stock, Patch and Package jobs with ephemeral per-job test signing identities and independent APK signature/alignment checks. The test plan gets the pinned Bouncy Castle JAR once, caches only that public dependency, and uploads it for the Patch and Package test jobs. Both jobs check its digest through the existing signing helper; no signing key is shared or cached. This checks production packaging behavior, not runtime identity continuity. The validation caller does not inherit release secrets or run publication. Official Update remains main-only and preserves the existing release signing boundary.
