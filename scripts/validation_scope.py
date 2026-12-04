"""Select the extra MPP build gate from an exact Git tree comparison.

Only audited repository-only paths may skip the build. New/unknown paths,
manual runs and unavailable comparisons always request full validation.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPOSITORY_ONLY = frozenset("""
config.toml
build.sh
build-termux.sh
utils.sh
.github/workflows/fdroid.yml
.github/workflows/fdroid-watch.yml
scripts/add-release-app.sh
scripts/apk_composition.py
scripts/apkfab_inventory.py
scripts/apkpure_inventory.py
scripts/app_catalog.py
scripts/aptoide_inventory.py
scripts/benchmark-stock-cache.sh
scripts/benchmark_stock_cache.py
scripts/build_diagnostics.py
scripts/cache_handoff.py
scripts/cache_metrics.py
scripts/cache_prune.py
scripts/capture-build-stage.sh
scripts/ci_summary.py
scripts/fdroid_release_gate.py
scripts/fdroid_sources.py
scripts/fdroid_store.py
scripts/generate-fdroid-identity.sh
scripts/generate-package-identity.sh
scripts/googleplay.py
scripts/optimize_png.py
scripts/optimize_zip.py
scripts/patch_abi.py
scripts/patch_skip.py
scripts/pipeline_plan.py
scripts/publish-fdroid-snapshot.sh
scripts/publish_release.py
scripts/release_state.py
scripts/source_graph.py
scripts/source_plan.py
scripts/stock_bundle.py
scripts/stock_cache.py
scripts/stock_fingerprint.py
scripts/stock_policy.py
scripts/sync-fdroid-releases.sh
scripts/validate-repository.py
scripts/validate-repository.sh
scripts/validate_knit_branding.py
scripts/validate_photos_identity.py
scripts/version_fanout.py
scripts/write-build-result.py
scripts/write-reuse-result.py
scripts/write-reuse-results.py
scripts/write-variant-failure.py
README.md
CONFIG.md
""".split())
REPOSITORY_ONLY_DIRS = ("fdroid/", "module/", "bin/", "docs/", "tests/")
# Tests under kushion-patches/ itself are part of the Gradle build gate.
# Unknown files elsewhere, including new helper scripts, take the full path.


def requires_patch_build(paths: list[str]) -> bool:
    return not paths or any(
        path not in REPOSITORY_ONLY and not path.startswith(REPOSITORY_ONLY_DIRS)
        for path in paths
    )


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE)


def changed_paths(base: str) -> list[str]:
    if not re.fullmatch(r"[0-9a-f]{40}", base) or base == "0" * 40:
        raise ValueError("No usable comparison base")
    try:
        git("cat-file", "-e", f"{base}^{{commit}}")
    except subprocess.CalledProcessError:
        # Fetch only this commit, never all branches (fdroid is large).
        git("fetch", "--no-tags", "--depth=1", "origin", base)
    # Do not detect renames: check both removed and added paths.
    # NUL separation is independent of quoting, spaces and newlines.
    raw = git("diff", "--no-renames", "--name-only", "-z", base, "HEAD", "--")
    return [os.fsdecode(path) for path in raw.split(b"\0") if path]


def select(event: str, base: str) -> tuple[bool, str]:
    if event not in {"pull_request", "push"}:
        return True, "Manual or unsupported event: full validation."
    try:
        paths = changed_paths(base)
    except (OSError, ValueError, subprocess.CalledProcessError):
        return True, "Comparison unavailable: full validation."
    required = requires_patch_build(paths)
    reason = (
        "Patch/shared/unknown inputs changed, or no paths found."
        if required else
        "All changed paths are audited repository-only inputs."
    )
    return required, f"{reason} ({len(paths)} changed paths)"


def main() -> None:
    required, reason = select(os.environ.get("GITHUB_EVENT_NAME", ""), os.environ.get("VALIDATE_BASE", ""))
    value = str(required).lower()
    print(f"Build and Test Kushion Patches: {value}. {reason}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"build-patches={value}\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as output:
            output.write(f"## Validation scope\n\nPatch build: **{'run' if required else 'skip'}**. {reason}\n")


if __name__ == "__main__":
    main()
