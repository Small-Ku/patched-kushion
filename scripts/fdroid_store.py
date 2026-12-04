#!/usr/bin/env python3
"""Stage explicit F-Droid store graphics and verify the published index."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import tempfile
import time
import tomllib
import urllib.request
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[1] / "fdroid/store.toml"
LOCALE = "en-US"


def load_store():
    entries = tomllib.loads(CATALOG.read_text(encoding="utf-8"))
    for package, entry in entries.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", package):
            raise ValueError(f"Invalid store package: {package}")
        if not 0 < len(entry["summary"]) <= 80 or not 0 < len(entry["description"]) <= 4000:
            raise ValueError(f"Invalid store copy: {package}")
        if not entry["categories"]:
            raise ValueError(f"Missing store categories: {package}")
        if "knit" in entry:
            if entry["knit"] not in ("tube", "music", "photos", "instagram", "messenger"):
                raise ValueError(f"Invalid artwork recipe: {package}")
            if "icon-url" in entry or "icon-sha256" in entry:
                raise ValueError(f"Ambiguous artwork source: {package}")
        elif not (
            re.fullmatch(r"https://raw\.githubusercontent\.com/[^/]+/[^/]+/[0-9a-f]{40}/.+", entry["icon-url"])
            and re.fullmatch(r"[0-9a-f]{64}", entry["icon-sha256"])
        ):
            raise ValueError(f"Unpinned upstream artwork: {package}")
    return entries


def copy_fields(package, fallback_summary, fallback_description=""):
    entry = load_store().get(package)
    if entry is None:
        return fallback_summary, fallback_description, []
    return entry["summary"], entry["description"].strip(), entry["categories"]


def fetch_icon(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                data = response.read(4 * 1024 * 1024 + 1)
            if len(data) > 4 * 1024 * 1024:
                raise ValueError("Upstream artwork exceeds 4 MiB")
            return data
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def icon_bytes(entry, artwork_root, fetch=fetch_icon):
    from PIL import Image

    if "knit" in entry:
        source = artwork_root / "resources/knit" / entry["knit"] / "res/mipmap-xxxhdpi/knit_launcher.png"
        data = source.read_bytes()
    else:
        data = fetch(entry["icon-url"])
        if hashlib.sha256(data).hexdigest() != entry["icon-sha256"]:
            raise ValueError(f"Upstream icon digest mismatch: {entry['icon-url']}")
    with Image.open(io.BytesIO(data)) as image:
        if image.format not in ("PNG", "WEBP") or image.width != image.height or not 48 <= image.width <= 1024:
            raise ValueError("Store icon must be a square PNG or WebP, 48-1024 pixels")
        output = io.BytesIO()
        image.convert("RGBA").save(output, format="PNG", optimize=True)
        return output.getvalue()


def active_packages(provenance):
    return {row["packageName"] for row in json.loads(provenance.read_text(encoding="utf-8"))["packages"]}


def stage(repo, provenance, artwork_root, fetch=fetch_icon):
    entries = load_store()
    for package in sorted(active_packages(provenance) & entries.keys()):
        data = icon_bytes(entries[package], artwork_root, fetch)
        directory = repo / package / LOCALE
        directory.mkdir(parents=True, exist_ok=True)
        # Only our generated icon files are replaced. Git checkout does not
        # preserve fdroidserver's hardlinks, so discard old hashed aliases
        # before fdroidserver regenerates them, including on unchanged runs.
        for old in directory.glob("icon_*.png"):
            if re.fullmatch(r"icon_[A-Za-z0-9_=-]+\.png", old.name):
                old.unlink()
        # Replace the base file without mutating any shared inode.
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            path = Path(temp.name)
            temp.write(data)
        try:
            path.replace(directory / "icon.png")
        finally:
            path.unlink(missing_ok=True)


def verify(repo, provenance):
    entries = load_store()
    packages = json.loads((repo / "index-v2.json").read_text(encoding="utf-8"))["packages"]
    for package in sorted(active_packages(provenance) & entries.keys()):
        entry = entries[package]
        metadata = packages[package]["metadata"]
        if metadata.get("summary", {}).get(LOCALE) != entry["summary"]:
            raise ValueError(f"{package}: incorrect store summary")
        if not metadata.get("description", {}).get(LOCALE, "").startswith(entry["description"].strip()):
            raise ValueError(f"{package}: incorrect store description")
        if not set(entry["categories"]) <= set(metadata.get("categories", [])):
            raise ValueError(f"{package}: missing store categories")
        icon = metadata.get("icon", {}).get(LOCALE, {})
        name = icon.get("name", "")
        if not re.fullmatch(rf"/{re.escape(package)}/{LOCALE}/icon(?:_[A-Za-z0-9_=-]+)?\.png", name):
            raise ValueError(f"{package}: missing explicit store icon")
        data = (repo / name.lstrip("/")).read_bytes()
        if len(data) != icon.get("size") or hashlib.sha256(data).hexdigest() != icon.get("sha256"):
            raise ValueError(f"{package}: indexed icon size or digest mismatch")
        if data != (repo / package / LOCALE / "icon.png").read_bytes():
            raise ValueError(f"{package}: indexed icon differs from staged artwork")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stage", "verify"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--artwork-root", type=Path)
    args = parser.parse_args()
    if args.command == "stage":
        if args.artwork_root is None:
            parser.error("stage requires --artwork-root")
        stage(args.repo, args.provenance, args.artwork_root)
    else:
        verify(args.repo, args.provenance)


if __name__ == "__main__":
    main()
