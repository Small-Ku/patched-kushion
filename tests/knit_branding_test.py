from __future__ import annotations

import contextlib
import base64
import hashlib
import io
import sys
import tomllib
import tempfile
import json
import struct
import zipfile
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

sys.path.insert(0, str(ROOT / "scripts"))
from knit_artwork import RESOURCE_PATHS
import prepare_knit_artwork as artwork_build
from prepare_knit_artwork import verify_sources, artwork_source_digest, cache_key

RESOURCE_OUTPUT = "\n".join([
    "resource 0x7f110032 mipmap/knit_launcher",
    "resource 0x7f110033 drawable/knit_launcher_background",
    "resource 0x7f110034 drawable/knit_launcher_foreground",
    "resource 0x7f110035 drawable/knit_launcher_monochrome",
    *("      (file) res/"+path for path in RESOURCE_PATHS),
])



def manifest_output(package: str, name: str, icon: str = "@0x7f110032") -> str:
    return f"""\
N: android=http://schemas.android.com/apk/res/android
  E: manifest (line=1)
    A: package="{package}" (Raw: "{package}")
    E: queries (line=2)
      E: package (line=3)
        A: android:name(0x01010003)="app.morphe.android.gms" (Raw: "app.morphe.android.gms")
    E: application (line=2)
      A: android:label(0x01010001)="{name}" (Raw: "{name}")
      A: android:icon(0x01010002)={icon}
      A: android:roundIcon(0x0101052c)={icon}
      E: meta-data (line=3)
        A: android:name(0x01010003)="app.morphe.android.gms.SPOOFED_PACKAGE_NAME" (Raw: "app.morphe.android.gms.SPOOFED_PACKAGE_NAME")
        A: android:value(0x01010024)="{upstream_for_package(package)}" (Raw: "{upstream_for_package(package)}")
      E: meta-data (line=4)
        A: android:name(0x01010003)="app.morphe.android.gms.SPOOFED_PACKAGE_SIGNATURE" (Raw: "app.morphe.android.gms.SPOOFED_PACKAGE_SIGNATURE")
        A: android:value(0x01010024)="{'a' * 40}" (Raw: "{'a' * 40}")
      E: activity (line=3)
        A: android:label(0x01010001)="{name}" (Raw: "{name}")
        A: android:icon(0x01010002)={icon}
        E: intent-filter (line=4)
          E: action (line=5)
            A: android:name(0x01010003)="android.intent.action.MAIN" (Raw: "android.intent.action.MAIN")
          E: category (line=6)
            A: android:name(0x01010003)="android.intent.category.LAUNCHER" (Raw: "android.intent.category.LAUNCHER")
"""


def upstream_for_package(package: str) -> str:
    for section in tomllib.loads((ROOT / "config.toml").read_text())["apps"].values():
        if section.get("package-name") == package:
            return section["upstream-package"]
    return package


def signer_fixture() -> bytes:
    """Small DEX table fixture for the two static String certificate fields."""
    strings = [
        b"Lapp/morphe/extension/instagram/utils/InstagramSignature;",
        b"Ljava/lang/String;", b"ORIGINAL_CERTIFICATE", b"ROTATED_CERTIFICATE",
        base64.b64encode(b"fixture original"), base64.b64encode(b"fixture rotated"),
    ]
    def leb(n):
        result = bytearray()
        while n >= 128:
            result.append((n & 127) | 128)
            n >>= 7
        return bytes(result + bytes([n]))
    data = bytearray(112)
    data[:8] = b"dex\n038\x00"
    string_off = len(data)
    data.extend(bytes(4 * len(strings)))
    type_off = len(data)
    data.extend(struct.pack("<2I", 0, 1))
    field_off = len(data)
    data.extend(struct.pack("<HHIHHI", 0, 1, 2, 0, 1, 3))
    class_off = len(data)
    data.extend(bytes(32))
    class_data = len(data)
    # two static fields, no instance fields/methods; field indices 0 and 1.
    data.extend(bytes([2, 0, 0, 0, 0, 0x1a, 1, 0x1a]))
    static_values = len(data)
    # encoded_array: two VALUE_STRING items, each a one-byte string index.
    data.extend(bytes([2, 0x17, 4, 0x17, 5]))
    for i, value in enumerate(strings):
        struct.pack_into("<I", data, string_off + 4 * i, len(data))
        data.extend(leb(len(value)) + value + b"\x00")
    struct.pack_into("<III", data, 32, len(data), 112, 0x12345678)
    struct.pack_into("<II", data, 56, len(strings), string_off)
    struct.pack_into("<II", data, 64, 2, type_off)
    struct.pack_into("<II", data, 80, 2, field_off)
    struct.pack_into("<II", data, 96, 1, class_off)
    struct.pack_into("<8I", data, class_off, 0, 17, 0xffffffff, 0, 0xffffffff, 0, class_data, static_values)
    return bytes(data)


