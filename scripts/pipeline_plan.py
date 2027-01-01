#!/usr/bin/env python3
"""Plan patched-kushion build variants from configured inputs and saved state."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
from typing import Any
from kushion_patches import planned_bundle
from stock_policy import POLICY as STOCK_CACHE_POLICY
from release_state import migrate_release_state
from version_fanout import (
    DECLARED_CODE_POLICY,
    candidate_input_id,
    normalized_code_policy,
)

SCHEMA_VERSION = 1


def die(message: str) -> "NoReturn":
    raise SystemExit(message)


def gh_json(endpoint: str) -> Any:
    proc = subprocess.run(["gh", "api", endpoint], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        die(f"gh api {endpoint} failed: {proc.stderr.strip()}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        die(f"gh api {endpoint} returned invalid JSON: {exc}")


def gh_json_optional(endpoint: str) -> Any | None:
    proc = subprocess.run(["gh", "api", endpoint], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def release_for(repository: str, version: str) -> dict[str, Any]:
    if version == "latest":
        value = gh_json(f"repos/{repository}/releases/latest")
    elif version == "dev":
        releases = gh_json(f"repos/{repository}/releases?per_page=100&page=1")
        if not isinstance(releases, list) or not releases:
            die(f"{repository}: no releases found")
        value = releases[0]
    else:
        value = gh_json(f"repos/{repository}/releases/tags/{version}")
    if not isinstance(value, dict):
        die(f"{repository}: unexpected release response")
    return value


def pick_asset(release: dict[str, Any], kind: str, repository: str) -> dict[str, Any]:
    assets = [a for a in release.get("assets", []) if isinstance(a, dict)]
    if kind == "patches":
        matches = [a for a in assets if str(a.get("name", "")).endswith(".mpp")]
    else:
        matches = [a for a in assets if str(a.get("name", "")).endswith(".jar")]
        if len(matches) > 1:
            preferred = [
                a for a in matches
                if str(a.get("name", "")).endswith("-all.jar")
                and "-dev" not in str(a.get("name", ""))
            ]
            if len(preferred) == 1:
                matches = preferred
    if len(matches) > 1:
        stable = [a for a in matches if "-dev" not in str(a.get("name", ""))]
        if len(stable) == 1:
            matches = stable
    if not matches:
        die(f"{repository}: release {release.get('tag_name')} has no {kind} asset")
    asset = matches[0]
    asset_id = asset.get("id")
    if not isinstance(asset_id, int) or isinstance(asset_id, bool):
        die(f"{repository}: selected asset has no numeric id")
    return {
        "repository": repository,
        "releaseTag": str(release.get("tag_name", "")),
        "assetId": asset_id,
        "assetName": str(asset.get("name", "")),
        "digest": str(asset.get("digest") or ""),
    }


def sha_json(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def variant_input_id(
    item: dict[str, Any],
    version: str,
    code_policy: str = DECLARED_CODE_POLICY,
    actual_version_code: Any = None,
) -> str | None:
    try:
        return candidate_input_id(
            item, version, item["arch"],
            code_policy=code_policy,
            actual_version_code=actual_version_code,
        )
    except (KeyError, SystemExit, ValueError):
        return None


def file_digest(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for path in sorted(paths, key=lambda p: str(p)):
        if not path.is_file():
            continue
        h.update(str(path).encode() + b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schemaVersion": SCHEMA_VERSION, "variants": {}}
    try:
        state = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        die(f"invalid build state {path}: {exc}")
    if not isinstance(state, dict) or state.get("schemaVersion") != SCHEMA_VERSION or not isinstance(state.get("variants"), dict):
        die(f"unsupported build state in {path}")
    return migrate_release_state(state)


def release_tag_for_generation(repository: str, generation: str) -> str:
    releases = gh_json(f"repos/{repository}/releases?per_page=100&page=1")
    maximum = 0
    marker = f"<!-- patched-kushion-generation:{generation} -->"
    if isinstance(releases, list):
        for rel in releases:
            if not isinstance(rel, dict):
                continue
            tag = str(rel.get("tag_name", ""))
            if marker in str(rel.get("body", "")):
                return tag
            if tag.isdigit():
                maximum = max(maximum, int(tag))
    return str(maximum + 1)


def safe_key(target: str, arch: str, mode: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", target.lower()).strip("-")
    return f"{base}--{arch}--{mode}"


AUTO_ARCHES = ["universal", "arm64-v8a", "arm-v7a", "x86_64", "x86"]


def normalize_arch(value: str) -> str:
    # Legacy `all` selected the builder's catch-all path. It now means the new
    # automatic output policy; concrete universal artifacts are always named
    # `universal` so policy and artifact identity cannot be confused again.
    return "universal" if value == "all" else value


def variant_axes(
    target: str, target_cfg: dict[str, Any]
) -> tuple[list[str], list[str], set[str], str]:
    arches_cfg = target_cfg.get("arches")
    optional_arches: set[str] = set()
    policy = "explicit"
    if arches_cfg is not None:
        if not isinstance(arches_cfg, list) or not arches_cfg or not all(isinstance(x, str) for x in arches_cfg):
            die(f"{target}: arches must be a non-empty array of architecture names")
        arches = list(dict.fromkeys(normalize_arch(x) for x in arches_cfg))
    else:
        arch_cfg = str(target_cfg.get("arch", "auto"))
        if arch_cfg in {"auto", "all"}:
            arches = list(AUTO_ARCHES)
            # Auto outputs are opportunistic capabilities. Every run probes all
            # standard ABIs plus a universal artifact and publishes whichever the
            # configured stock sources can actually produce. Skips are retried on
            # later runs so newly-added upstream splits appear automatically.
            optional_arches = set(arches)
            policy = "auto"
        elif arch_cfg == "both":
            arches = ["arm64-v8a", "arm-v7a"]
        else:
            arches = [normalize_arch(arch_cfg)]

    valid_arches = set(AUTO_ARCHES)
    invalid_arches = [arch for arch in arches if arch not in valid_arches]
    if invalid_arches:
        die(f"{target}: unsupported architectures: {', '.join(invalid_arches)}")

    mode_cfg = str(target_cfg.get("build-mode", "apk"))
    modes = ["apk", "module"] if mode_cfg == "both" else [mode_cfg]
    return arches, modes, optional_arches, policy


def download_release_asset(asset: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    endpoint = f"repos/{asset['repository']}/releases/assets/{asset['assetId']}"
    with path.open("wb") as out:
        proc = subprocess.run(["gh", "api", "-H", "Accept: application/octet-stream", endpoint], stdout=out, stderr=subprocess.PIPE)
    if proc.returncode:
        die(f"could not download {asset['assetName']}: {proc.stderr.decode(errors='replace').strip()}")


def highest_version(values: list[str]) -> str:
    return max(values, key=version_sort_key)


def version_sort_key(value: str) -> tuple:
    raw = value.lstrip("v")
    parts = re.split(r"[.-]", raw)
    cooked = []
    for part in parts:
        cooked.append((0, int(part)) if part.isdigit() else (1, part))
    return tuple(cooked)


def sort_versions(values: list[str]) -> list[str]:
    return sorted(dict.fromkeys(v.lstrip("v") for v in values if v), key=version_sort_key, reverse=True)


def resolve_patch_versions(cli: Path, patches: Path, package_name: str, version_mode: str) -> tuple[list[str] | None, dict[str, dict[str, int]]]:
    """Return patch-compatible concrete versions, newest first.

    ``None`` means the patch bundle accepts any stock version and source inventory
    must provide the concrete candidates.  For version-pinned patch sets we keep
    every version that exposes the maximum compatible patch count instead of
    collapsing immediately to one version; the source stage can then fall back to
    an older compatible stock release without changing the patch/builder inputs.
    """
    if version_mode not in {"auto", "latest", "beta"}:
        return [version_mode.lstrip("v")], {}
    if version_mode in {"latest", "beta"}:
        return None, {}
    proc = subprocess.run([
        "java", "-jar", str(cli), "list-versions", "--patches", str(patches),
        "--filter-package-names", package_name,
    ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        die(f"could not list patch versions for {package_name}: {proc.stderr.strip() or proc.stdout.strip()}")
    tail = proc.stdout.split("Most common compatible versions:", 1)
    if len(tail) != 2:
        die(f"could not parse patch versions for {package_name}")
    body = tail[1].strip()
    if body == "Any":
        return None, {}
    rows: list[tuple[str, int, dict[str, int]]] = []
    for line in body.splitlines():
        # Recent Morphe Desktop releases include version-code metadata between
        # the version and patch count, for example:
        #
        #   439.0.0.37.89 [versionCodes: ARM64_V8A=384510827] (58 patches)
        #
        # Keep the parser tolerant of that metadata while retaining support for
        # the older ``VERSION (N patches)`` output.
        m = re.match(r"\s*(\S+)(?:\s+\[versionCodes:\s*([^]]+)\])?\s+\((\d+)\s+patch(?:es)?\)\s*$", line)
        if m:
            arches = {"ARM64_V8A": "arm64-v8a", "ARMEABI_V7A": "arm-v7a", "X86_64": "x86_64", "X86": "x86"}
            codes: dict[str, int] = {}
            for abi, raw in re.findall(r"([A-Z0-9_]+)=(\d+)", m.group(2) or ""):
                if abi in arches:
                    code = int(raw)
                    if not code or (arches[abi] in codes and codes[arches[abi]] != code):
                        die(f"ambiguous declared version code for {package_name} {m.group(1)} {abi}")
                    codes[arches[abi]] = code
            rows.append((m.group(1).lstrip("v"), int(m.group(3)), codes))
    if not rows:
        die(f"no compatible patch version found for {package_name}")
    maximum = max(count for _, count, _ in rows)
    selected = [(version, codes) for version, count, codes in rows if count == maximum]
    declared: dict[str, dict[str, int]] = {}
    for version, codes in selected:
        for arch, code in codes.items():
            target = declared.setdefault(version, {})
            if arch in target and target[arch] != code:
                die(f"ambiguous declared version code for {package_name} {version} {arch}")
            target[arch] = code
    return sort_versions([version for version, _ in selected]), declared


def archive_inventory(url: str, package_name: str) -> dict[str, set[str]]:
    """Return stock artifact capabilities advertised by the archive index.

    Archive filenames are only discovery hints. Actual derivability is verified
    after download: standalone APKs cannot be repartitioned, while split
    containers advertise only branches their contained ABI splits can produce.
    """
    proc = subprocess.run(["curl", "-fsSL", url], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        detail = proc.stderr.strip() or f"curl exited with status {proc.returncode}"
        print(
            f"warning: could not read optional stock artifact inventory from {url}: {detail}; "
            "continuing without archive hints",
            file=sys.stderr,
        )
        return {}
    pattern = re.compile(
        re.escape(package_name)
        + r"-(.+?)-(all|universal|arm64-v8a|arm-v7a|x86_64|x86)\.(?:apk|apkm|apks|xapk)"
    )
    result: dict[str, set[str]] = {}
    for version, arch in pattern.findall(proc.stdout):
        result.setdefault(version, set()).add(normalize_arch(arch))
    return result




def aptoide_version(package_name: str) -> str | None:
    """Return Aptoide's currently advertised version for a package.

    This is a best-effort discovery hint. Download jobs still verify the Android
    package signer and may fall through to another source.
    """
    endpoint = f"https://ws2.aptoide.com/api/7/app/getMeta/package_name={package_name}"
    proc = subprocess.run(["curl", "-fsSL", endpoint], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or data.get("package") != package_name:
        return None
    file_meta = data.get("file")
    if not isinstance(file_meta, dict):
        return None
    version = str(file_meta.get("vername") or "").strip()
    return version or None


def googleplay_version(package_name: str) -> str | None:
    try:
        from scripts.googleplay import GooglePlayClient
        client = GooglePlayClient()
        details = client.details(package_name)
        return str(details.get("versionString") or "").strip() or None
    except Exception:
        try:
            from googleplay import GooglePlayClient
            client = GooglePlayClient()
            details = client.details(package_name)
            return str(details.get("versionString") or "").strip() or None
        except Exception:
            return None


def apkmirror_versions(url: str, *, include_prereleases: bool = False) -> list[str]:
    """Return concrete versions advertised by APKMirror's app upload index.

    APKMirror's per-release pages are ideal for variant inventory, while the
    upload index is a much cheaper way to discover which releases exist.  This
    keeps version discovery independent from Archive.org mirror freshness.
    """
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        return []
    endpoint = f"https://www.apkmirror.com/uploads/?appcategory={slug}"
    proc = subprocess.run(["curl", "-fsSL", endpoint], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        return []
    versions = []
    for match in re.findall(r"Version:</span><span[^>]*class=[\"']infoSlide-value[\"'][^>]*>(.*?)</span>", proc.stdout, flags=re.I | re.S):
        value = re.sub(r"<[^>]+>", "", match).strip()
        if not value:
            continue
        if not include_prereleases and re.search(r"\b(?:alpha|beta|rc)\b", value, flags=re.I):
            continue
        versions.append(value)
    return sort_versions(versions)

def resolve_target_versions(
    target: str,
    target_cfg: dict[str, Any],
    configured_arches: list[str],
    cli_asset: dict[str, Any],
    patches_asset: dict[str, Any],
    temp_dir: Path,
) -> tuple[list[str], list[str], dict[str, dict[str, int]]]:
    """Resolve the version boundary and configured architectures.

    Patch-pinned/auto builds stop at patch compatibility and leave every stock
    provider query to Source. ``latest``/``beta`` retain lightweight legacy
    discovery only because the current state schema requires a concrete version
    before matrix input IDs can be constructed.
    """
    package_name = str(target_cfg.get("pkg-name", ""))
    if not package_name:
        die(f"{target}: pkg-name is required for variant discovery")
    cli_path = temp_dir / cli_asset["assetName"]
    patches_path = temp_dir / patches_asset["assetName"]
    if not cli_path.exists():
        download_release_asset(cli_asset, cli_path)
    if not patches_path.exists():
        download_release_asset(patches_asset, patches_path)

    version_mode = str(target_cfg.get("version", "auto"))
    compatible, declared_codes = resolve_patch_versions(cli_path, patches_path, package_name, version_mode)
    # Patch-pinned/auto builds deliberately perform no stock-provider discovery
    # here. Source owns all provider metadata and payload network access, so the
    # planner only establishes the patch-compatible version boundary. The legacy
    # latest/beta policy still needs a concrete version before matrix/state IDs
    # can be constructed; those modes use lightweight discovery until their state
    # model is made source-selected as well.
    inventory: dict[str, set[str]] = {}
    mirror_versions: list[str] = []
    aptoide_versions: list[str] = []
    googleplay_versions: list[str] = []
    if compatible is None:
        archive_url = str(target_cfg.get("archive-dlurl", ""))
        if archive_url:
            inventory = archive_inventory(archive_url, package_name)
        apkmirror_url = str(target_cfg.get("apkmirror-dlurl", ""))
        if apkmirror_url:
            mirror_versions = apkmirror_versions(apkmirror_url, include_prereleases=(version_mode == "beta"))
        if target_cfg.get("enable-googleplay", True) is not False:
            gplay_current = googleplay_version(package_name)
            if gplay_current:
                googleplay_versions.append(gplay_current)
        if target_cfg.get("enable-aptoide", True) is not False:
            aptoide_current = aptoide_version(package_name)
            if aptoide_current:
                aptoide_versions.append(aptoide_current)
        discovered = sort_versions([*googleplay_versions, *aptoide_versions, *mirror_versions, *inventory.keys()])
        if not discovered:
            die(
                f"{target}: version {version_mode!r} needs a discoverable stock version; "
                "enable Google Play/Aptoide discovery, configure apkmirror-dlurl/archive-dlurl, or set an explicit version"
            )
        candidates = discovered
    else:
        candidates = list(compatible)
        # Keep every maximally compatible patch version. Source will compare
        # provider evidence for this complete boundary before payload transfer.
        candidates = sort_versions(candidates)
    if not candidates:
        die(f"{target}: no concrete version candidates could be resolved")
    candidates = candidates[:8]
    return candidates, list(configured_arches), {v: declared_codes[v] for v in candidates if v in declared_codes}


def release_checkpoint(repository: str, tag: str, generation: str) -> dict[str, Any] | None:
    release = gh_json_optional(f"repos/{repository}/releases/tags/{tag}")
    if not isinstance(release, dict):
        return None
    state_asset = next(
        (a for a in release.get("assets", []) if isinstance(a, dict) and a.get("name") == "patched-kushion-build-state.json" and isinstance(a.get("id"), int)),
        None,
    )
    if state_asset is None:
        return None
    proc = subprocess.run(
        ["gh", "api", "-H", "Accept: application/octet-stream", f"repos/{repository}/releases/assets/{state_asset['id']}"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode:
        return None
    try:
        recovered = json.loads(proc.stdout.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (
        isinstance(recovered, dict)
        and recovered.get("schemaVersion") == SCHEMA_VERSION
        and recovered.get("generation") == generation
        and str(recovered.get("releaseTag", "")) == tag
        and isinstance(recovered.get("variants"), dict)
    ):
        return migrate_release_state(recovered)
    return None



def source_policy_hash(
    target_cfg: dict[str, Any],
    config: dict[str, Any],
    package_name: str,
) -> str:
    """Fingerprint stock acquisition/security policy without patch inputs."""
    source_cfg = {
        key: value
        for key, value in target_cfg.items()
        if key in {"pkg-name", "dpi", "enable-aptoide", "enable-apkpure", "enable-googleplay"}
        or key.endswith("-dlurl")
    }
    # Source ranking uses the same split-selection proof as Stock.
    source_cfg["stock-split-policy"] = str(target_cfg.get("stock-split-policy", "preserve"))
    signatures = config.get("upstream-signatures", {})
    package_signatures = signatures.get(package_name, []) if isinstance(signatures, dict) else []
    stock_security = config.get("stock-security", {})
    return sha_json({
        "schemaVersion": 1,
        "packageName": package_name,
        "sourceConfig": source_cfg,
        "upstreamSignatures": package_signatures,
        "stockSecurity": stock_security if isinstance(stock_security, dict) else {},
    })


def patch_profile_hash(
    target_cfg: dict[str, Any],
    patches: dict[str, Any],
    identity_patches: dict[str, Any] | None,
    kushion_patches: dict[str, Any] | None,
    cli: dict[str, Any],
    mode: str,
    package_name: str,
    implementation_hash: str,
) -> str:
    """Fingerprint the inputs that can change the patcher's output.

    APK and module builds intentionally have different rebuild ABI policies and
    patch identity/GmsCore policies today, so they do not alias unless those
    semantics genuinely converge in the future.
    """
    patch_keys = {
        key: value for key, value in target_cfg.items()
        if "patch" in key.lower() or "gms" in key.lower() or "microg" in key.lower()
    }
    profile = {
        "mode": mode,
        "implementationHash": implementation_hash,
        "upstreamPackage": target_cfg.get("pkg-name", ""),
        "appName": target_cfg.get("app-name", ""),
        "primaryInput": "preserve-original-signing-metadata",
        "primaryRebuildAbiPolicy": "strip-native-libraries" if mode == "module" else "select-target-native-libraries",
        "packageIdentityPolicy": "stable-patched-package" if mode == "apk" else "upstream-package",
        "gmsCorePolicy": "enable-if-supported" if mode == "apk" else "disable-if-supported",
        "packageName": package_name if mode == "apk" else "",
        "patchConfig": patch_keys,
        "patches": patches,
        "identityPatches": identity_patches if mode == "apk" else None,
        "kushionPatches": kushion_patches,
        "cli": cli,
    }
    return sha_json(profile)

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--kushion-patches", type=Path, help="Built same-source kushion-patches.json handoff")
    args = parser.parse_args()
    packaging_profile = os.environ.get("PACKAGING_PROFILE", "dev")
    if packaging_profile not in {"dev", "release"}:
        die("PACKAGING_PROFILE must be dev or release")
    if not args.repository:
        die("--repository or GITHUB_REPOSITORY is required")

    config = tomllib.loads(args.config.read_text())
    if config.get("config-version") != 1:
        die("config.toml must have config-version = 1")
    state = load_state(args.state)

    global_cfg = config.get("build", {})
    if not isinstance(global_cfg, dict):
        die("config.toml must contain a [build] table")
    apps_cfg = config.get("apps", {})
    if not isinstance(apps_cfg, dict):
        die("config.toml must contain an [apps] table")
    default_patches_src = str(global_cfg.get("patches-source", "MorpheApp/morphe-patches"))
    default_patches_ver = str(global_cfg.get("patches-version", "latest"))
    default_cli_src = str(global_cfg.get("cli-source", "MorpheApp/morphe-desktop"))
    default_cli_ver = str(global_cfg.get("cli-version", "latest"))
    # Hash the working-tree bytes of tracked builder inputs, not generated
    # bytecode, downloaded tools or unrelated app/F-Droid configuration.
    tracked = subprocess.check_output([
        "git", "ls-files", "-z", "--", "build.sh", "utils.sh", "NOTICE",
        "pixi.lock", "pixi.toml", ".github/actions/setup-toolchain/action.yml",
        "module", "bin", "scripts",
    ]).decode("utf-8")
    # Reports and measurements do not define the produced APK/module bytes.
    reporting_only = {
        "scripts/ci_summary.py", "scripts/cache_metrics.py",
        "scripts/build_diagnostics.py", "scripts/benchmark_stock_cache.py",
        "scripts/benchmark-stock-cache.sh",
    }
    builder_paths = [Path(p) for p in tracked.split("\0") if p and p not in reporting_only]
    builder_digest = file_digest(builder_paths)
    # Patch-only execution includes deferred stock materialization, identity
    # checks and the locked toolchain, but not final packaging or publication.
    patch_inputs = {
        "build.sh", "utils.sh", "pixi.lock", "pixi.toml",
        ".github/actions/setup-toolchain/action.yml",
        "scripts/stock_bundle.py", "scripts/stock_fingerprint.py",
        "scripts/stock_cache.py", "scripts/cache_handoff.py", "scripts/patch_abi.py",
        "scripts/kushion_patches.py", "scripts/prepare_knit_artwork.py",
        "scripts/knit_artwork.py", "scripts/validate_knit_branding.py", "scripts/app_catalog.py",
        "scripts/validate_photos_identity.py", "scripts/ensure-android-build-tools.sh",
        "scripts/ensure-bcprov.sh",
    }
    patch_builder_digest = file_digest([
        p for p in builder_paths if p.as_posix() in patch_inputs or p.parts[0] == "bin"
    ])

    release_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
    desired: list[dict[str, Any]] = []
    availability: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []

    def block_target(target: str, reason: str, **details: Any) -> None:
        row = {
            "target": target,
            "status": "blocked",
            "category": "planning-error",
            "reason": reason,
            **details,
        }
        blocked.append(row)
        availability.append(row)
        print(f"warning: skipping {target}: {reason}", file=sys.stderr)

    plan_temp = tempfile.TemporaryDirectory(prefix="patched-kushion-plan-")
    plan_temp_root = Path(plan_temp.name)
    for target, app_cfg in apps_cfg.items():
        if not isinstance(app_cfg, dict):
            block_target(target, "app configuration must be a table")
            continue
        raw_build_cfg = app_cfg.get("build")
        if not isinstance(raw_build_cfg, dict):
            continue
        if raw_build_cfg.get("enabled", True) is False:
            continue
        target_cfg = dict(raw_build_cfg)
        target_cfg.setdefault("app-name", str(app_cfg.get("display-name") or target))
        target_cfg.setdefault("pkg-name", str(app_cfg.get("upstream-package") or ""))
        target_cfg.setdefault("enable-aptoide", global_cfg.get("enable-aptoide", True))
        target_cfg.setdefault("enable-apkpure", global_cfg.get("enable-apkpure", True))
        target_cfg.setdefault("enable-googleplay", global_cfg.get("enable-googleplay", True))
        target_cfg.setdefault("patch-brand", global_cfg.get("patch-brand", "Morphe"))
        publish_consistency = str(target_cfg.get("publish-consistency", global_cfg.get("publish-consistency", "variant")))
        if publish_consistency not in {"variant", "target", "global"}:
            block_target(target, f"publish-consistency must be variant, target, or global (got {publish_consistency!r})")
            continue
        version_mode = str(target_cfg.get("version", "auto"))
        forward_compatibility = version_mode == "auto"
        patches_src = str(target_cfg.get("patches-source", default_patches_src))
        patches_ver = str(target_cfg.get("patches-version", default_patches_ver))
        cli_src = str(target_cfg.get("cli-source", default_cli_src))
        cli_ver = str(target_cfg.get("cli-version", default_cli_ver))
        try:
            pkey = ("patches", patches_src, patches_ver)
            ckey = ("cli", cli_src, cli_ver)
            if pkey not in release_cache:
                release_cache[pkey] = pick_asset(release_for(patches_src, patches_ver), "patches", patches_src)
            if ckey not in release_cache:
                release_cache[ckey] = pick_asset(release_for(cli_src, cli_ver), "cli", cli_src)
            patches = release_cache[pkey]
            cli = release_cache[ckey]
            identity_patches = None
            identity_patches_src = str(target_cfg.get("identity-patches-source", "")).strip()
            if identity_patches_src == "in-repo":
                raise SystemExit("identity-patches-source is for external fallback bundles; Kushion Patches uses its own pass")
            if identity_patches_src and identity_patches_src != "in-repo":
                identity_patches_ver = str(target_cfg.get("identity-patches-version", "latest"))
                ikey = ("patches", identity_patches_src, identity_patches_ver)
                if ikey not in release_cache:
                    release_cache[ikey] = pick_asset(
                        release_for(identity_patches_src, identity_patches_ver),
                        "patches",
                        identity_patches_src,
                    )
                identity_patches = release_cache[ikey]

            configured_arches, modes, optional_arches, arch_policy = variant_axes(target, target_cfg)
            identity = app_cfg
            version_candidates, arches, declared_codes = resolve_target_versions(
                target, target_cfg, configured_arches, cli, patches, plan_temp_root
            )
        except SystemExit as exc:
            reason = str(exc) or "target planning failed"
            block_target(
                target,
                reason,
                versionMode=version_mode,
                patchesSource=patches_src,
                cliSource=cli_src,
            )
            continue
        selected_version = version_candidates[0]
        availability.append({
            "target": target,
            "version": selected_version,
            "versionCandidates": version_candidates,
            "forwardCompatibility": forward_compatibility,
            "configuredArches": configured_arches,
            "availableArches": arches,
            "optionalArches": [arch for arch in arches if arch in optional_arches],
            "archPolicy": arch_policy,
            "missingArches": [],
        })

        source_policy = source_policy_hash(target_cfg, config, str(target_cfg.get("pkg-name", "")))
        if declared_codes:
            source_policy = sha_json({"sourcePolicyHash": source_policy, "declaredVersionCodes": declared_codes})
        relevant = {
            "target": target,
            "config": target_cfg,
            "global": global_cfg,
            "sourcePolicyHash": source_policy,
            "identity": identity,
            "patches": patches,
            "cli": cli,
            "builderDigest": builder_digest,
            "packagingProfile": packaging_profile,
            "availableArches": arches,
        }
        base_input = sha_json(relevant)
        patch_asset_inputs = {"patches": patches, "identityPatches": identity_patches, "cli": cli}
        stock_policy = sha_json({
            "schemaVersion": 1,
            "sourcePolicyHash": source_policy,
            "includeStock": str(target_cfg.get("include-stock", "merged")),
            "stockSplitPolicy": str(target_cfg.get("stock-split-policy", "preserve")),
            "cachePolicy": STOCK_CACHE_POLICY,
        })
        for arch in arches:
            for mode in modes:
                package_name = str(identity.get("package-name", ""))
                kushion_patches = planned_bundle(
                    target, mode, package_name, args.kushion_patches
                )
                mode_input_base = sha_json({
                    **relevant,
                    "identityPatches": identity_patches if mode == "apk" else None,
                    "kushionPatches": kushion_patches,
                })
                patch_asset_hash = sha_json({**patch_asset_inputs, "kushionPatches": kushion_patches})
                key = safe_key(target, arch, mode)
                candidate_input_ids = {
                    version: sha_json({"base": mode_input_base, "version": version, "arch": arch, "mode": mode})
                    for version in version_candidates
                }
                input_id = candidate_input_ids[selected_version]
                profile_hash = patch_profile_hash(
                    target_cfg, patches, identity_patches, kushion_patches, cli, mode,
                    package_name, patch_builder_digest,
                )
                desired.append({
                    "key": key,
                    "target": target,
                    "arch": arch,
                    "mode": mode,
                    "version": selected_version,
                    "versionCandidates": version_candidates,
                    "declaredVersionCodes": {v: codes[arch] for v, codes in declared_codes.items() if arch in codes},
                    "candidateInputIds": candidate_input_ids,
                    "inputBase": mode_input_base,
                    "inputId": input_id,
                    "packagingProfile": packaging_profile,
                    "forwardCompatibility": forward_compatibility,
                    "optional": arch in optional_arches,
                    "sourcePriority": "desired" if arch in optional_arches else "required",
                    "sourcePolicyHash": source_policy,
                    "stockPolicyHash": stock_policy,
                    "patchProfileHash": profile_hash,
                    "patchAssetHash": patch_asset_hash,
                    "publishConsistency": publish_consistency,
                    "patches": patches,
                    "identityPatches": identity_patches,
                    "kushionPatches": kushion_patches,
                    "cli": cli,
                    "packageName": package_name if mode == "apk" else "",
                })

    desired.sort(key=lambda x: x["key"])
    generation = sha_json([{"key": x["key"], "inputId": x["inputId"]} for x in desired])
    prior_generation = str(state.get("generation", ""))
    prior_tag = str(state.get("releaseTag", ""))
    release_tag = release_tag_for_generation(args.repository, generation)
    if prior_generation != generation or prior_tag != release_tag:
        recovered = release_checkpoint(args.repository, release_tag, generation)
        if recovered is not None:
            state = recovered
            prior_generation = generation
            prior_tag = release_tag

    confirmed_assets: dict[int, str] = {}
    checkpoint_tag = prior_tag if prior_generation == generation and prior_tag else release_tag
    if checkpoint_tag:
        release = gh_json_optional(f"repos/{args.repository}/releases/tags/{checkpoint_tag}")
        if isinstance(release, dict):
            for asset in release.get("assets", []):
                if isinstance(asset, dict) and isinstance(asset.get("id"), int):
                    confirmed_assets[int(asset["id"])] = str(asset.get("name", ""))

    matrix: list[dict[str, Any]] = []
    variants = state.get("variants", {})
    for item in desired:
        previous = variants.get(item["key"], {}) if isinstance(variants, dict) else {}
        asset_id = previous.get("assetId") if isinstance(previous, dict) else None
        previous_version = str(previous.get("version", "")) if isinstance(previous, dict) else ""
        previous_input = str(previous.get("inputId", "")) if isinstance(previous, dict) else ""
        previous_policy = normalized_code_policy(previous.get("sourceCodePolicy")) if isinstance(previous, dict) else DECLARED_CODE_POLICY
        expected_previous_input = variant_input_id(
            item, previous_version, previous_policy,
            previous.get("stockVersionCode") if isinstance(previous, dict) else None,
        ) if previous_version else None
        previous_valid = (
            isinstance(previous, dict)
            and expected_previous_input
            and previous_input == expected_previous_input
            and isinstance(asset_id, int)
            and confirmed_assets.get(asset_id) == previous.get("assetName")
        )
        satisfied = bool(previous_valid and previous_input == item["inputId"])
        item["satisfied"] = satisfied

        # Forward-compatible discovery intentionally still runs for a satisfied
        # target: provider metadata may expose a newer stock version that the
        # current patch set can handle. Exact previously published inputs are
        # carried into the fan-out as reuse entries, so discovery does not imply
        # rebuilding them.
        if args.force or not satisfied or item.get("forwardCompatibility", False):
            row = {k: item[k] for k in (
                "key", "target", "arch", "mode", "version", "versionCandidates", "declaredVersionCodes",
                "candidateInputIds", "inputBase", "inputId", "packagingProfile", "forwardCompatibility",
                "optional", "sourcePriority", "sourcePolicyHash", "stockPolicyHash", "patchProfileHash", "patchAssetHash", "kushionPatches"
            )}
            row["reuseByInputId"] = {}
            if not args.force:
                ledger = state.get("artifactsByInputId", {})
                if isinstance(ledger, dict):
                    for ledger_input, entry in ledger.items():
                        if not isinstance(entry, dict) or str(ledger_input) != str(entry.get("inputId", "")):
                            continue
                        if entry.get("target") != item["target"] or entry.get("arch") != item["arch"] or entry.get("mode") != item["mode"]:
                            continue
                        if normalized_code_policy(entry.get("sourceCodePolicy")) != DECLARED_CODE_POLICY:
                            continue
                        ledger_asset_id = entry.get("assetId")
                        if not isinstance(ledger_asset_id, int) or confirmed_assets.get(ledger_asset_id) != entry.get("assetName"):
                            continue
                        version = str(entry.get("version", ""))
                        if not version or variant_input_id(item, version) != str(ledger_input):
                            continue
                        row["reuseByInputId"][str(ledger_input)] = {
                            "version": version,
                            "inputId": str(ledger_input),
                            "assetId": ledger_asset_id,
                            "assetName": entry.get("assetName"),
                            "sha256": entry.get("sha256", ""),
                            "releaseTag": entry.get("releaseTag", ""),
                        }
                if previous_valid and previous_input not in row["reuseByInputId"]:
                    row["reuseByInputId"][previous_input] = {
                        "version": previous_version,
                        "inputId": previous_input,
                        "assetId": asset_id,
                        "assetName": previous.get("assetName"),
                        "sha256": previous.get("sha256", ""),
                        "releaseTag": previous.get("releaseTag", ""),
                    }
            matrix.append(row)

    # Source discovery/download/partition is shared by the whole app/version.
    # Each target branch downloads the broadest split container once, partitions
    # it once, then fans out architecture merge workflows. APK/module patch jobs
    # fan out again from each prepared architecture stock artifact.
    targets_by_key: dict[str, dict[str, Any]] = {}
    for item in matrix:
        target_key = re.sub(r"[^a-z0-9]+", "-", str(item["target"]).lower()).strip("-")
        target_branch = targets_by_key.setdefault(target_key, {
            "key": target_key,
            "target": item["target"],
            "version": item["version"],
            "versions": item["versionCandidates"],
            "forwardCompatibility": item["forwardCompatibility"],
            "arches": {},
        })
        arch_key = f"{target_key}--{item['arch']}"
        arch_branch = target_branch["arches"].setdefault(arch_key, {
            "key": arch_key,
            "arch": item["arch"],
            "optional": item["optional"],
            "sourcePriority": item["sourcePriority"],
            "stockPolicyHash": item["stockPolicyHash"],
            "variants": [],
        })
        arch_branch["variants"].append({
            "key": item["key"],
            "mode": item["mode"],
            "inputId": item["inputId"],
            "candidateInputIds": item["candidateInputIds"],
            "declaredVersionCodes": item["declaredVersionCodes"],
            "inputBase": item["inputBase"],
            "packagingProfile": item["packagingProfile"],
            "reuseByInputId": item.get("reuseByInputId", {}),
            "forwardCompatibility": item["forwardCompatibility"],
            "optional": item["optional"],
            "sourcePriority": item["sourcePriority"],
            "sourcePolicyHash": item["sourcePolicyHash"],
            "stockPolicyHash": item["stockPolicyHash"],
            "patchProfileHash": item["patchProfileHash"],
            "patchAssetHash": item["patchAssetHash"],
            "kushionPatches": item["kushionPatches"],
        })

    targets: list[dict[str, Any]] = []
    arch_branches: list[dict[str, Any]] = []
    for key in sorted(targets_by_key):
        branch = targets_by_key[key]
        arches = [branch["arches"][arch_key] for arch_key in sorted(branch["arches"])]
        arch_branches.extend(arches)
        targets.append({
            "key": branch["key"],
            "target": branch["target"],
            "version": branch["version"],
            "versions": branch["versions"],
            "forwardCompatibility": branch["forwardCompatibility"],
            "arches": arches,
        })

    plan = {
        "schemaVersion": SCHEMA_VERSION,
        "repository": args.repository,
        "generation": generation,
        "releaseTag": release_tag,
        "previousGeneration": prior_generation,
        "previousReleaseTag": prior_tag,
        "builderDigest": builder_digest,
        "packagingProfile": packaging_profile,
        "availability": availability,
        "blocked": blocked,
        "desired": desired,
        "matrix": matrix,
        "branches": arch_branches,
        "targets": targets,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"include": targets}, separators=(",", ":")))


if __name__ == "__main__":
    main()
