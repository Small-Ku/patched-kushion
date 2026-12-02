"""Prepare the generated Android artwork, keyed by its complete source identity.

Only the small validated resource tree is cached. No Blender scene, texture
download, master render, or preview is copied into the MPP or Actions cache.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from knit_artwork import RESOURCE_PATHS, validate_artwork

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "branding/knit"
BUILD = ROOT / "kushion-patches/patches/build/knit-artwork"
APPS = ("tube", "music", "photos", "instagram", "messenger")
SCHEMA = 1


def source_files():
    return (
        ART / "studio.toml", ART / "materials.json",
        *sorted((ART / "generator").glob("*.py")),
        *sorted((ART / "recipes").glob("*.toml")),
        ROOT / "scripts/knit_artwork.py",
        ROOT / "scripts/prepare_knit_artwork.py",
        ROOT / "pixi.lock",
    )


def artwork_source_digest():
    digest = hashlib.sha256()
    for path in source_files():
        data = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0" + data + b"\0")
    return digest.hexdigest()


def cache_key():
    # The pinned Blender and image-library environment belong to the source
    # identity. Platform separation prevents cross-OS reuse of render bytes.
    return f"v{SCHEMA}-{platform.system().lower()}-{platform.machine().lower()}-{artwork_source_digest()}"


def resource_manifest(root):
    return {
        f"knit/{app}/res/{rel}":
        hashlib.sha256((root / "resources/knit" / app / "res" / rel).read_bytes()).hexdigest()
        for app in APPS for rel in RESOURCE_PATHS
    }


def verify_cache(root, key):
    assert root.is_dir(), f"Missing generated artwork: {root}"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {"schemaVersion": SCHEMA, "key": key, "files": resource_manifest(root)}, "Artwork cache manifest mismatch"
    assert {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} == {
        "manifest.json", *("resources/"+name for name in manifest["files"])
    }, "Unexpected cache entries"
    for app in APPS:
        validate_artwork(root / "resources/knit" / app / "res")


def verify_sources():
    studio = tomllib.loads((ART / "studio.toml").read_text(encoding="utf-8"))
    assert studio["renderer"]["version"] == "5.3.0"
    assert set(p.stem for p in (ART / "recipes").glob("*.toml")) == set(APPS)
    for path in source_files():
        assert path.is_file(), path
        if path.suffix == ".py":
            compile(path.read_bytes(), str(path), "exec")
    # Validate analytic outlines without loading Blender.
    sys.path.insert(0, str(ART / "generator"))
    try:
        from outlines import tube_boundaries
        recipe = tomllib.loads((ART / "recipes/tube.toml").read_text(encoding="utf-8"))
        inner, outer = tube_boundaries(recipe["outline"])
        for ring in (inner, outer):
            assert all(math.hypot(x-ring[-i % len(ring)][0], y+ring[-i % len(ring)][1]) < 1e-10
                       for i, (x, y) in enumerate(ring)), "Tube outline must be symmetric about X"
        assert all(math.dist(a, b) > .42 for a, b in zip(inner, outer)), "Insufficient sectional width"
    finally:
        sys.path.pop(0)


def prepare(blender, textures):
    verify_sources()
    key = cache_key()
    root = BUILD / key
    if root.exists():
        verify_cache(root, key)
        print("Knit artwork cache HIT:", key, flush=True)
        return root
    print("Knit artwork cache MISS:", key, flush=True)
    BUILD.mkdir(parents=True, exist_ok=True)
    # Render into a temporary work directory owned by this invocation.
    # Publish the completed validated cache entry only after all apps succeed.
    with tempfile.TemporaryDirectory(prefix="render-", dir=BUILD) as work:
        work = Path(work)
        entry = work / "entry"
        for app in APPS:
            subprocess.run([
                sys.executable, str(ART / "generator/generate.py"), app,
                "--blender", blender, "--textures", str(textures),
                "--fetch", "--output", str(work / app),
            ], check=True)
            src = work / app / "export/res"
            validate_artwork(src)
            shutil.copytree(src, entry / "resources/knit" / app / "res")
        (entry / "manifest.json").write_text(json.dumps({
            "schemaVersion": SCHEMA, "key": key, "files": resource_manifest(entry),
        }, sort_keys=True, indent=2)+"\n", encoding="utf-8")
        verify_cache(entry, key)
        # Another parallel invocation may have completed the same key.
        try:
            entry.rename(root)
        except OSError:
            if not root.exists():
                raise
            verify_cache(root, key)
    return root


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--key", action="store_true")
    p.add_argument("--check-sources", action="store_true")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--blender", default=os.environ.get("KNIT_BLENDER", "blender"))
    p.add_argument("--textures", type=Path, default=Path(os.environ.get("KNIT_TEXTURES", str(Path.home()/".cache/patched-kushion/knit-textures"))))
    a = p.parse_args()
    if a.key:
        print(cache_key())
    elif a.check_sources:
        verify_sources()
    elif a.verify:
        verify_cache(BUILD/cache_key(), cache_key())
    else:
        prepare(a.blender, a.textures.resolve())


if __name__ == "__main__":
    main()