def write_fixture_apk(path: Path, *dexes: bytes) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for i, dex in enumerate(dexes, 1):
            archive.writestr("classes.dex" if i == 1 else f"classes{i}.dex", dex)


def test_signers(validator) -> dict[bytes, str]:
    expected = {
        b"ORIGINAL_CERTIFICATE": hashlib.sha256(b"fixture original").hexdigest(),
        b"ROTATED_CERTIFICATE": hashlib.sha256(b"fixture rotated").hexdigest(),
    }
    original = signer_fixture()
    with tempfile.TemporaryDirectory() as d, patch.object(validator, "PIKO_SIGNER_CERTIFICATES", expected):
        apk = Path(d) / "test.apk"
        pin = expected[b"ORIGINAL_CERTIFICATE"]
        write_fixture_apk(apk, original)
        validator.validate_original_signers(apk, [pin])
        # Fail closed for missing, duplicate, misplaced, altered or unpinned runtime signer data.
        cases = [
            ((), [pin]),
            ((original, original), [pin]),
            ((original.replace(b"InstagramSignature;", b"UnrelatedSignature;"),), [pin]),
            ((original.replace(base64.b64encode(b"fixture rotated"), base64.b64encode(b"fixture corrupt")),), [pin]),
            ((original.replace(b"ROTATED_CERTIFICATE", b"UNKNOWN_CERTIFICATE"),), [pin]),
            ((original,), []),
            ((original,), [expected[b"ROTATED_CERTIFICATE"]]),
            ((original[:120] + validator.PIKO_SIGNER_CLASS,), [pin]),
        ]
        for dexes, pins in cases:
            write_fixture_apk(apk, *dexes)
            try:
                validator.validate_original_signers(apk, pins)
            except SystemExit as error:
                assert "original signer validation failed" in str(error)
            else:
                raise AssertionError("invalid signer fixture accepted")
    return expected


