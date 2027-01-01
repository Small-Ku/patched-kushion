#!/usr/bin/env python3
"""Enforce the distribution ABI policy on the patched APK."""
import argparse
import subprocess
from pathlib import Path
import zipfile

# Morphe CpuArchitecture. An empty intersection with the input ABIs is
# treated by Morphe as keep-all, so module output is stripped after patching.
CLI_ABIS = ("arm64-v8a", "armeabi-v7a", "x86", "x86_64", "armeabi", "mips", "mips64")
APP_ABIS = {"arm64-v8a": "arm64-v8a", "arm-v7a": "armeabi-v7a", "x86": "x86", "x86_64": "x86_64"}


def native_abis(apk: Path) -> set[str]:
    with zipfile.ZipFile(apk) as archive:
        names = [entry.filename for entry in archive.infolist()
                 if not entry.is_dir() and entry.filename.startswith("lib/")]
    result = set()
    for name in names:
        parts = name.split("/")
        if len(parts) < 3 or parts[1] not in CLI_ABIS:
            raise ValueError(f"Unsupported native library path: {name}")
        result.add(parts[1])
    return result


def keep_set(stock: Path, mode: str, arch: str) -> tuple[str, ...]:
    if mode == "module" or arch == "universal":
        # Explicitly override saved CLI/GUI ABI preferences.
        native_abis(stock)
        return CLI_ABIS
    return (APP_ABIS[arch],)


def strip_module(apk: Path) -> None:
    # Patch against the intact input, then remove native payload from the
    # intermediate module base. Info-ZIP retains the remaining compressed
    # entries; package finalization aligns and signs the result again.
    if native_abis(apk):
        subprocess.run(["zip", "-q", "-d", str(apk.resolve()), "lib/*"], check=True)
    validate(apk, "module", "universal")


def validate(apk: Path, mode: str, arch: str, stock: Path | None = None) -> None:
    actual = native_abis(apk)
    if mode == "module":
        if actual:
            raise ValueError(f"Module base APK retains native libraries: {sorted(actual)}")
    elif arch != "universal":
        expected = APP_ABIS[arch]
        if actual - {expected}:
            raise ValueError(f"APK contains libraries outside {expected}: {sorted(actual)}")
        if stock is not None and expected in native_abis(stock) and expected not in actual:
            raise ValueError(f"APK lost its requested ABI: {expected}")
    elif stock is not None and native_abis(stock) - actual:
        raise ValueError("Universal APK lost an input ABI")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("keep-set", "strip-module", "validate"))
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--mode", choices=("apk", "module"), required=True)
    parser.add_argument("--arch", choices=(*APP_ABIS, "universal"), required=True)
    parser.add_argument("--stock", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "keep-set":
            print(",".join(keep_set(args.apk, args.mode, args.arch)))
        elif args.action == "strip-module":
            if args.mode != "module":
                raise ValueError("Native library removal is only permitted for module bases")
            strip_module(args.apk)
        else:
            validate(args.apk, args.mode, args.arch, args.stock)
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
