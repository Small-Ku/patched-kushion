#!/usr/bin/env python3
"""Fail closed when a patched APK is missing its planned Knit launcher identity."""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from knit_artwork import RESOURCE_PATHS
from app_catalog import read_toml

TARGETS = {
    "KnitTube": ("de.kwoo.shion.youtube", "KnitTube"),
    "KnitMusic": ("de.kwoo.shion.music", "KnitMusic"),
    "KnitPhotos": ("de.kwoo.shion.photos", "KnitPhotos"),
    "Knitstagram": ("de.kwoo.shion.instagram", "Knitstagram"),
    "Knittenger": ("de.kwoo.shion.messenger", "Knittenger"),
}
ANDROID = "android"


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["Node"] = field(default_factory=list)


def run(*command: str) -> str:
    process = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if process.returncode:
        raise SystemExit(process.stderr.strip() or f"command failed: {command[0]}")
    return process.stdout


def xmltree(text: str) -> Node:
    root = Node("root")
    stack: list[tuple[int, Node]] = [(-1, root)]
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        content = line.strip()
        if content.startswith("E: "):
            tag = content[3:].split(" ", 1)[0].split("(", 1)[0]
            while stack[-1][0] >= indent:
                stack.pop()
            node = Node(tag)
            stack[-1][1].children.append(node)
            stack.append((indent, node))
        elif content.startswith("A: ") and len(stack) > 1:
            match = re.match(r"A: (?:android:)?([\w-]+)(?:\([^)]*\))?=(.*)", content)
            if not match:
                continue
            key, value = match.groups()
            quoted = re.match(r'"(.*?)"', value)
            resource = re.match(r"@(0x[0-9a-fA-F]+)", value)
            if quoted:
                stack[-1][1].attrs[key] = quoted.group(1)
            elif resource:
                stack[-1][1].attrs[key] = "@" + resource.group(1).lower()
            else:
                stack[-1][1].attrs[key] = value.strip()
    return root


def find_app(root: Node) -> Node:
    manifest = next((node for node in root.children if node.tag == "manifest"), None)
    if manifest is None:
        raise SystemExit("APK manifest has no <manifest>")
    app = next((node for node in manifest.children if node.tag == "application"), None)
    if app is None:
        raise SystemExit("APK manifest has no <application>")
    return app


def validate_microg8_identity(root: Node, app: Node, expected_package: str, upstream: str) -> None:
    """Check the final APK's service contract, not just its launcher package."""
    vendor = "app.morphe.android.gms"
    metadata = {}
    for node in app.children:
        if node.tag == "meta-data" and node.attrs.get("name", "").startswith(vendor + ".SPOOFED_PACKAGE_"):
            key = node.attrs["name"]
            if key in metadata:
                raise SystemExit("Ambiguous Morphe MicroG 8 metadata")
            metadata[key] = node.attrs.get("value", "")
    if metadata.get(vendor + ".SPOOFED_PACKAGE_NAME") != upstream:
        raise SystemExit("Morphe MicroG 8 original package is missing or wrong")
    if not re.fullmatch(r"[0-9a-f]{40}", metadata.get(vendor + ".SPOOFED_PACKAGE_SIGNATURE", "")):
        raise SystemExit("Morphe MicroG 8 original certificate metadata is missing or malformed")
    manifest = next(node for node in root.children if node.tag == "manifest")
    if not any(
        entry.tag == "package" and entry.attrs.get("name") == vendor
        for child in manifest.children if child.tag == "queries" for entry in child.children
    ):
        raise SystemExit("Morphe MicroG 8 package visibility is missing")
    pending = [manifest]
    while pending:
        node = pending.pop()
        if any("app.morphe." + expected_package in value for value in node.attrs.values()):
            raise SystemExit("Intermediate Knit package remains in the final APK manifest")
        pending.extend(node.children)


