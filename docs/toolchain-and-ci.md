# Locked toolchain and CI observability

`pixi.toml` defines the repository toolchain policy and `pixi.lock` is the resolved dependency authority. GitHub workflows do not install a separate JDK or Python runtime.

## Toolchain ownership

The root Pixi environment supplies Python, GraalVM, `fdroidserver`, and their transitive dependencies. `pixi.lock` pins the concrete packages for every declared platform. CI enters that environment through the local `.github/actions/setup-toolchain` composite action, which runs setup-pixi in locked mode and enables its project cache.

The JVM is GraalVM 25. `scripts/toolchain-info.sh` verifies the activated `java` and `keytool` and rejects a non-GraalVM runtime. There is no `actions/setup-java` fallback because a second JVM resolver would create another source of truth and another network bootstrap path.

Android Build Tools remain Google SDK components rather than Conda packages. Pixi still owns their lifecycle: `ANDROID_BUILD_TOOLS_VERSION` and the bounded SDK-manager timeout are activation variables in `pixi.toml`, and the `android-tools` Pixi task runs `scripts/ensure-android-build-tools.sh`. The helper reuses the runner SDK when the locked version is already installed and otherwise asks `sdkmanager` for that exact component. Workflows do not carry their own Android Build Tools version.

The setup-pixi cache restores the locked environment and therefore avoids repeatedly downloading GraalVM/Python packages. This is not a persistent GraalJIT machine-code cache: each new JVM process still profiles and compiles hot code for that process. Long-running or batched JVM work can benefit from GraalJIT warm-up; cross-run reuse currently comes from dependency/tool/input caches rather than saved JIT code.

The three hosted MPP build callers use `.github/actions/build-kushion-patches` to restore Gradle's downloaded dependency files and resolution metadata. The exact cache key includes the Gradle build declarations, version catalog and wrapper files. Gradle still runs the existing `test buildAndroid` tasks and the MPP handoff is generated on every build. The cache is saved after a successful build; it does not contain project build outputs, Gradle user properties, credentials or signing keys. A cold or incomplete dependency cache still requires repository access.

## Validation scope

Every `Check Repository and Patches` run executes `Check Repository` under the locked Pixi toolchain.
Build and Test Kushion Patches additionally compiles/tests the MPP and prepares Knit artwork when patch inputs, shared tooling, the validation workflow, or unknown paths change.
The Patch job's first step after checkout compares the checked-out tree with the PR base or the push event's previous commit, fetching only the specific base if needed.
It uses an explicit list of audited repository-only inputs in `scripts/validation_scope.py`; F-Droid, stock acquisition, packaging and their repository tests do not require a redundant MPP build.
Renames include both old and new paths. Manual runs, unavailable comparisons and unknown paths request full validation.
Scope selection uses only runner Git and standard-library Python. The two validation jobs run in parallel; an explicit repository-only result skips toolchain setup, artwork preparation, MPP build/test and artifact upload within the Patch job. The job still starts a runner and checks out the source.
The production Update pipeline and artifact validation are unchanged.

## Actions summaries

Verbose stage output is diagnostic data, not the primary user interface. Source, Stock, and Patch keep full captured logs in short-lived artifacts, while every stage also writes a compact structured handoff and a `$GITHUB_STEP_SUMMARY` section.

The normal UI therefore exposes:

- `Plan`: release/generation, candidate versions, architecture policy, scheduled outputs, and opportunistic outputs.
- `Source`: whether a version became usable, selected strategy/providers, available/missing build outputs, and structured provider-attempt diagnostics such as wrong ABI, HTTP failure, metadata failure, or version mismatch.
- `Stock`: cache/success/unavailable/failure outcome, failure category/class, and the stock source fingerprint when available.
- `Patch`: cache/success/failure outcome, compatibility class, and the concrete diagnostic reason/evidence when the patcher reports one.
- `Variant`: ready/reused/skipped/failed state and published artifact digest metadata.
- `Release`: newly uploaded assets and every required pending variant with target, version, architecture, mode, category, and reason.
- `F-Droid`: why the change gate fired and the provenance records added or removed by publication.

Each Package job uploads a tiny `result-*` metadata artifact independently of the large APK/module artifact. Source jobs similarly upload a `summary-source-*` metadata artifact without the verbose acquisition log. Final aggregation therefore does not download every APK just to report status.

## Final pipeline summary

`Check Publication Results` downloads only the build plan and compact Source/Variant/Release/F-Droid metadata. `scripts/ci_summary.py pipeline` produces both a Markdown job summary and `pipeline-summary.json`, retained as a small artifact for later diagnosis or automation.

The final summary contains stage results, outcome counts, newly published Release assets, failed source candidates, F-Droid changes, and the full pending-required table. A failure such as `PENDING_COUNT=2` is therefore accompanied by the two actual variant keys and their reasons rather than requiring a search through matrix logs. Pending rows distinguish the logical required version from the best-progress candidate that was actually attempted. A separate candidate-attempt table then shows every observed declared/forward-probe version, its compatibility class, furthest stage, structured category/class, reason, and relevant provider rejections. `pipeline-summary.json` retains the same history in `pending[].candidateAttempts` and the flattened `pendingAttempts` list for automation.

The summary renderer intentionally uses the Ubuntu runner's built-in Python and only the standard library. This is a recovery boundary: if the Pixi/GraalVM bootstrap itself fails, the final job should still be able to explain the workflow failure. Build, signing, source, release, and F-Droid logic continue to use the Pixi-locked environment.

Candidate incompatibility remains data until publication evaluation. Failure handoffs use explicit categories (for example `wrong-abi`, `patch-incompatible`, `network-failed`, or `stock-failed`) plus a broader failure class so compatibility/input failures can be distinguished from infrastructure/tooling failures without parsing raw logs again. Runner/toolchain infrastructure failures remain failures. The final publication check fails once when planning/build infrastructure, Release/F-Droid publication, or a required publication variant is incomplete; optional auto-discovered architectures do not become required solely because they were probed.