def main() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    verify_sources()
    assert cache_key().endswith(artwork_source_digest())
    # Source identity changes on actual source edits, not generated bytes.
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        src = root / "recipe.toml"
        src.write_text("shape = 1")
        with patch.object(artwork_build, "ROOT", root), patch.object(artwork_build, "source_files", return_value=(src,)):
            one = artwork_source_digest()
            (root / "generated.png").write_bytes(b"cache output")
            assert artwork_source_digest() == one
            src.write_text("shape = 2")
            assert artwork_source_digest() != one
        # Cache manifests must reject the wrong source key and modified files.
        entry = root / "entry"
        for app in artwork_build.APPS:
            for rel in RESOURCE_PATHS:
                f = entry / "resources/knit" / app / "res" / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"fixture")
        (entry / "manifest.json").write_text(json.dumps({
            "schemaVersion": artwork_build.SCHEMA, "key": "fixture-key",
            "files": artwork_build.resource_manifest(entry),
        }))
        with patch.object(artwork_build, "validate_artwork") as validator:
            artwork_build.verify_cache(entry, "fixture-key")
            assert validator.call_count == 5
            for key in ("other-key",):
                try:
                    artwork_build.verify_cache(entry, key)
                except AssertionError:
                    pass
                else:
                    raise AssertionError("Wrong cache key accepted")
            (entry / "resources/knit/tube/res" / RESOURCE_PATHS[0]).write_bytes(b"modified")
            try:
                artwork_build.verify_cache(entry, "fixture-key")
            except AssertionError:
                pass
            else:
                raise AssertionError("Tampered artwork accepted")
    import kushion_patches
    import validate_knit_branding

    config = tomllib.loads((ROOT / "config.toml").read_text())["apps"]
    artwork = {"KnitTube": "tube", "KnitMusic": "music", "KnitPhotos": "photos",
               "Knitstagram": "instagram", "Knittenger": "messenger"}
    for target, (package, name) in kushion_patches.KNIT_TARGETS.items():
        assert config[target]["package-name"] == package
        assert config[target]["display-name"] == name
        assert kushion_patches.planned_bundle(target, "apk", package, None)["kind"] == "in-repo"
        assert kushion_patches.planned_bundle(target, "module", package, None)["kind"] == "in-repo"
        recipe = tomllib.loads((ROOT / "branding/knit/recipes" / (artwork[target]+".toml")).read_text())
        assert recipe["name"] == name

    original_run = validate_knit_branding.run
    original_read_toml = validate_knit_branding.read_toml
    mock_config = tomllib.loads((ROOT / "config.toml").read_text())
    expected_signers = test_signers(validate_knit_branding)
    original_signers = validate_knit_branding.PIKO_SIGNER_CERTIFICATES
    validate_knit_branding.PIKO_SIGNER_CERTIFICATES = expected_signers
    mock_config["upstream-signatures"]["com.instagram.android"] = [expected_signers[b"ORIGINAL_CERTIFICATE"]]
    validate_knit_branding.read_toml = lambda _: mock_config
    # Exercise the service contract independently from the launcher-label
    # checks. Each invalid fixture keeps the expected launcher identity.
    music_package = kushion_patches.KNIT_TARGETS["KnitMusic"][0]
    music_upstream = config["KnitMusic"]["upstream-package"]
    valid_manifest = manifest_output(music_package, "KnitMusic")
    for bad_manifest, reason in [
        (valid_manifest.replace("SPOOFED_PACKAGE_NAME", "MISSING_PACKAGE_NAME"), "original package is missing or wrong"),
        (valid_manifest.replace(music_upstream, "com.example.wrong"), "original package is missing or wrong"),
        (valid_manifest.replace("app.morphe.android.gms.SPOOFED_PACKAGE_SIGNATURE", "app.morphe.android.gms.OTHER"), "original certificate metadata is missing or malformed"),
        (valid_manifest.replace(
            'A: android:name(0x01010003)="app.morphe.android.gms" (Raw: "app.morphe.android.gms")',
            'A: android:name(0x01010003)="com.example.gms" (Raw: "com.example.gms")',
        ), "package visibility is missing"),
        (valid_manifest.replace(
            f'A: package="{music_package}" (Raw: "{music_package}")',
            f'A: package="app.morphe.{music_package}" (Raw: "app.morphe.{music_package}")',
        ), "Intermediate Knit package remains"),
    ]:
        root = validate_knit_branding.xmltree(bad_manifest)
        try:
            validate_knit_branding.validate_microg8_identity(
                root, validate_knit_branding.find_app(root), music_package, music_upstream
            )
        except SystemExit as exc:
            assert reason in str(exc), str(exc)
        else:
            raise AssertionError(f"invalid MicroG 8 manifest accepted: {reason}")
    output = io.StringIO()
    try:
        for target, (package, name) in kushion_patches.KNIT_TARGETS.items():
            validate_knit_branding.run = lambda *command, p=package, n=name: (
                RESOURCE_OUTPUT if "resources" in command else manifest_output(p, n)
            )
            sys.argv = ["validate_knit_branding.py", "--apk", str(ROOT / "tests/fixture.apk"),
                        "--target", target, "--package", package, "--aapt", "aapt", "--aapt2", "aapt2"]
            # The validator checks that the artifact path exists before it calls aapt.
            fixture = ROOT / "tests/fixture.apk"
            write_fixture_apk(fixture, signer_fixture())
            with contextlib.redirect_stdout(output):
                validate_knit_branding.main()
            upstream = config[target]["upstream-package"]
            validate_knit_branding.run = lambda *command, p=upstream, n=name: (
                RESOURCE_OUTPUT if "resources" in command else manifest_output(p, n)
            )
            sys.argv = ["validate_knit_branding.py", "--apk", str(fixture), "--target", target,
                        "--mode", "module", "--package", upstream, "--aapt", "aapt", "--aapt2", "aapt2"]
            with contextlib.redirect_stdout(output):
                validate_knit_branding.main()
            validate_knit_branding.run = lambda *command, p=package, n=name: (
                RESOURCE_OUTPUT if "resources" in command else manifest_output(p, n)
            )
            try:
                validate_knit_branding.main()
            except SystemExit as exc:
                assert "APK package mismatch" in str(exc)
            else:
                raise AssertionError("module validator accepted distribution package")

        validate_knit_branding.run = lambda *command: (
            RESOURCE_OUTPUT if "resources" in command
            else manifest_output("de.kwoo.shion.music", "Wrong launcher label")
        )
        sys.argv = ["validate_knit_branding.py", "--apk", str(fixture), "--target", "KnitMusic",
                    "--package", "de.kwoo.shion.music", "--aapt", "aapt", "--aapt2", "aapt2"]
        try:
            validate_knit_branding.main()
        except SystemExit as exc:
            assert "application label mismatch" in str(exc)
        else:
            raise AssertionError("validator accepted a non-Knit launcher label")
        fixture.unlink()
    finally:
        validate_knit_branding.run = original_run
        validate_knit_branding.read_toml = original_read_toml
        validate_knit_branding.PIKO_SIGNER_CERTIFICATES = original_signers
        if (ROOT / "tests/fixture.apk").exists():
            (ROOT / "tests/fixture.apk").unlink()
    assert all("Knit" in line for line in output.getvalue().splitlines())

    print("Knit package mapping, artwork source, and fail-closed APK validator tests passed")


if __name__ == "__main__":
    main()
