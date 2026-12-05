#!/usr/bin/env python3
"""Manage APK sources for the generated F-Droid repository."""

from __future__ import annotations

import argparse
import base64
import fnmatch
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar
from urllib.parse import quote

from fdroid_store import copy_fields

PACKAGE_RE = re.compile(
    r"package:\s+name='(?P<name>[^']+)'\s+versionCode='(?P<code>[^']+)'"
    r"(?:\s+versionName='(?P<version>[^']*)')?"
)
CERT_RE = re.compile(r"certificate SHA-256 digest:\s*([0-9A-Fa-f:]+)")
NATIVE_CODE_RE = re.compile(r"native-code:\s*(.*)")
QUOTED_VALUE_RE = re.compile(r"'([^']+)'")
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SOURCE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
GITHUB_ATTEMPTS = 3
GITHUB_JSON_TIMEOUT = 60
GITHUB_DOWNLOAD_TIMEOUT = 180
HTTP_ERROR_RE = re.compile(r"\bHTTP(?:/\d(?:\.\d)?)?\s+([45]\d\d)\b", re.IGNORECASE)
TRANSIENT_ERROR_RE = re.compile(
    r"connection reset by peer|broken pipe|TLS handshake timeout|i/o timeout|"
    r"connection timed out|unexpected EOF|unexpected end of JSON input|"
    r"stream error:.*\bCANCEL\b.*received from peer|(?:^|:\s*)EOF\s*$",
    re.IGNORECASE,
)
T = TypeVar("T")


class SourceError(RuntimeError):
    pass


class TransientGitHubError(SourceError):
    def __init__(self, detail: str, *, rate_limited: bool = False):
        super().__init__(detail)
        self.rate_limited = rate_limited


@dataclass(frozen=True)
class ApkIdentity:
    package_name: str
    version_code: str
    version_name: str
    certificate_sha256: str
    sha256: str
    native_codes: tuple[str, ...]


@dataclass(frozen=True)
class Asset:
    source_name: str
    repository: str
    release_tag: str
    release_name: str
    published_at: str
    prerelease: bool
    asset_id: int
    asset_name: str
    asset_url: str
    browser_download_url: str
    github_digest: str | None
    size: int | None
    token_env: str | None
    state_id: int | None = None
    state_size: int | None = None
    state_digest: str | None = None
    package_hint: str = ""
    version_hint: str = ""


@dataclass(frozen=True)
class CachedAsset:
    path: Path
    record: dict[str, Any]


def eprint(*args: object) -> None:
    print(*args, file=sys.stderr)


def require_command(command: str) -> None:
    if shutil.which(command) is None:
        raise SourceError(f"Required command not found: {command}")


def normalize_sha256(value: str, *, label: str) -> str:
    result = re.sub(r"[^0-9A-Fa-f]", "", value).upper()
    if len(result) != 64:
        raise SourceError(f"Invalid SHA-256 {label}: {value!r}")
    return result


def normalize_fingerprint(value: str) -> str:
    return normalize_sha256(value, label="certificate fingerprint")


def expand_repository(value: str) -> str:
    if value != "@self":
        return value
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not repository:
        raise SourceError("GITHUB_REPOSITORY is required for repository = '@self'")
    return repository


def source_environment(token_env: str | None) -> dict[str, str]:
    env = os.environ.copy()
    if token_env:
        token = env.get(token_env, "")
        if not token:
            raise SourceError(f"Source requires unset token environment variable: {token_env}")
        env["GH_TOKEN"] = token
    return env


def github_retry(operation: Callable[[], T], *, label: str) -> T:
    """Retry only explicitly classified transport failures, never validation errors."""
    for attempt in range(1, GITHUB_ATTEMPTS + 1):
        try:
            return operation()
        except TransientGitHubError as exc:
            if attempt == GITHUB_ATTEMPTS:
                raise SourceError(
                    f"{label}: {exc} (failed after {attempt} attempts)"
                ) from exc
            # gh does not expose response headers here. For 429, use GitHub's
            # one-minute fallback and exponential backoff rather than a fast retry.
            base = 60 if exc.rate_limited else 2
            delay = base * 2 ** (attempt - 1) + random.uniform(0, 1)
            eprint(
                f"{label}: {exc}; retrying in {delay:.1f}s "
                f"(attempt {attempt + 1}/{GITHUB_ATTEMPTS})"
            )
            time.sleep(delay)
    raise AssertionError("unreachable")


def check_github_result(completed: subprocess.CompletedProcess, *, label: str) -> None:
    if completed.returncode != 0:
        detail = completed.stderr or completed.stdout or "GitHub CLI request failed"
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        detail = detail.strip()
        statuses = [int(value) for value in HTTP_ERROR_RE.findall(detail)]
        if statuses:
            # An explicit permanent HTTP error wins over incidental transport text.
            if all(status == 429 or 500 <= status <= 599 for status in statuses):
                raise TransientGitHubError(detail, rate_limited=429 in statuses)
        elif TRANSIENT_ERROR_RE.search(detail):
            raise TransientGitHubError(detail)
        raise SourceError(f"{label}: {detail}")


def gh_json(endpoint: str, *, token_env: str | None) -> Any:
    env = source_environment(token_env)
    label = f"GitHub API request failed for {endpoint}"

    def request() -> Any:
        try:
            completed = subprocess.run(
                ["gh", "api", endpoint],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                timeout=GITHUB_JSON_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise TransientGitHubError("GitHub API request timed out") from exc
        check_github_result(completed, label=label)
        try:
            return json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            body = completed.stdout.strip()
            # Empty bodies and containers cut off at EOF can be incomplete reads.
            # Other JSON syntax errors and all decoded schema errors fail at once.
            if not body or (
                body.startswith(("[", "{"))
                and (exc.pos >= len(completed.stdout.rstrip())
                     or exc.msg.startswith("Unterminated string"))
            ):
                raise TransientGitHubError("GitHub API returned truncated JSON") from exc
            raise SourceError(f"GitHub API returned invalid JSON for {endpoint}") from exc

    return github_retry(request, label=label)


def list_releases(repository: str, *, token_env: str | None, release_limit: int | None,
                  include_prereleases: bool) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    stable_anchor: dict[str, Any] | None = None
    page = 1
    while release_limit is None or len(selected) < release_limit or (include_prereleases and stable_anchor is None):
        endpoint = f"repos/{repository}/releases?per_page=100&page={page}"
        response = gh_json(endpoint, token_env=token_env)
        if not isinstance(response, list):
            raise SourceError(f"Unexpected releases response for {repository}")
        for release in response:
            if release.get("draft"):
                continue
            prerelease = bool(release.get("prerelease"))
            if not prerelease and stable_anchor is None:
                stable_anchor = release
            if prerelease and not include_prereleases:
                continue
            if release_limit is None or len(selected) < release_limit:
                selected.append(release)
        if len(response) < 100:
            break
        page += 1

    # A prerelease-only window would leave F-Droid without a stable
    # CurrentVersionCode baseline. Keep the newest stable release as an anchor
    # even when it sits just outside the configured history window.
    if include_prereleases and stable_anchor is not None and stable_anchor not in selected:
        selected.append(stable_anchor)
    return selected


def matching_assets(
    source: dict[str, Any],
    *,
    max_repo_asset_size: int | None = None,
    newest_release_only: bool = False,
) -> list[Asset]:
    repository = expand_repository(str(source["repository"]))
    source_name = str(source.get("name") or repository)
    patterns = source.get("asset-patterns", ["*.apk"])
    if (
        not isinstance(patterns, list)
        or not patterns
        or not all(isinstance(value, str) for value in patterns)
    ):
        raise SourceError(f"{source_name}: asset-patterns must be a non-empty string array")
    exclude_patterns = source.get("asset-exclude-patterns", [])
    if (
        not isinstance(exclude_patterns, list)
        or not all(isinstance(value, str) for value in exclude_patterns)
    ):
        raise SourceError(f"{source_name}: asset-exclude-patterns must be a string array")
    include_prereleases = bool(source.get("include-prereleases", False))
    token_env_value = source.get("token-env")
    token_env = str(token_env_value) if token_env_value else None
    max_asset_size_value = source.get("max-asset-size")
    max_asset_size: int | None = max_repo_asset_size
    max_asset_size_label = "max-repo-asset-size"
    if max_asset_size_value is not None:
        if (
            not isinstance(max_asset_size_value, int)
            or isinstance(max_asset_size_value, bool)
            or max_asset_size_value < 1
        ):
            raise SourceError(f"{source_name}: max-asset-size must be a positive byte count")
        if max_asset_size is None or max_asset_size_value < max_asset_size:
            max_asset_size = max_asset_size_value
            max_asset_size_label = "max-asset-size"
    releases = list_releases(
        repository,
        token_env=token_env,
        release_limit=None,
        include_prereleases=include_prereleases,
    )

    def assets_for_release(release: dict[str, Any]) -> list[Asset]:
        matched: list[Asset] = []
        state = next((a for a in release.get("assets", [])
                      if a.get("name") == "patched-kushion-build-state.json"), {}) if source["repository"] == "@self" else {}
        for raw_asset in release.get("assets", []):
            name = str(raw_asset.get("name", ""))
            if not name.lower().endswith(".apk"):
                continue
            if not any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns):
                continue
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in exclude_patterns):
                continue
            raw_size_value = raw_asset.get("size")
            raw_size = (
                raw_size_value
                if isinstance(raw_size_value, int)
                and not isinstance(raw_size_value, bool)
                and raw_size_value >= 0
                else None
            )
            if max_asset_size is not None and raw_size is None:
                raise SourceError(f"{repository} release asset {name!r} has no valid byte size")
            if max_asset_size is not None and raw_size is not None and raw_size > max_asset_size:
                eprint(
                    f"Skipping {repository} release {release.get('tag_name', '')} asset {name}: "
                    f"{raw_size} bytes exceeds {max_asset_size_label}={max_asset_size}"
                )
                continue
            asset_id = raw_asset.get("id")
            if not isinstance(asset_id, int) or isinstance(asset_id, bool):
                raise SourceError(f"{repository} release asset {name!r} has no numeric ID")
            matched.append(
                Asset(
                    source_name=source_name,
                    repository=repository,
                    release_tag=str(release.get("tag_name", "")),
                    release_name=str(release.get("name") or ""),
                    published_at=str(release.get("published_at") or ""),
                    prerelease=bool(release.get("prerelease")),
                    asset_id=asset_id,
                    asset_name=name,
                    asset_url=f"repos/{repository}/releases/assets/{asset_id}",
                    browser_download_url=str(raw_asset.get("browser_download_url") or ""),
                    github_digest=str(raw_asset["digest"]) if raw_asset.get("digest") else None,
                    size=raw_size,
                    token_env=token_env,
                    state_id=state.get("id"),
                    state_size=state.get("size"),
                    state_digest=state.get("digest"),
                )
            )
        return matched

    if newest_release_only:
        for release in releases:
            matched = assets_for_release(release)
            if matched:
                return matched
        return []

    result: list[Asset] = []
    for release in reversed(releases):
        result.extend(assets_for_release(release))
    return result