def validate_original_certificate(app: Node, pins: list[str]) -> None:
    """Validate the certificate consumed by Piko, not the APK signing block."""
    values = [node.attrs.get("value", "") for node in app.children
              if node.tag == "meta-data" and node.attrs.get("name") == "app.morphe.ORIGINAL_SIGNATURE"]
    if len(values) != 1 or not values[0]:
        raise SystemExit("Knitstagram original certificate metadata is missing or ambiguous")
    try:
        fingerprint = hashlib.sha256(base64.b64decode(values[0], validate=True)).hexdigest()
    except (ValueError, binascii.Error):
        raise SystemExit("Knitstagram original certificate metadata is malformed") from None
    if fingerprint not in {pin.lower() for pin in pins}:
        raise SystemExit("Knitstagram original certificate does not match an upstream signer pin")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apk", required=True, type=Path)
    parser.add_argument("--target", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--mode", choices=("apk", "module"), default="apk")
    parser.add_argument("--aapt", required=True)
    parser.add_argument("--aapt2", required=True)
    args = parser.parse_args()

    if args.target not in TARGETS:
        raise SystemExit(f"Knit branding is not configured for target {args.target}")
    expected_package, expected_name = TARGETS[args.target]
    if args.mode == "module":
        config = read_toml(Path(__file__).resolve().parents[1] / "config.toml")
        expected_package = config["apps"][args.target]["upstream-package"]
    if args.package != expected_package:
        raise SystemExit(f"{args.target} expects package {expected_package}, got {args.package}")
    if not args.apk.is_file():
        raise SystemExit(f"APK does not exist: {args.apk}")

    resources = run(args.aapt2, "dump", "resources", str(args.apk))
    manifest_text = run(args.aapt, "dump", "xmltree", str(args.apk), "AndroidManifest.xml")
    package_match = re.search(r'\bpackage="([^"]+)"', manifest_text)
    if package_match is None or package_match.group(1) != expected_package:
        actual = package_match.group(1) if package_match else "missing"
        raise SystemExit(f"APK package mismatch: expected {expected_package}, got {actual}")

    icon_id_match = re.search(r"resource (0x[0-9a-fA-F]+) mipmap/knit_launcher\b", resources)
    if icon_id_match is None:
        raise SystemExit("Knit mipmap/knit_launcher resource is missing from the resource table")
    icon_id = "@" + icon_id_match.group(1).lower()
    required_resources = (
        "drawable/knit_launcher_background",
        "drawable/knit_launcher_foreground",
        "drawable/knit_launcher_monochrome",
        *("res/"+path for path in RESOURCE_PATHS),
    )
    missing = [name for name in required_resources if name not in resources]
    if missing:
        raise SystemExit("Knit launcher resources are missing: " + ", ".join(missing))

    root = xmltree(manifest_text)
    app = find_app(root)
    if args.mode == "apk" and args.target in {"KnitTube", "KnitMusic"}:
        config = read_toml(Path(__file__).resolve().parents[1] / "config.toml")
        validate_microg8_identity(root, app, expected_package, config["apps"][args.target]["upstream-package"])
    if args.target == "Knitstagram":
        config = read_toml(Path(__file__).resolve().parents[1] / "config.toml")
        upstream = config["apps"][args.target]["upstream-package"]
        validate_original_certificate(app, config["upstream-signatures"][upstream])
    if app.attrs.get("label") != expected_name:
        raise SystemExit(f"application label mismatch: expected {expected_name}")
    if app.attrs.get("icon") != icon_id or app.attrs.get("roundIcon") != icon_id:
        raise SystemExit("application icon and roundIcon must reference mipmap/knit_launcher")

    launchers: list[Node] = []
    for component in app.children:
        if component.tag not in {"activity", "activity-alias"}:
            continue
        actions = {child.attrs.get("name") for intent in component.children if intent.tag == "intent-filter"
                   for child in intent.children if child.tag == "action"}
        categories = {child.attrs.get("name") for intent in component.children if intent.tag == "intent-filter"
                      for child in intent.children if child.tag == "category"}
        if "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in categories:
            launchers.append(component)
    if not launchers:
        raise SystemExit("APK manifest has no MAIN/LAUNCHER activity or alias")
    for component in launchers:
        if component.attrs.get("label") != expected_name:
            raise SystemExit("a MAIN/LAUNCHER component has no Knit launcher label")
        if component.attrs.get("icon") != icon_id:
            raise SystemExit("a MAIN/LAUNCHER component does not reference mipmap/knit_launcher")
    print(f"Knit launcher verified: {expected_name}; {len(launchers)} launcher components; {icon_id}")


if __name__ == "__main__":
    main()
