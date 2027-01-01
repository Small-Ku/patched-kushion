#!/usr/bin/env python3
"""Fail closed when a patched APK is missing its planned Knit launcher identity."""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import re
import subprocess
import struct
import zipfile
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


# Piko v3.12.0's InstagramSignature provides the original and rotated
# certificates directly to its injected signer reader; it no longer reads
# app.morphe.ORIGINAL_SIGNATURE from the manifest. These are runtime payload
# fingerprints, not extra trust anchors for acquiring an upstream APK.
# https://github.com/crimera/piko/blob/v3.12.0/extensions/instagram/src/main/java/app/morphe/extension/instagram/utils/InstagramSignature.java
PIKO_SIGNER_CLASS = b"Lapp/morphe/extension/instagram/utils/InstagramSignature;"
PIKO_SIGNER_CERTIFICATES = {
    b"ORIGINAL_CERTIFICATE": "5f3e50f435583c9ae626302a71f7340044087a7e2c60adacfc254205a993e305",
    b"ROTATED_CERTIFICATE": "3a10c50c18ba937506c2875e9047be74f8fd8b86fae2ff9feaa50a81fcb4c014",
}


def dex_signer_fields(data: bytes) -> list[dict[bytes, bytes]]:
    """Read the exact static String fields of Piko's signer class from one DEX.

    DEX encoded_array_item values follow class_data's ordered static fields.
    Check ownership and field types, rather than matching certificate strings
    anywhere in the APK. Only the contract's two String fields are accepted.
    """
    if PIKO_SIGNER_CLASS not in data:
        return []
    if (len(data) < 112 or not re.fullmatch(rb"dex\n0[0-9]{2}\x00", data[:8])
            or struct.unpack_from("<III", data, 32) != (len(data), 112, 0x12345678)):
        raise ValueError("unsupported DEX header")

    def table(offset: int, stride: int) -> tuple[int, int]:
        count, start = struct.unpack_from("<II", data, offset)
        if count and (start < 112 or start + count * stride > len(data)):
            raise ValueError("DEX table outside file")
        return count, start

    strings, string_off = table(56, 4)
    types, type_off = table(64, 4)
    fields, field_off = table(80, 8)
    classes, class_off = table(96, 32)

    def leb(offset: int) -> tuple[int, int]:
        result = 0
        for shift in range(0, 35, 7):
            value = data[offset]
            offset += 1
            result |= (value & 127) << shift
            if value < 128:
                if result > 0xffffffff:
                    raise ValueError("invalid DEX ULEB128")
                return result, offset
        raise ValueError("invalid DEX ULEB128")

    def string(index: int) -> bytes:
        if index >= strings:
            raise ValueError("DEX string index out of range")
        offset, = struct.unpack_from("<I", data, string_off + 4 * index)
        if not 112 <= offset < len(data):
            raise ValueError("DEX string outside file")
        _, start = leb(offset)
        return data[start:data.index(0, start)]

    def descriptor(index: int) -> bytes:
        if index >= types:
            raise ValueError("DEX type index out of range")
        name, = struct.unpack_from("<I", data, type_off + 4 * index)
        return string(name)

    found = []
    for i in range(classes):
        klass, _, _, _, _, _, class_data, static_values = struct.unpack_from("<8I", data, class_off + 32 * i)
        if descriptor(klass) != PIKO_SIGNER_CLASS:
            continue
        if not 112 <= class_data < len(data) or not 112 <= static_values < len(data):
            raise ValueError("missing signer class data")
        count, offset = leb(class_data)
        for _ in range(3):
            _, offset = leb(offset)
        value_count, value_offset = leb(static_values)
        if count != len(PIKO_SIGNER_CERTIFICATES) or value_count != count:
            raise ValueError("unexpected signer field count")
        field_index = 0
        certs = {}
        for _ in range(count):
            delta, offset = leb(offset)
            field_index += delta
            flags, offset = leb(offset)
            if field_index >= fields or flags & 0x18 != 0x18:
                raise ValueError("invalid signer static field")
            owner, kind, name_index = struct.unpack_from("<HHI", data, field_off + 8 * field_index)
            name = string(name_index)
            if owner != klass or descriptor(kind) != b"Ljava/lang/String;" or name in certs:
                raise ValueError("unexpected signer field identity")
            value = data[value_offset]
            value_offset += 1
            width = (value >> 5) + 1
            if value & 31 != 0x17 or width > 4 or value_offset + width > len(data):
                raise ValueError("signer value is not a DEX String")
            index = int.from_bytes(data[value_offset:value_offset + width], "little")
            value_offset += width
            certs[name] = string(index)
        found.append(certs)
    return found


def validate_original_signers(apk: Path, pins: list[str]) -> None:
    """Validate Piko's embedded runtime certificate pair independently of APK signing."""
    try:
        with zipfile.ZipFile(apk) as archive:
            dexes = [entry for entry in archive.infolist()
                     if re.fullmatch(r"classes(?:[2-9]|[1-9][0-9]+)?\.dex", entry.filename)]
            if len({entry.filename for entry in dexes}) != len(dexes):
                raise ValueError("duplicate DEX entry")
            classes = [fields for entry in dexes for fields in dex_signer_fields(archive.read(entry))]
        if len(classes) != 1 or classes[0].keys() != PIKO_SIGNER_CERTIFICATES.keys():
            raise ValueError("signer class or certificate fields missing or ambiguous")
        actual = {name: hashlib.sha256(base64.b64decode(value, validate=True)).hexdigest()
                  for name, value in classes[0].items()}
        if actual != PIKO_SIGNER_CERTIFICATES:
            raise ValueError("Piko embedded certificate fingerprints do not match")
        if actual[b"ORIGINAL_CERTIFICATE"] not in {pin.lower() for pin in pins}:
            raise ValueError("original certificate does not match an upstream signer pin")
    except (OSError, ValueError, IndexError, struct.error, binascii.Error, zipfile.BadZipFile) as error:
        raise SystemExit(f"Knitstagram original signer validation failed: {error}") from None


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
        validate_original_signers(args.apk, config["upstream-signatures"][upstream])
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
