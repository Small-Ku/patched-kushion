#!/usr/bin/env python3
"""Parse APKPure's history API and select exact-version ABI payloads.

The public history response contains one row per downloadable variant.  Treat
its architecture metadata as a selection hint only; downstream byte-level APK
and split validation remains authoritative.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit
from typing import Any

ARCH_ALIASES = {
    "arm-v7a": "armeabi-v7a",
    "arm64-v8a": "arm64-v8a",
    "x86": "x86",
    "x86_64": "x86_64",
}
UNIVERSAL_MARKERS = {"universal", "unlimited", "noarch"}
SPLIT_TYPES = {"xapk", "apks", "apkm"}


def load(path: str) -> dict[str, Any]:
    if path == "-":
        value = json.load(sys.stdin)
    else:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise SystemExit("APKPure history response must be an object")
    return value


def rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.get("version_list")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def versions(data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for row in rows(data):
        value = str(row.get("version_name") or "").strip().lstrip("v")
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def native_codes(row: dict[str, Any]) -> list[str]:
    raw = row.get("native_code")
    if isinstance(raw, list):
        values = raw
    elif isinstance(raw, str):
        values = raw.replace("+", ",").replace(";", ",").split(",")
    else:
        values = []
    return [str(value).strip().lower() for value in values if str(value).strip()]


def asset(row: dict[str, Any]) -> tuple[str, str]:
    raw = row.get("asset")
    if not isinstance(raw, dict):
        return "", ""
    kind = str(raw.get("type") or "").strip().lower()
    url = str(raw.get("url") or "").strip()
    return kind, url


def abi_coverage(data: dict[str, Any]) -> dict[str, list[str]]:
    """Positive concrete-ABI hints only, never a proof of availability."""
    coverage: dict[str, set[str]] = {}
    for row in rows(data):
        version = str(row.get("version_name") or "").strip().lstrip("v")
        kind, url = asset(row)
        if not version or not url:
            continue
        codes = set(native_codes(row))
        if kind not in SPLIT_TYPES and not (kind == "apk" and len(codes) == 1):
            continue
        matched = {arch for arch, code in ARCH_ALIASES.items() if code in codes}
        if matched:
            coverage.setdefault(version, set()).update(matched)
    return {version: sorted(arches) for version, arches in coverage.items()}


def complete_abi_versions(data: dict[str, Any]) -> list[str]:
    """Versions whose advertised rows have explicit, interpretable ABI metadata.

    This is completeness of the history response, not proof that another
    transport or provider cannot supply a different payload.
    """
    known: set[str] = set()
    uncertain: set[str] = set()
    concrete = set(ARCH_ALIASES.values())
    for row in rows(data):
        version = str(row.get("version_name") or "").strip().lstrip("v")
        if not version:
            continue
        kind, url = asset(row)
        codes = set(native_codes(row))
        if url and (kind == "apk" or kind in SPLIT_TYPES) and codes and codes <= concrete:
            known.add(version)
        else:
            uncertain.add(version)
    return sorted(known - uncertain)


def score(row: dict[str, Any], requested_arch: str) -> tuple[int, int, str] | None:
    kind, url = asset(row)
    if not kind or not url:
        return None
    codes = native_codes(row)
    code_set = set(codes)
    split = kind in SPLIT_TYPES

    if requested_arch == "universal":
        if code_set & UNIVERSAL_MARKERS or not codes:
            arch_score = 1000
        elif split and len(code_set - UNIVERSAL_MARKERS) >= 2:
            arch_score = 800 + len(code_set)
        elif kind == "apk" and len(code_set - UNIVERSAL_MARKERS) >= 2:
            arch_score = 700 + len(code_set)
        else:
            return None
    else:
        wanted = ARCH_ALIASES.get(requested_arch, requested_arch).lower()
        # An explicitly multi-ABI standalone APK cannot supply a concrete
        # build branch. Keep ambiguous metadata eligible for byte validation.
        if kind == "apk" and len(code_set & set(ARCH_ALIASES.values())) >= 2:
            return None
        if wanted in code_set:
            arch_score = 1200 if len(code_set) == 1 else 1100 - len(code_set)
        elif code_set & UNIVERSAL_MARKERS or not codes:
            # A universal split container can still be partitioned downstream.
            # A standalone APK is accepted only as a lower-priority candidate;
            # byte-level native-lib inspection will reject a false claim.
            arch_score = 850 if split else 500
        else:
            return None

    format_score = 100 if split else 0
    try:
        version_code = int(row.get("version_code") or 0)
    except (TypeError, ValueError):
        version_code = 0
    return arch_score + format_score, version_code, url


def select(
    data: dict[str, Any],
    version: str,
    arch: str,
    version_code: int | None = None,
    exclude_version_code: int | None = None,
) -> dict[str, Any] | None:
    wanted_version = version.strip().lstrip("v")
    candidates: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
    for row in rows(data):
        value = str(row.get("version_name") or "").strip().lstrip("v")
        if (value != wanted_version
                or (version_code is not None and str(row.get("version_code")) != str(version_code))
                or (exclude_version_code is not None
                    and str(row.get("version_code")) == str(exclude_version_code))):
            continue
        candidate_score = score(row, arch)
        if candidate_score is not None:
            candidates.append((candidate_score, row))
    if not candidates:
        return None
    # Highest architecture/format score, then newest versionCode; URL provides
    # deterministic tie-breaking for malformed duplicate API rows.
    _, chosen = max(candidates, key=lambda pair: pair[0])
    kind, url = asset(chosen)
    return {
        "packageName": str(chosen.get("package_name") or ""),
        "version": wanted_version,
        "versionCode": chosen.get("version_code"),
        "architectures": native_codes(chosen),
        "format": kind.upper(),
        "url": url,
    }


class WebVariantParser(HTMLParser):
    """Read exact-version APKPure web rows, not the page's default download."""

    def __init__(self, package: str, version: str):
        super().__init__(convert_charrefs=True)
        self.package = package
        self.version = version.lstrip("v")
        self.depth = 0
        self.links: list[dict[str, str]] = []
        self.arches: list[str] = []
        self.field = ""
        self.label = ""
        self.value = ""
        self.variants: list[dict[str, Any]] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif "apk" in classes and attrs.get("data-dt-app") == self.package:
                self.depth = 1
                self.links, self.arches = [], []
        if not self.depth:
            return
        if tag == "a" and "download-btn" in classes:
            self.links.append(attrs)
        elif tag == "p":
            self.label, self.value = "", ""
        elif tag == "span" and "label" in classes:
            self.field = "label"
        elif tag == "span" and "value" in classes:
            self.field = "value"

    def handle_data(self, data):
        if self.depth and self.field == "label":
            self.label += data
        elif self.depth and self.field == "value":
            self.value += data

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == "span":
            self.field = ""
        elif tag == "p" and self.label.strip() == "Architecture":
            self.arches.append(self.value.strip())
        elif tag == "div":
            self.depth -= 1
            if self.depth == 0:
                self.finish_variant()

    def finish_variant(self):
        if len(self.links) != 1 or len(self.arches) != 1 or not self.arches[0]:
            return
        link = self.links[0]
        url = link.get("href") or ""
        try:
            parsed = urlsplit(url)
        except ValueError:
            return
        path = parsed.path.split("/")
        code = link.get("data-dt-version_code") or ""
        if (link.get("data-dt-version") != self.version or not code.isdecimal()
                or parsed.scheme != "https" or parsed.netloc not in {"d.apkpure.net", "d.apkpure.com"}
                or len(path) != 4 or path[1] != "b" or path[3] != self.package
                or path[2].lower() not in SPLIT_TYPES | {"apk"}
                or parse_qs(parsed.query).get("versionCode") != [code]):
            return
        self.variants.append({
            "package_name": self.package,
            "version_name": self.version,
            "version_code": int(code),
            "native_code": self.arches[0],
            "asset": {"type": path[2], "url": url},
        })