def publication_assets(
    source: dict[str, Any],
    publication_path: Path | None,
    *,
    max_repo_asset_size: int | None = None,
) -> list[Asset]:
    """Return just-published @self APKs without waiting for the Releases list API."""
    if publication_path is None or str(source.get("repository", "")) != "@self":
        return []
    try:
        payload = json.loads(publication_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SourceError(f"Publication handoff not found: {publication_path}") from exc
    except json.JSONDecodeError as exc:
        raise SourceError(f"Invalid publication handoff {publication_path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schemaVersion") != 1:
        raise SourceError(f"Unsupported publication handoff: {publication_path}")
    repository = expand_repository("@self")
    manifest_repository = str(payload.get("repository", ""))
    if manifest_repository and manifest_repository != repository:
        raise SourceError(
            f"Publication handoff repository {manifest_repository!r} does not match {repository!r}"
        )
    release_tag = str(payload.get("releaseTag", ""))
    if not release_tag:
        raise SourceError(f"Publication handoff has no releaseTag: {publication_path}")
    raw_assets = payload.get("assets", [])
    if not isinstance(raw_assets, list):
        raise SourceError(f"Publication handoff has no assets array: {publication_path}")

    source_name = str(source.get("name") or repository)
    patterns = source.get("asset-patterns", ["*.apk"])
    excludes = source.get("asset-exclude-patterns", [])
    if not isinstance(patterns, list) or not all(isinstance(x, str) for x in patterns):
        raise SourceError(f"{source_name}: asset-patterns must be a string array")
    if not isinstance(excludes, list) or not all(isinstance(x, str) for x in excludes):
        raise SourceError(f"{source_name}: asset-exclude-patterns must be a string array")

    limit = max_repo_asset_size
    source_limit = source.get("max-asset-size")
    if source_limit is not None:
        if not isinstance(source_limit, int) or isinstance(source_limit, bool) or source_limit < 1:
            raise SourceError(f"{source_name}: max-asset-size must be a positive byte count")
        limit = source_limit if limit is None else min(limit, source_limit)

    result: list[Asset] = []
    for raw in raw_assets:
        if not isinstance(raw, dict) or str(raw.get("mode", "")) != "apk":
            continue
        name = str(raw.get("assetName", ""))
        if not name.lower().endswith(".apk"):
            continue
        if not any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns):
            continue
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in excludes):
            continue
        asset_id = raw.get("assetId")
        size = raw.get("size")
        if not isinstance(asset_id, int) or isinstance(asset_id, bool):
            raise SourceError(f"Publication APK {name!r} has no numeric asset ID")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise SourceError(f"Publication APK {name!r} has no valid byte size")
        if raw.get("fdroidDecision") == "excluded-oversize" or raw.get("fdroidEligibility") is False:
            eprint(
                f"Skipping {repository} release {release_tag} asset {name}: "
                f"{raw.get('fdroidDecisionReason') or 'publication handoff marks this APK as over the F-Droid size limit'}"
            )
            continue
        if limit is not None and size > limit:
            decision_reason = str(raw.get("fdroidDecisionReason") or f"{size} bytes exceeds max-repo-asset-size={limit}")
            eprint(
                f"Skipping {repository} release {release_tag} asset {name}: "
                f"{decision_reason}; publication decision={raw.get('fdroidDecision', 'excluded-oversize')}"
            )
            continue
        result.append(
            Asset(
                source_name=source_name,
                repository=repository,
                release_tag=release_tag,
                release_name=f"Release {release_tag}",
                published_at="",
                prerelease=False,
                asset_id=asset_id,
                asset_name=name,
                asset_url=f"repos/{repository}/releases/assets/{asset_id}",
                browser_download_url=f"https://github.com/{repository}/releases/download/{release_tag}/{name}",
                github_digest=f"sha256:{raw['sha256']}" if raw.get("sha256") else None,
                size=size,
                token_env=None,
                package_hint=str(raw.get("packageName") or source.get("built-apps", {}).get(str(raw.get("target", "")).lower(), "")),
                version_hint=str(raw.get("version", "")).removesuffix("-SECONDARY"),
            )
        )
    return result


