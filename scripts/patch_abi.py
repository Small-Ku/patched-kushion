#!/usr/bin/env python3
"""Translate the distribution ABI policy into Morphe's non-empty keep-set."""
import argparse
from pathlib import Path
import zipfile

# Morphe CpuArchitecture; prefer an unused legacy architecture for module
# output, because an empty keep-set means no stripping, not strip everything.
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
    if mode == "module":
        present = native_abis(stock)
        for abi in reversed(CLI_ABIS):
            if abi not in present:
                return (abi,)
        raise ValueError("Morphe cannot represent a zero-ABI output for a Stock containing every supported ABI")
    if arch == "universal":
        # Explicitly override saved CLI/GUI ABI preferences.
        native_abis(stock)
        return CLI_ABIS
    return (APP_ABIS[arch],)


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
    parser.add_argument("action", choices=("keep-set", "validate"))
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--mode", choices=("apk", "module"), required=True)
    parser.add_argument("--arch", choices=(*APP_ABIS, "universal"), required=True)
    parser.add_argument("--stock", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "keep-set":
            print(",".join(keep_set(args.apk, args.mode, args.arch)))
        else:
            validate(args.apk, args.mode, args.arch, args.stock)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