def select_web(
    raw: str,
    package: str,
    version: str,
    arch: str,
    version_code: int | None = None,
    exclude_version_code: int | None = None,
) -> dict[str, Any] | None:
    parser = WebVariantParser(package, version)
    parser.feed(raw)
    return select(
        {"version_list": parser.variants}, version, arch,
        version_code, exclude_version_code,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)
    vp = sub.add_parser("versions")
    vp.add_argument("--json", required=True)
    cp = sub.add_parser("abi-coverage")
    cp.add_argument("--json", required=True)
    sp = sub.add_parser("select")
    sp.add_argument("--json", required=True)
    sp.add_argument("--version", required=True)
    sp.add_argument("--arch", required=True)
    sp.add_argument("--version-code", type=int)
    sp.add_argument("--exclude-version-code", type=int)
    wp = sub.add_parser("select-web")
    wp.add_argument("--html", required=True)
    wp.add_argument("--package", required=True)
    wp.add_argument("--version", required=True)
    wp.add_argument("--arch", required=True)
    wp.add_argument("--version-code", type=int)
    wp.add_argument("--exclude-version-code", type=int)
    ns = ap.parse_args()
    if ns.command == "select-web":
        raw = sys.stdin.read() if ns.html == "-" else Path(ns.html).read_text(encoding="utf-8")
        chosen = select_web(
            raw, ns.package, ns.version, ns.arch,
            ns.version_code, ns.exclude_version_code,
        )
        if chosen is None:
            return 1
        print(json.dumps(chosen, separators=(",", ":")))
        return 0
    data = load(ns.json)
    if ns.command == "versions":
        for value in versions(data):
            print(value)
        return 0
    if ns.command == "abi-coverage":
        print(json.dumps({"coverage": abi_coverage(data), "completeVersions": complete_abi_versions(data)}, separators=(",", ":")))
        return 0
    chosen = select(
        data, ns.version, ns.arch,
        ns.version_code, ns.exclude_version_code,
    )
    if chosen is None:
        return 1
    print(json.dumps(chosen, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