def publication_diagnostics(publication_path: Path | None) -> list[dict[str, Any]]:
    if publication_path is None:
        return []
    try:
        payload = json.loads(publication_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as exc:
        raise SourceError(f"Invalid publication handoff {publication_path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schemaVersion") != 1:
        raise SourceError(f"Unsupported publication handoff: {publication_path}")
    assets = payload.get("assets", [])
    if not isinstance(assets, list):
        raise SourceError(f"Publication handoff has no assets array: {publication_path}")
    fields = (
        "target", "arch", "mode", "version", "assetId", "assetName", "size",
        "fdroidDecision", "fdroidDecisionReason", "fdroidMaxRepoAssetSize", "apkComposition",
    )
    return [
        {key: raw[key] for key in fields if key in raw}
        for raw in assets
        if isinstance(raw, dict) and raw.get("fdroidDecision") == "excluded-oversize"
    ]


def download_asset(asset: Asset, destination: Path) -> None:
    env = source_environment(asset.token_env)
    destination.parent.mkdir(parents=True, exist_ok=True)
    label = (
        f"Failed to download {asset.repository} release {asset.release_tag} "
        f"asset {asset.asset_name}"
    )

    def request() -> None:
        # A fresh sibling file per attempt prevents partial bytes being reused and
        # replaces the destination only after the temporary download has been validated.
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix=f".{destination.name}.",
                suffix=".part", delete=False,
            ) as output:
                temporary_path = Path(output.name)
                try:
                    completed = subprocess.run(
                        ["gh", "api", "-H", "Accept: application/octet-stream", asset.asset_url],
                        check=False,
                        stdout=output,
                        stderr=subprocess.PIPE,
                        env=env,
                        timeout=GITHUB_DOWNLOAD_TIMEOUT,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise TransientGitHubError("GitHub asset download timed out") from exc
            check_github_result(completed, label=label)
            actual_size = temporary_path.stat().st_size
            if actual_size == 0 or (asset.size is not None and actual_size < asset.size):
                raise TransientGitHubError(
                    f"Downloaded incomplete APK {asset.asset_name}: "
                    f"got {actual_size} bytes, expected {asset.size}"
                )
            if asset.size is not None and actual_size != asset.size:
                raise SourceError(
                    f"Downloaded APK size mismatch for {asset.asset_name}: "
                    f"expected {asset.size}, got {actual_size}"
                )
            if asset.github_digest:
                verify_github_digest(asset, file_sha256(temporary_path))
            temporary_path.replace(destination)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    github_retry(request, label=label)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def verify_github_digest(asset: Asset, actual_sha256: str) -> None:
    if not asset.github_digest:
        return
    algorithm, separator, expected = asset.github_digest.partition(":")
    if not separator or algorithm.lower() != "sha256":
        raise SourceError(
            f"Unsupported GitHub digest for {asset.asset_name}: {asset.github_digest}"
        )
    if expected.upper() != actual_sha256:
        raise SourceError(
            f"GitHub digest mismatch for {asset.asset_name}: "
            f"expected {expected.upper()}, got {actual_sha256}"
        )



def native_codes_from_apk(path: Path) -> tuple[str, ...]:
    """Return ABIs represented by packaged native libraries, matching F-Droid."""
    abis: set[str] = set()
    try:
        with zipfile.ZipFile(path) as apk:
            for name in apk.namelist():
                match = re.fullmatch(r"lib/([^/]+)/[^/]+\.so", name)
                if match:
                    abis.add(match.group(1))
    except zipfile.BadZipFile:
        # Test fixtures and unusual containers can still be inspected by aapt.
        return ()
    return tuple(sorted(abis))

def inspect_apk(path: Path) -> ApkIdentity:
    aapt = subprocess.run(
        ["aapt", "dump", "badging", str(path)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if aapt.returncode != 0:
        raise SourceError(f"aapt rejected {path.name}: {aapt.stderr.strip()}")
    package_match = PACKAGE_RE.search(aapt.stdout)
    if not package_match:
        raise SourceError(f"Could not read package identity from {path.name}")

    signer = subprocess.run(
        ["apksigner", "verify", "--print-certs", str(path)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if signer.returncode != 0:
        raise SourceError(f"apksigner rejected {path.name}: {signer.stderr.strip()}")
    certificate_match = CERT_RE.search(signer.stdout + "\n" + signer.stderr)
    if not certificate_match:
        raise SourceError(f"Could not read signer certificate from {path.name}")

    native_codes = native_codes_from_apk(path)
    if not native_codes:
        native_match = NATIVE_CODE_RE.search(aapt.stdout)
        native_codes = (
            tuple(QUOTED_VALUE_RE.findall(native_match.group(1)))
            if native_match
            else ()
        )

    return ApkIdentity(
        package_name=package_match.group("name"),
        version_code=package_match.group("code"),
        version_name=package_match.group("version") or "",
        certificate_sha256=normalize_fingerprint(certificate_match.group(1)),
        sha256=file_sha256(path),
        native_codes=native_codes,
    )


def validate_source_pins(source: dict[str, Any], identity: ApkIdentity) -> None:
    name = str(source.get("name") or source["repository"])
    allow_unpinned = bool(source.get("allow-unpinned", False))
    if allow_unpinned and source.get("repository") != "@self":
        raise SourceError(f"{name}: allow-unpinned is restricted to repository = '@self'")

    package_certificates = source.get("package-certificates", {})
    if not isinstance(package_certificates, dict):
        raise SourceError(f"{name}: package-certificates must be a table")
    for package_name, certificates in package_certificates.items():
        if not isinstance(package_name, str) or not isinstance(certificates, list):
            raise SourceError(
                f"{name}: package-certificates must map package names to arrays"
            )
        if not certificates or not all(isinstance(value, str) for value in certificates):
            raise SourceError(
                f"{name}: certificate pins for {package_name!r} must be a non-empty array"
            )

    if allow_unpinned:
        return
    if not package_certificates:
        raise SourceError(
            f"{name}: external sources must define package-certificates"
        )
    certificates = package_certificates.get(identity.package_name)
    if not certificates:
        raise SourceError(
            f"{name}: unexpected package {identity.package_name!r}; "
            f"allowed: {', '.join(sorted(package_certificates))}"
        )
    normalized_certificates = {
        normalize_fingerprint(str(value)) for value in certificates
    }
    if identity.certificate_sha256 not in normalized_certificates:
        raise SourceError(
            f"{name}: signer changed for {identity.package_name}: "
            f"{identity.certificate_sha256}"
        )


def validate_asset_native_codes(
    source: dict[str, Any], asset: Asset, identity: ApkIdentity
) -> None:
    expectations = source.get("asset-native-codes")
    if expectations is None:
        return
    source_name = str(source.get("name") or source["repository"])
    if not isinstance(expectations, dict) or not expectations:
        raise SourceError(f"{source_name}: asset-native-codes must be a non-empty table")

    matched: list[tuple[str, tuple[str, ...]]] = []
    for pattern, raw_codes in expectations.items():
        if not isinstance(pattern, str) or not isinstance(raw_codes, list):
            raise SourceError(
                f"{source_name}: asset-native-codes must map glob patterns to arrays"
            )
        if not raw_codes or not all(isinstance(value, str) and value for value in raw_codes):
            raise SourceError(
                f"{source_name}: native-code expectation for {pattern!r} must be non-empty"
            )
        if fnmatch.fnmatchcase(asset.asset_name, pattern):
            matched.append((pattern, tuple(sorted(set(raw_codes)))))

    if not matched:
        raise SourceError(
            f"{source_name}: selected asset {asset.asset_name!r} has no asset-native-codes rule"
        )
    if len(matched) != 1:
        patterns = ", ".join(pattern for pattern, _ in matched)
        raise SourceError(
            f"{source_name}: asset {asset.asset_name!r} matches several native-code rules: "
            f"{patterns}"
        )
    pattern, expected = matched[0]
    actual = tuple(sorted(identity.native_codes))
    if actual != expected:
        raise SourceError(
            f"{source_name}: asset {asset.asset_name!r} matched {pattern!r} but declares "
            f"nativeCodes={actual}; expected {expected}"
        )


def selection_digest(source: dict[str, Any], assets: list[Asset], max_size: int | None) -> str:
    """Compare discovery inputs, not just retained APK IDs, without downloading APKs."""
    payload = {
        "policy": source,
        "maxSize": max_size,
        "assets": [
            [a.repository, a.asset_id, a.asset_name, a.release_tag, a.prerelease, a.size, a.github_digest, a.state_digest or a.state_id]
            for a in assets
        ],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def probe_sources(config_path: Path, provenance_path: Path) -> bool:
    config = load_config(config_path)
    max_size = config.get("max-repo-asset-size")
    old = load_provenance(provenance_path).get("selectionDigests", {}) if provenance_path.exists() else {}
    if not isinstance(old, dict):
        raise SourceError(f"Invalid selectionDigests in {provenance_path}")
    desired = {}
    for source in config["source"]:
        name = str(source["name"])
        assets = matching_assets(source, max_repo_asset_size=max_size)
        if not assets and source["repository"] != "@self":
            raise SourceError(f"{name}: no matching APK release assets found")
        desired[name] = selection_digest(source, assets, max_size)
        if desired[name] != old.get(name):
            print(f"Candidate inventory or retention policy changed: {name}")
    changed = old != desired
    print(f"changed={int(changed)}")
    return changed


def version_group(record: dict[str, Any]) -> str:
    # Different ABI APKs can carry different version codes for one app version.
    return str(record["versionName"] or record["versionCode"])


def version_sort_key(value: str) -> tuple:
    return tuple((0, int(part)) if part.isdigit() else (1, part.lower())
                 for part in re.split(r"[.-]", value))


def historical_packages(asset: Asset) -> dict[str, str]:
    """Read the producer configuration at the release tag, never an alias list."""
    endpoint = f"repos/{asset.repository}/contents/config.toml?ref={quote(asset.release_tag, safe='')}"
    try:
        content = gh_json(endpoint, token_env=asset.token_env)
    except SourceError as exc:
        if "HTTP 404" in str(exc):
            return {}
        raise
    try:
        config = tomllib.loads(base64.b64decode(content["content"]).decode("utf-8"))
    except (KeyError, TypeError, ValueError) as exc:
        raise SourceError(f"Invalid historical configuration for {asset.release_tag}") from exc
    apps = config.get("apps", {})
    if not isinstance(apps, dict):
        return {}
    return {name: app["package-name"] for name, app in apps.items()
            if isinstance(app, dict) and isinstance(app.get("package-name"), str)
            and isinstance(app.get("build"), dict)}


def read_release_state(asset: Asset, directory: Path) -> dict[int, dict[str, Any]]:
    state_asset = replace(asset, asset_id=asset.state_id,
                          asset_name="patched-kushion-build-state.json",
                          asset_url=f"repos/{asset.repository}/releases/assets/{asset.state_id}",
                          size=asset.state_size, github_digest=asset.state_digest)
    path = directory / f"{asset.state_id}.json"
    download_asset(state_asset, path)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise SourceError(f"Invalid build-state for {asset.release_tag}") from exc
    if not isinstance(state, dict) or state.get("schemaVersion") != 1 or str(state.get("releaseTag")) != asset.release_tag:
        raise SourceError(f"Unexpected build-state for {asset.release_tag}")
    result = {}
    for field in ("artifactsByInputId", "variants"):
        rows = state.get(field, {})
        if not isinstance(rows, dict):
            raise SourceError(f"Invalid {field} for {asset.release_tag}")
        for row in rows.values():
            if not isinstance(row, dict) or row.get("mode") != "apk" or type(row.get("assetId")) is not int:
                continue
            if str(row.get("releaseTag")) != asset.release_tag:
                continue
            asset_id = row["assetId"]
            prior = result.get(asset_id)
            if prior and any(prior.get(key) != row.get(key) for key in ("assetName", "sha256", "version", "target")):
                raise SourceError(f"Conflicting build-state records for asset {asset_id}")
            if prior and prior.get("packageName") and row.get("packageName") and prior["packageName"] != row["packageName"]:
                raise SourceError(f"Conflicting package metadata for asset {asset_id}")
            if not prior or row.get("packageName"):
                result[asset_id] = row
    return result


def hydrate_built_assets(source: dict[str, Any], assets: list[Asset], directory: Path,
                         inspect_unknown: Callable[[Asset], ApkIdentity], *,
                         previous_hints: dict[str, list[str]] | None = None,
                         retained_hints: dict[str, list[str]] | None = None) -> list[Asset]:
    """Metadata is a selection hint; every selected APK is still verified.

    Only sync reads release-state assets, not the inventory probe. Historical
    copies with the same SHA-256 can reuse metadata, irrespective of names.
    Missing metadata is resolved from the APK itself, not guessed from a name.
    """
    states = {}
    configurations = {}
    hints = {}
    previous_hints = previous_hints or {}
    resolved = []
    for asset in reversed(assets):
        package, version = asset.package_hint, asset.version_hint
        digest = asset.github_digest
        digest_key = digest.lower() if digest else None
        if not (package and version) and digest_key in hints:
            package, version = hints[digest_key]
        if not (package and version) and asset.state_id is not None:
            if type(asset.state_id) is not int or asset.state_id <= 0:
                raise SourceError(f"Invalid state asset ID for {asset.release_tag}")
            if asset.state_id not in states:
                states[asset.state_id] = read_release_state(asset, directory)
            row = states[asset.state_id].get(asset.asset_id)
            if row:
                if row.get("assetName") != asset.asset_name:
                    raise SourceError(f"Build-state asset name mismatch: {asset.asset_id}")
                sha = row.get("sha256")
                if isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha):
                    if digest and digest.lower() != f"sha256:{sha.lower()}":
                        raise SourceError(f"Build-state digest mismatch: {asset.asset_id}")
                    digest = f"sha256:{sha}"
                    digest_key = digest.lower()
                    package = str(row.get("packageName") or "")
                    version = str(row.get("version") or "").removesuffix("-SECONDARY")
                    # Early state entries recorded the exact asset name, digest,
                    # target and ABI but not a version. Recover only the version
                    # from that digest-bound producer filename; the package
                    # identity still comes from metadata or APK inspection.
                    if not version and row.get("arch") in {"universal", "arm64-v8a", "arm-v7a", "armeabi-v7a", "x86", "x86_64"}:
                        match = re.search(r"-v([0-9][A-Za-z0-9._+-]*)-" + re.escape(row["arch"]) + r"\.apk$", asset.asset_name)
                        if match:
                            version = match.group(1).removesuffix("-SECONDARY")
                    if not package:
                        if asset.release_tag not in configurations:
                            configurations[asset.release_tag] = historical_packages(asset)
                        package = configurations[asset.release_tag].get(str(row.get("target")), "")
        if not (package and version):
            # Only verified APK identities may persist as hints for incomplete
            # historical producer records. A changed digest cannot reuse them.
            prior = previous_hints.get(digest_key) if digest_key else None
            if (isinstance(prior, list) and len(prior) == 2
                    and all(isinstance(value, str) and value for value in prior)):
                package, version = prior
            else:
                identity = inspect_unknown(asset)
                package, version = identity.package_name, identity.version_name or identity.version_code
                digest = digest or f"sha256:{identity.sha256}"
                digest_key = digest.lower()
            if retained_hints is not None and digest_key:
                retained_hints[digest_key] = [package, version]
        if digest_key:
            hints[digest_key] = (package, version)
        resolved.append(replace(asset, package_hint=package, version_hint=version, github_digest=digest))
    return list(reversed(resolved))


def candidate_batches(source: dict[str, Any], assets: list[Asset]):
    """Yield newest candidate version batches, including all matching ABI assets.

    For our builds, use publication identity and version metadata to gather
    variants across release tags without downloading the full history.
    For external apps the release tag is the discovery batch; actual APK
    version names, not tag counts, consume the retention quota.
    """
    if source["repository"] == "@self":
        groups: dict[str, dict[str, dict[str, Asset]]] = {}
        for asset in assets:
            if asset.package_hint not in source["package-allowlist"] or not asset.version_hint:
                continue
            # A newer release may replace a filename. Preserve distinct ABI assets
            # and group renamed assets by the stable package identity.
            groups.setdefault(asset.package_hint, {}).setdefault(asset.version_hint, {})[asset.asset_name] = asset
        for package, versions in groups.items():
            for version in sorted(versions, key=version_sort_key, reverse=True):
                yield package, list(versions[version].values())
    else:
        package, = source["package-certificates"]
        groups: dict[str, list[Asset]] = {}
        for asset in assets:
            groups.setdefault(asset.release_tag, []).append(asset)
        batches = list(reversed(list(groups.values())))
        if source.get("include-prereleases"):
            # Keep the newest eligible stable version within the same quota.
            stable = next((batch for batch in batches if not batch[0].prerelease), None)
            if stable is not None:
                batches.remove(stable)
                batches.insert(0, stable)
        for batch in batches:
            yield package, batch


def retained_records(records: list[dict[str, Any]], config: dict[str, Any]) -> list[dict[str, Any]]:
    limits = {str(source["name"]): source["version-limit"] for source in config["source"]}
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        grouped.setdefault((record["source"], record["packageName"]), []).append(record)
    result = []
    for (source, _), rows in grouped.items():
        versions: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            versions.setdefault(version_group(row), []).append(row)

        def rank(name: str) -> int:
            return max(int(row["versionCode"]) for row in versions[name])

        names = sorted(versions, key=rank, reverse=True)
        limit = limits[source]
        stable = next((name for name in names if any(not row["prerelease"] for row in versions[name])), None)
        selected = names[:limit]
        if stable is not None and stable not in selected:
            selected[-1] = stable
        for name in selected:
            result.extend(versions[name])
    return result


def load_config(path: Path) -> dict[str, Any]:
    try:
        project = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SourceError(f"Project configuration not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise SourceError(f"Invalid TOML in {path}: {exc}") from exc
    if project.get("config-version") != 1:
        raise SourceError(f"{path}: expected config-version = 1")

    fdroid = project.get("fdroid")
    if not isinstance(fdroid, dict):
        raise SourceError(f"{path}: missing [fdroid] configuration")
    unknown_fdroid_keys = set(fdroid) - {"max-repo-asset-size", "include-built-releases", "version-limit"}
    if unknown_fdroid_keys:
        raise SourceError(f"{path}: unsupported fdroid keys: {', '.join(sorted(unknown_fdroid_keys))}")
    max_repo_asset_size = fdroid.get("max-repo-asset-size")
    if max_repo_asset_size is not None and (
        not isinstance(max_repo_asset_size, int)
        or isinstance(max_repo_asset_size, bool)
        or max_repo_asset_size < 1
    ):
        raise SourceError(f"{path}: max-repo-asset-size must be a positive byte count")
    include_built_releases = fdroid.get("include-built-releases", True)
    if not isinstance(include_built_releases, bool):
        raise SourceError(f"{path}: include-built-releases must be true or false")
    version_limit = fdroid.get("version-limit", 3)
    if not isinstance(version_limit, int) or isinstance(version_limit, bool) or version_limit < 1:
        raise SourceError(f"{path}: version-limit must be a positive integer")

    raw_apps = project.get("apps")
    if not isinstance(raw_apps, dict) or not raw_apps:
        raise SourceError(f"{path}: missing non-empty [apps] catalog")

    sources: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    active_built_apps = [
        (str(app_name), str(app.get("package-name")))
        for app_name, app in raw_apps.items()
        if isinstance(app_name, str)
        and isinstance(app, dict)
        and isinstance(app.get("build"), dict)
        and str(app["build"].get("build-mode", "apk")) != "module"
        and isinstance(app.get("package-name"), str)
        and app.get("package-name")
    ]
    active_built_packages = sorted(package for _, package in active_built_apps)
    built_apps = {name.lower(): package for name, package in active_built_apps}
    if include_built_releases and active_built_packages:
        sources.append(
            {
                "name": "patched-kushion",
                "display-name": "patched-kushion",
                "repository": "@self",
                "asset-patterns": ["*.apk"],
                "version-limit": version_limit,
                "built-apps": built_apps,
                "include-prereleases": False,
                "allow-unpinned": True,
                "package-allowlist": active_built_packages,
            }
        )
        seen_names.add("patched-kushion")
    seen_packages: set[str] = set()

    allowed_release_keys = {
        "repository",
        "asset-patterns",
        "asset-exclude-patterns",
        "version-limit",
        "include-prereleases",
        "token-env",
        "max-asset-size",
        "certificates",
        "asset-native-codes",
    }
    for app_name, app in raw_apps.items():
        if not isinstance(app_name, str) or not isinstance(app, dict):
            raise SourceError(f"{path}: every app must be a TOML table")
        build = app.get("build")
        release = app.get("release")
        if isinstance(build, dict) == isinstance(release, dict):
            raise SourceError(f"{path}: app {app_name!r} must define exactly one of .build or .release")
        package_name = app.get("package-name")
        if package_name is not None:
            if not isinstance(package_name, str) or not package_name:
                raise SourceError(f"{path}: app {app_name!r} has invalid package-name")
            if package_name in seen_packages:
                raise SourceError(f"{path}: duplicate package-name {package_name!r}")
            seen_packages.add(package_name)
        if not isinstance(release, dict):
            continue
        if not SOURCE_NAME_RE.fullmatch(app_name):
            raise SourceError(
                f"{path}: release app key may use only letters, digits, dot, underscore, or dash: "
                f"{app_name!r}"
            )
        if app_name in seen_names:
            raise SourceError(f"{path}: duplicate release source name {app_name!r}")
        seen_names.add(app_name)

        if not isinstance(package_name, str) or not package_name:
            raise SourceError(f"{path}: release app {app_name!r} needs package-name")

        unknown = set(release) - allowed_release_keys
        if unknown:
            raise SourceError(
                f"{path}: unsupported release keys for {app_name!r}: {', '.join(sorted(unknown))}"
            )
        repository = release.get("repository")
        if not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository):
            raise SourceError(
                f"{path}: release app {app_name!r} repository must use OWNER/REPOSITORY form"
            )
        certificates = release.get("certificates")
        if not isinstance(certificates, list) or not certificates or not all(
            isinstance(value, str) and value for value in certificates
        ):
            raise SourceError(
                f"{path}: release app {app_name!r} must define a non-empty certificates array"
            )

        source: dict[str, Any] = {
            "name": app_name,
            "display-name": str(app.get("display-name") or app_name),
            "repository": repository,
            "package-certificates": {package_name: certificates},
            "version-limit": version_limit,
        }
        for key in allowed_release_keys - {"repository", "certificates"}:
            if key in release:
                source[key] = release[key]

        limit = source["version-limit"]
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise SourceError(f"{path}: invalid version-limit for release app {app_name!r}")
        token_env = source.get("token-env")
        if token_env is not None and (
            not isinstance(token_env, str) or not ENV_NAME_RE.fullmatch(token_env)
        ):
            raise SourceError(f"{path}: invalid token-env for release app {app_name!r}")
        native_expectations = source.get("asset-native-codes")
        if native_expectations is not None:
            if not isinstance(native_expectations, dict) or not native_expectations:
                raise SourceError(
                    f"{path}: asset-native-codes for release app {app_name!r} must be a non-empty table"
                )
            for pattern, codes in native_expectations.items():
                if not isinstance(pattern, str) or not pattern:
                    raise SourceError(
                        f"{path}: asset-native-codes for release app {app_name!r} has an invalid pattern"
                    )
                if not isinstance(codes, list) or not codes or not all(
                    isinstance(value, str) and value for value in codes
                ):
                    raise SourceError(
                        f"{path}: native codes for {pattern!r} in release app {app_name!r} "
                        "must be a non-empty string array"
                    )
        sources.append(source)

    return {
        "max-repo-asset-size": max_repo_asset_size,
        "source": sources,
    }

def safe_filename_part(value: str) -> str:
    return SAFE_NAME_RE.sub("_", value).strip("._-") or "apk"


def load_cached_assets(
    provenance_path: Path, repo_dir: Path
) -> dict[tuple[str, str, int], CachedAsset]:
    if not provenance_path.exists():
        return {}
    try:
        manifest = json.loads(provenance_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SourceError(f"Invalid provenance JSON in {provenance_path}: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") not in {1, 2, 3, 4}:
        raise SourceError(f"Unsupported provenance schema in {provenance_path}")
    packages = manifest.get("packages")
    if not isinstance(packages, list):
        raise SourceError(f"Invalid packages array in {provenance_path}")

    cached: dict[tuple[str, str, int], CachedAsset] = {}
    for record in packages:
        if not isinstance(record, dict):
            raise SourceError(f"Invalid package record in {provenance_path}")
        asset_id = record.get("assetId")
        if not isinstance(asset_id, int) or isinstance(asset_id, bool):
            # Schema version 1 did not record immutable GitHub asset IDs, so it
            # cannot be reused safely after an upstream asset replacement.
            continue
        source = record.get("source")
        repository = record.get("repository")
        filename = record.get("repoFilename")
        if not all(
            isinstance(value, str) and value
            for value in (source, repository, filename)
        ):
            raise SourceError(f"Incomplete cached package record in {provenance_path}")
        if Path(filename).name != filename or not filename.lower().endswith(".apk"):
            raise SourceError(f"Unsafe cached APK filename in {provenance_path}: {filename!r}")
        key = (source, repository, asset_id)
        if key in cached:
            raise SourceError(f"Duplicate cached GitHub asset ID in {provenance_path}: {key}")
        cached[key] = CachedAsset(path=repo_dir / filename, record=record)
    return cached


def cached_identity(asset: Asset, cached: CachedAsset) -> ApkIdentity | None:
    if cached.path.is_symlink() or not cached.path.is_file():
        return None
    try:
        identity = inspect_apk(cached.path)
        record = cached.record
        if identity.package_name != str(record.get("packageName", "")):
            return None
        if identity.version_code != str(record.get("versionCode", "")):
            return None
        if identity.version_name != str(record.get("versionName", "")):
            return None
        if identity.sha256 != normalize_sha256(
            str(record.get("sha256", "")), label="APK digest"
        ):
            return None
        if identity.certificate_sha256 != normalize_fingerprint(
            str(record.get("certificateSha256", ""))
        ):
            return None
        native_codes = record.get("nativeCodes")
        if not isinstance(native_codes, list) or not all(
            isinstance(value, str) for value in native_codes
        ):
            return None
        if identity.native_codes != tuple(native_codes):
            return None
        verify_github_digest(asset, identity.sha256)
        return identity
    except (OSError, SourceError, subprocess.SubprocessError, ValueError):
        return None


def sync_sources(
    config_path: Path,
    repo_dir: Path,
    provenance_path: Path,
    publication_path: Path | None = None,
) -> None:
    config = load_config(config_path)
    max_repo_asset_size = config.get("max-repo-asset-size")
    repo_dir.parent.mkdir(parents=True, exist_ok=True)
    provenance_path.parent.mkdir(parents=True, exist_ok=True)
    cached_assets = load_cached_assets(provenance_path, repo_dir)
    previous_hints = load_provenance(provenance_path).get("verifiedIdentityHints", {}) if provenance_path.exists() else {}
    if not isinstance(previous_hints, dict):
        raise SourceError("Invalid verifiedIdentityHints in provenance")
    retained_hints: dict[str, list[str]] = {}
    handoff_diagnostics = publication_diagnostics(publication_path)
    reused_count = 0
    downloaded_count = 0

    with tempfile.TemporaryDirectory(prefix="fdroid-sync-", dir=repo_dir.parent) as temp_name:
        temp = Path(temp_name)
        downloads = temp / "downloads"
        staged_repo = temp / "repo"
        staged_repo.mkdir()
        records: list[dict[str, Any]] = []
        identities: dict[tuple[str, str, tuple[str, ...]], dict[str, Any]] = {}
        selection_digests: dict[str, str] = {}
        output_by_sha: dict[str, Path] = {}

        for source in config["source"]:
            direct_assets = publication_assets(
                source, publication_path, max_repo_asset_size=max_repo_asset_size
            )
            complete_inventory = True
            try:
                assets = matching_assets(source, max_repo_asset_size=max_repo_asset_size)
            except SourceError as exc:
                complete_inventory = False
                if (direct_assets or handoff_diagnostics) and str(source.get("repository", "")) == "@self":
                    eprint(
                        f"Built-release listing could not be queried ({exc}); "
                        "using the current publication handoff for @self"
                    )
                    # A failed listing is not evidence that previously retained APKs
                    # disappeared. Keep their immutable IDs as candidates.
                    assets = [
                        Asset(
                            source_name=c.record["source"], repository=c.record["repository"],
                            release_tag=c.record["releaseTag"], release_name=c.record["releaseName"],
                            published_at=c.record["publishedAt"], prerelease=c.record["prerelease"],
                            asset_id=c.record["assetId"], asset_name=c.record["assetName"],
                            asset_url=f"repos/{c.record['repository']}/releases/assets/{c.record['assetId']}",
                            browser_download_url=c.record["assetUrl"], github_digest=c.record.get("githubDigest"),
                            size=c.record.get("assetSize"), token_env=None,
                            package_hint=c.record.get("packageName", ""), version_hint=c.record.get("versionName") or c.record.get("versionCode", ""),
                        )
                        for c in cached_assets.values()
                        if c.record["source"] == source["name"]
                        and c.record["repository"] == expand_repository("@self")
                        and c.record.get("packageName") in source["package-allowlist"]
                        and any(fnmatch.fnmatchcase(c.record["assetName"], pattern)
                                for pattern in source["asset-patterns"])
                        and (max_repo_asset_size is None or
                             isinstance(c.record.get("assetSize"), int) and c.record["assetSize"] <= max_repo_asset_size)
                    ]
                else:
                    raise
            seen_asset_ids = {asset.asset_id for asset in assets}
            assets.extend(asset for asset in direct_assets if asset.asset_id not in seen_asset_ids)
            source_name = str(source["name"])
            if complete_inventory:
                selection_digests[source_name] = selection_digest(source, assets, max_repo_asset_size)
            elif source["repository"] == "@self":
                # An incomplete listing cannot establish that old identity
                # hints are no longer needed, even if no candidates remain.
                retained_hints.update(previous_hints)
            if not assets:
                if source["repository"] == "@self":
                    eprint(f"{source_name}: no size-eligible built APKs")
                    continue
                raise SourceError(f"{source_name}: no matching APK release assets found")
            asset_order = {asset.asset_id: index for index, asset in enumerate(assets)}
            acquired: dict[int, tuple[ApkIdentity, Path]] = {}

            def acquire(asset: Asset) -> tuple[ApkIdentity, Path]:
                nonlocal reused_count, downloaded_count
                if asset.asset_id in acquired:
                    return acquired[asset.asset_id]
                download_path = downloads / safe_filename_part(source_name) / f"{asset_order[asset.asset_id]:04d}-{safe_filename_part(asset.asset_name)}"
                cached = cached_assets.get((asset.source_name, asset.repository, asset.asset_id))
                identity = cached_identity(asset, cached) if cached else None
                if identity is not None:
                    apk_path = cached.path
                    reused_count += 1
                else:
                    download_asset(asset, download_path)
                    apk_path = download_path
                    identity = inspect_apk(apk_path)
                    downloaded_count += 1
                verify_github_digest(asset, identity.sha256)
                if max_repo_asset_size is not None and apk_path.stat().st_size > max_repo_asset_size:
                    raise SourceError(f"{asset.asset_name}: downloaded APK exceeds max-repo-asset-size={max_repo_asset_size}")
                acquired[asset.asset_id] = (identity, apk_path)
                return identity, apk_path

            if source["repository"] == "@self":
                assets = hydrate_built_assets(source, assets, temp / "release-state", lambda asset: acquire(asset)[0],
                    previous_hints=previous_hints, retained_hints=retained_hints)
            for package, batch in candidate_batches(source, assets):
                versions = {version_group(row) for row in records if row["packageName"] == package}
                if len(versions) >= source["version-limit"]:
                    continue
                for asset in batch:
                    identity, apk_path = acquire(asset)
                    package_allowlist = source.get("package-allowlist")
                    if (
                        isinstance(package_allowlist, list)
                        and identity.package_name not in package_allowlist
                    ):
                        eprint(
                            f"Skipping retired/unconfigured built package {identity.package_name} "
                            f"from {asset.release_tag}/{asset.asset_name}"
                        )
                        continue
                    if identity.package_name != package:
                        raise SourceError(f"{asset.asset_name}: expected package {package}, got {identity.package_name}")
                    if max_repo_asset_size is not None:
                        actual_size = apk_path.stat().st_size
                        if actual_size > max_repo_asset_size:
                            raise SourceError(
                                f"{asset.asset_name}: downloaded APK is {actual_size} bytes, "
                                f"exceeding max-repo-asset-size={max_repo_asset_size}"
                            )
                    verify_github_digest(asset, identity.sha256)
                    validate_source_pins(source, identity)
                    validate_asset_native_codes(source, asset, identity)

                    identity_key = (
                        identity.package_name,
                        identity.version_code,
                        identity.native_codes,
                    )
                    previous_record = identities.get(identity_key)
                    if previous_record is not None:
                        if previous_record["sha256"] != identity.sha256 and source["repository"] != "@self":
                            raise SourceError(
                                f"Conflicting APKs for {identity.package_name} versionCode "
                                f"{identity.version_code} nativeCodes={identity.native_codes}: "
                                f"{previous_record['sha256']} and {identity.sha256}"
                            )
                        # Batches are visited by version, not publication order.
                        if asset_order[asset.asset_id] < asset_order[previous_record["assetId"]]:
                            continue
                        records.remove(previous_record)

                    if identity.sha256 not in output_by_sha:
                        abi_part = (
                            "_" + safe_filename_part("-".join(identity.native_codes))
                            if identity.native_codes else ""
                        )
                        filename = (
                            f"{safe_filename_part(identity.package_name)}_"
                            f"{safe_filename_part(identity.version_code)}{abi_part}_"
                            f"{identity.sha256[:12].lower()}.apk"
                        )
                        output = staged_repo / filename
                        shutil.copyfile(apk_path, output)
                        output_by_sha[identity.sha256] = output

                    record = {
                        "source": source_name,
                        "repository": asset.repository,
                        "releaseTag": asset.release_tag,
                        "releaseName": asset.release_name,
                        "publishedAt": asset.published_at,
                        "prerelease": asset.prerelease,
                        "assetId": asset.asset_id,
                        "assetName": asset.asset_name,
                        "assetUrl": asset.browser_download_url,
                        "packageName": identity.package_name,
                        "versionCode": identity.version_code,
                        "versionName": identity.version_name,
                        "sha256": identity.sha256,
                        "certificateSha256": identity.certificate_sha256,
                        "nativeCodes": list(identity.native_codes),
                        "githubDigest": asset.github_digest,
                        "assetSize": asset.size,
                        "repoFilename": output_by_sha[identity.sha256].name,
                    }
                    identities[identity_key] = record
                    records.append(record)

        records = retained_records(records, config)
        referenced_filenames = {str(record["repoFilename"]) for record in records}
        for apk in staged_repo.glob("*.apk"):
            if apk.name not in referenced_filenames:
                apk.unlink()

        old_apks = list(repo_dir.glob("*.apk")) if repo_dir.exists() else []
        repo_dir.mkdir(parents=True, exist_ok=True)
        for apk in old_apks:
            apk.unlink()
        for apk in sorted(staged_repo.glob("*.apk")):
            shutil.move(str(apk), repo_dir / apk.name)

        diagnostic_by_asset: dict[str, dict[str, Any]] = {}
        if provenance_path.exists():
            try:
                previous_manifest = json.loads(provenance_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SourceError(f"Invalid provenance JSON in {provenance_path}: {exc}") from exc
            if isinstance(previous_manifest, dict):
                previous_diagnostics = previous_manifest.get("publicationDiagnostics", [])
                if isinstance(previous_diagnostics, list):
                    for row in previous_diagnostics:
                        if not isinstance(row, dict):
                            continue
                        key = str(row.get("assetId") or row.get("assetName") or "")
                        if key:
                            diagnostic_by_asset[key] = row
        for diagnostic in handoff_diagnostics:
            diagnostic_key = str(diagnostic.get("assetId") or diagnostic.get("assetName") or "")
            if diagnostic_key:
                diagnostic_by_asset[diagnostic_key] = diagnostic

        all_publication_diagnostics = list(diagnostic_by_asset.values())

        manifest = {
            "schemaVersion": 4,
            "selectionDigests": selection_digests,
            "verifiedIdentityHints": retained_hints,
            "packages": sorted(
                records,
                key=lambda row: (
                    row["packageName"],
                    (0, int(row["versionCode"]))
                    if str(row["versionCode"]).isdigit()
                    else (1, str(row["versionCode"])),
                    row["repository"],
                    row["assetName"],
                ),
            ),
            "publicationDiagnostics": sorted(
                all_publication_diagnostics,
                key=lambda row: (str(row.get("target", "")), str(row.get("version", "")), str(row.get("arch", "")), str(row.get("assetName", ""))),
            ),
        }
        temporary_manifest = provenance_path.with_suffix(provenance_path.suffix + ".tmp")
        temporary_manifest.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary_manifest.replace(provenance_path)

    print(
        f"Prepared {len(referenced_filenames)} unique APK(s) from {len(config['source'])} "
        f"source(s): reused {reused_count}, downloaded {downloaded_count}"
    )
    for apk in sorted(repo_dir.glob("*.apk")):
        print(apk.name)


def load_provenance(path: Path) -> dict[str, Any]:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SourceError(f"Provenance file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SourceError(f"Invalid provenance JSON in {path}: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("schemaVersion") not in {1, 2, 3, 4}:
        raise SourceError(f"Unsupported provenance schema in {path}")
    packages = manifest.get("packages")
    if not isinstance(packages, list) or not all(isinstance(row, dict) for row in packages):
        raise SourceError(f"Invalid packages array in {path}")
    return manifest


def verify_repo_size(config_path: Path, repo_dir: Path) -> None:
    config = load_config(config_path)
    max_repo_asset_size = config.get("max-repo-asset-size")
    if max_repo_asset_size is None:
        raise SourceError(f"{config_path}: max-repo-asset-size is required for size verification")
    if not repo_dir.is_dir():
        raise SourceError(f"F-Droid repository directory not found: {repo_dir}")

    apk_paths = sorted(repo_dir.glob("*.apk"))
    oversized: list[tuple[Path, int]] = []
    for apk in apk_paths:
        size = apk.stat().st_size
        if size > max_repo_asset_size:
            oversized.append((apk, size))
    if oversized:
        details = ", ".join(f"{apk.name} ({size} bytes)" for apk, size in oversized)
        raise SourceError(
            f"F-Droid repository contains APKs above max-repo-asset-size="
            f"{max_repo_asset_size}: {details}"
        )
    print(
        f"Verified {len(apk_paths)} repository APK(s) at or below "
        f"max-repo-asset-size={max_repo_asset_size}"
    )


def verify_publish_tree_size(config_path: Path, root: Path) -> None:
    config = load_config(config_path)
    max_repo_asset_size = config.get("max-repo-asset-size")
    if max_repo_asset_size is None:
        raise SourceError(f"{config_path}: max-repo-asset-size is required for size verification")
    if not root.is_dir():
        raise SourceError(f"F-Droid publish tree not found: {root}")

    checked = 0
    oversized: list[tuple[Path, int]] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] == ".git":
            continue
        if path.is_symlink() or not path.is_file():
            continue
        checked += 1
        size = path.stat().st_size
        if size > max_repo_asset_size:
            oversized.append((relative, size))
    if oversized:
        details = ", ".join(f"{path} ({size} bytes)" for path, size in oversized)
        raise SourceError(
            f"F-Droid publish tree contains files above GitHub's configured blob limit "
            f"{max_repo_asset_size}: {details}"
        )
    print(
        f"Verified {checked} publishable file(s) at or below GitHub blob limit "
        f"{max_repo_asset_size}"
    )


def yaml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def write_source_metadata(config_path: Path, provenance_path: Path, metadata_dir: Path) -> None:
    config = load_config(config_path)
    manifest = load_provenance(provenance_path)
    records = manifest["packages"]
    metadata_dir.mkdir(parents=True, exist_ok=True)

    written = 0
    for source in config["source"]:
        if source["repository"] == "@self":
            continue
        source_name = str(source["name"])
        display_name = str(source.get("display-name") or source_name)
        repository = str(source["repository"])
        source_records = [row for row in records if row.get("source") == source_name]
        if not source_records:
            raise SourceError(f"{source_name}: no synced provenance records available for metadata")

        packages: dict[str, list[dict[str, Any]]] = {}
        for row in source_records:
            package_name = row.get("packageName")
            if not isinstance(package_name, str) or not package_name:
                raise SourceError(f"{source_name}: provenance record has no packageName")
            packages.setdefault(package_name, []).append(row)

        for package_name, package_records in sorted(packages.items()):
            stable_records = [row for row in package_records if not bool(row.get("prerelease", False))]
            if not stable_records:
                raise SourceError(
                    f"{source_name}: package {package_name} has prereleases but no stable release anchor"
                )
            try:
                current = max(stable_records, key=lambda row: int(str(row["versionCode"])))
                current_version_code = int(str(current["versionCode"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise SourceError(
                    f"{source_name}: stable provenance has a non-numeric versionCode for {package_name}"
                ) from exc

            path = metadata_dir / f"{package_name}.yml"
            if path.exists():
                raise SourceError(
                    f"{source_name}: metadata collision for package {package_name}: {path}"
                )
            current_version = str(current.get("versionName") or current.get("releaseTag") or "")
            source_url = f"https://github.com/{repository}"
            summary, description, categories = copy_fields(
                package_name, "Release mirror from " + repository,
            )
            body = [
                f"Name: {yaml_string(display_name)}",
                f"Summary: {yaml_string(summary)}",
                *([f"Categories: {json.dumps(categories)}"] if categories else []),
                *(["Description: |-", *(f"  {line}" if line else "" for line in description.splitlines())] if description else []),
                f"SourceCode: {yaml_string(source_url)}",
                f"CurrentVersion: {yaml_string(current_version)}",
                f"CurrentVersionCode: {current_version_code}",
                "",
            ]
            path.write_text("\n".join(body), encoding="utf-8")
            written += 1

    print(f"Wrote metadata for {written} external package(s)")


def verify_index_v1(provenance_path: Path, index_path: Path) -> None:
    manifest = load_provenance(provenance_path)
    try:
        with zipfile.ZipFile(index_path) as archive:
            try:
                raw_index = archive.read("index-v1.json")
            except KeyError as exc:
                raise SourceError(f"F-Droid index-v1.jar has no index-v1.json: {index_path}") from exc
    except FileNotFoundError as exc:
        raise SourceError(f"F-Droid index-v1.jar not found: {index_path}") from exc
    except zipfile.BadZipFile as exc:
        raise SourceError(f"Invalid F-Droid index-v1.jar: {index_path}: {exc}") from exc

    try:
        index = json.loads(raw_index.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SourceError(f"Invalid F-Droid index-v1 JSON in {index_path}: {exc}") from exc
    packages = index.get("packages") if isinstance(index, dict) else None
    if not isinstance(packages, dict):
        raise SourceError(f"Invalid packages map in {index_path}")

    verified = 0
    for record in manifest["packages"]:
        package_name = record.get("packageName")
        sha256 = record.get("sha256")
        filename = record.get("repoFilename")
        native_codes = record.get("nativeCodes")
        if not all(isinstance(value, str) and value for value in (package_name, sha256, filename)):
            raise SourceError(f"Incomplete package identity in {provenance_path}")
        if not isinstance(native_codes, list) or not all(
            isinstance(value, str) for value in native_codes
        ):
            raise SourceError(f"Invalid nativeCodes for {package_name} in {provenance_path}")

        releases = packages.get(package_name)
        if not isinstance(releases, list):
            raise SourceError(f"{package_name}: package missing from {index_path}")
        release = next(
            (
                item
                for item in releases
                if isinstance(item, dict)
                and isinstance(item.get("hash"), str)
                and item["hash"].upper() == sha256.upper()
            ),
            None,
        )
        if not isinstance(release, dict):
            raise SourceError(
                f"{package_name}: APK {sha256} ({filename}) missing from {index_path}"
            )
        if release.get("apkName") != filename:
            raise SourceError(
                f"{package_name}: index-v1 apkName does not match provenance for {filename}"
            )
        index_native = release.get("nativecode", [])
        if not isinstance(index_native, list) or not all(
            isinstance(value, str) for value in index_native
        ):
            raise SourceError(f"{package_name}: invalid index-v1 nativecode for {filename}")
        if tuple(sorted(index_native)) != tuple(sorted(native_codes)):
            raise SourceError(
                f"{package_name}: index-v1 nativecode={index_native} does not match "
                f"provenance nativeCodes={native_codes} for {filename}"
            )
        verified += 1

    print(f"Verified {verified} provenance APK(s) in F-Droid index-v1")


def verify_index_v2(provenance_path: Path, index_path: Path) -> None:
    manifest = load_provenance(provenance_path)
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SourceError(f"F-Droid index-v2 not found: {index_path}") from exc
    except json.JSONDecodeError as exc:
        raise SourceError(f"Invalid F-Droid index-v2 JSON in {index_path}: {exc}") from exc
    packages = index.get("packages") if isinstance(index, dict) else None
    if not isinstance(packages, dict):
        raise SourceError(f"Invalid packages map in {index_path}")

    verified = 0
    for record in manifest["packages"]:
        package_name = record.get("packageName")
        sha256 = record.get("sha256")
        filename = record.get("repoFilename")
        native_codes = record.get("nativeCodes")
        if not all(isinstance(value, str) and value for value in (package_name, sha256, filename)):
            raise SourceError(f"Incomplete package identity in {provenance_path}")
        if not isinstance(native_codes, list) or not all(
            isinstance(value, str) for value in native_codes
        ):
            raise SourceError(f"Invalid nativeCodes for {package_name} in {provenance_path}")

        package = packages.get(package_name)
        versions = package.get("versions") if isinstance(package, dict) else None
        if not isinstance(versions, dict):
            raise SourceError(f"{package_name}: package missing from {index_path}")
        version = versions.get(sha256.lower()) or versions.get(sha256.upper())
        if not isinstance(version, dict):
            raise SourceError(
                f"{package_name}: APK {sha256} ({filename}) missing from {index_path}"
            )
        file_entry = version.get("file")
        if not isinstance(file_entry, dict) or file_entry.get("name") != f"/{filename}":
            raise SourceError(
                f"{package_name}: index file entry does not match provenance for {filename}"
            )
        index_sha = file_entry.get("sha256")
        if not isinstance(index_sha, str) or index_sha.upper() != sha256.upper():
            raise SourceError(f"{package_name}: index SHA-256 mismatch for {filename}")
        version_manifest = version.get("manifest")
        if not isinstance(version_manifest, dict):
            raise SourceError(f"{package_name}: index manifest missing for {filename}")
        index_native = version_manifest.get("nativecode", [])
        if not isinstance(index_native, list) or not all(
            isinstance(value, str) for value in index_native
        ):
            raise SourceError(f"{package_name}: invalid index nativecode for {filename}")
        if tuple(sorted(index_native)) != tuple(sorted(native_codes)):
            raise SourceError(
                f"{package_name}: index nativecode={index_native} does not match "
                f"provenance nativeCodes={native_codes} for {filename}"
            )
        verified += 1

    print(f"Verified {verified} provenance APK(s) in F-Droid index-v2")


def toml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def toml_array(values: Iterable[str]) -> str:
    return "[" + ", ".join(toml_quote(value) for value in values) + "]"


def add_release_app(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    config = load_config(config_path)
    if not REPOSITORY_RE.fullmatch(args.repository):
        raise SourceError("repository must use OWNER/REPOSITORY form")
    if args.token_env and not ENV_NAME_RE.fullmatch(args.token_env):
        raise SourceError(f"invalid token environment variable: {args.token_env!r}")

    name = args.name or args.repository.replace("/", "-")
    if not SOURCE_NAME_RE.fullmatch(name):
        raise SourceError("app key may use only letters, digits, dot, underscore, or dash")
    if any(str(source["name"]) == name for source in config["source"]):
        raise SourceError(f"App key is already configured: {name}")

    candidate: dict[str, Any] = {
        "name": name,
        "repository": args.repository,
        "asset-patterns": args.pattern,
        "version-limit": args.version_limit,
        "include-prereleases": args.include_prereleases,
    }
    if args.token_env:
        candidate["token-env"] = args.token_env

    assets = matching_assets(
        candidate,
        max_repo_asset_size=config.get("max-repo-asset-size"),
        newest_release_only=True,
    )
    if not assets:
        raise SourceError("The newest eligible release has no matching APK assets")

    package_certificates: dict[str, set[str]] = {}
    identities: dict[tuple[str, str, tuple[str, ...]], str] = {}
    with tempfile.TemporaryDirectory(prefix="fdroid-add-app-") as temp_name:
        temp = Path(temp_name)
        for index, asset in enumerate(assets):
            path = temp / f"{index:04d}-{safe_filename_part(asset.asset_name)}"
            download_asset(asset, path)
            identity = inspect_apk(path)
            verify_github_digest(asset, identity.sha256)
            identity_key = (
                identity.package_name,
                identity.version_code,
                identity.native_codes,
            )
            previous_sha = identities.get(identity_key)
            if previous_sha and previous_sha != identity.sha256:
                raise SourceError(
                    "The selected assets contain conflicting APKs for "
                    f"{identity.package_name} versionCode {identity.version_code} "
                    f"nativeCodes={identity.native_codes}; narrow --pattern"
                )
            identities[identity_key] = identity.sha256
            package_certificates.setdefault(identity.package_name, set()).add(
                identity.certificate_sha256
            )

    if len(package_certificates) != 1:
        packages = ", ".join(sorted(package_certificates)) or "none"
        raise SourceError(
            "One [apps.*] entry represents one Android package; selected assets contain "
            f"{packages}. Narrow --pattern and add each app separately."
        )
    package_name, certificates = next(iter(package_certificates.items()))

    app_key = toml_quote(name)
    block = [
        "",
        f"[apps.{app_key}]",
        f"display-name = {toml_quote(name)}",
        f"package-name = {toml_quote(package_name)}",
        "",
        f"[apps.{app_key}.release]",
        f"repository = {toml_quote(args.repository)}",
        f"asset-patterns = {toml_array(args.pattern)}",
        f"version-limit = {args.version_limit}",
        f"include-prereleases = {'true' if args.include_prereleases else 'false'}",
        f"certificates = {toml_array(sorted(certificates))}",
    ]
    if args.token_env:
        block.append(f"token-env = {toml_quote(args.token_env)}")
    block.append("")

    original = config_path.read_text(encoding="utf-8")
    temporary = config_path.with_suffix(config_path.suffix + ".tmp")
    temporary.write_text(original.rstrip() + "\n" + "\n".join(block), encoding="utf-8")
    temporary.replace(config_path)

    print(f"Added {args.repository} as release app {name!r} to {config_path}")
    print("Pinned package identity:")
    for certificate in sorted(certificates):
        print(f"  {package_name} -> {certificate}")

def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    subcommands = root.add_subparsers(dest="command", required=True)

    sync = subcommands.add_parser("sync", help="download and verify all configured sources")
    sync.add_argument("--config", default="config.toml")
    sync.add_argument("--repo-dir", required=True)
    sync.add_argument("--provenance", required=True)
    sync.add_argument("--publication")

    check = subcommands.add_parser(
        "check", aliases=["probe"], help="check whether configured release assets changed"
    )
    check.add_argument("--config", default="config.toml")
    check.add_argument("--provenance", required=True)

    metadata = subcommands.add_parser(
        "metadata", help="write external package metadata from provenance"
    )
    metadata.add_argument("--config", default="config.toml")
    metadata.add_argument("--provenance", required=True)
    metadata.add_argument("--metadata-dir", required=True)

    verify = subcommands.add_parser(
        "verify-index", help="verify provenance APKs in F-Droid index-v1 and index-v2"
    )
    verify.add_argument("--provenance", required=True)
    verify.add_argument("--index-v1", required=True)
    verify.add_argument("--index-v2", required=True)

    verify_size = subcommands.add_parser(
        "verify-repo-size", help="verify repository APKs fit the configured Git blob limit"
    )
    verify_size.add_argument("--config", default="config.toml")
    verify_size.add_argument("--repo-dir", required=True)

    verify_tree = subcommands.add_parser(
        "verify-publish-size", help="verify every F-Droid branch file fits the Git blob limit"
    )
    verify_tree.add_argument("--config", default="config.toml")
    verify_tree.add_argument("--root", required=True)

    add = subcommands.add_parser("add", help="check and add an external GitHub Release app")
    add.add_argument("repository", help="GitHub repository in OWNER/REPOSITORY form")
    add.add_argument("--config", default="config.toml")
    add.add_argument("--name")
    add.add_argument("--pattern", action="append", default=[])
    add.add_argument("--version-limit", type=int, default=3)
    add.add_argument("--include-prereleases", action="store_true")
    add.add_argument("--token-env")
    return root


def main() -> int:
    args = parser().parse_args()
    try:
        if args.command in {"sync", "check", "probe", "add"}:
            require_command("gh")
        if args.command in {"sync", "add"}:
            require_command("aapt")
            require_command("apksigner")
        if getattr(args, "pattern", None) == []:
            args.pattern = ["*.apk"]
        if getattr(args, "version_limit", 1) < 1:
            raise SourceError("version-limit must be positive")
        if args.command == "sync":
            sync_sources(
                Path(args.config),
                Path(args.repo_dir),
                Path(args.provenance),
                Path(args.publication) if args.publication else None,
            )
        elif args.command in {"check", "probe"}:
            probe_sources(Path(args.config), Path(args.provenance))
        elif args.command == "metadata":
            write_source_metadata(
                Path(args.config), Path(args.provenance), Path(args.metadata_dir)
            )
        elif args.command == "verify-index":
            verify_index_v1(Path(args.provenance), Path(args.index_v1))
            verify_index_v2(Path(args.provenance), Path(args.index_v2))
        elif args.command == "verify-repo-size":
            verify_repo_size(Path(args.config), Path(args.repo_dir))
        elif args.command == "verify-publish-size":
            verify_publish_tree_size(Path(args.config), Path(args.root))
        else:
            add_release_app(args)
        return 0
    except (OSError, SourceError, subprocess.SubprocessError, ValueError) as exc:
        eprint(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
