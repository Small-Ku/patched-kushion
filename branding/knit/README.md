# Knit launcher artwork

Only the source files are tracked. No Blender project, render, PNG or
generated Android XML is required in Git.

## Source and rendering

Blender 5.3.0 and the locked Pixi environment are required on a cold build.
The pinned CC0 Poly Haven texture maps are listed in materials.json.
The shared scene is reconstructed by generator/scene.py: the accepted
Tube analytic superellipse and circular-filleted play triangle, sectional
mesh and eight editable shape controls,
the shared studio and knit material. The other recipes define their own
geometry using the same studio. Knittenger uses constrained triangulation;
Knitstagram uses a continuous coated textile lens.

For an explicit visual review outside the repository:

    mise run knit-artwork -- tube --textures <cache-dir> --output <new-output-dir>
    mise run knit-artwork -- instagram --textures <cache-dir> --output <new-output-dir> --preview

Preview mode renders 540 px; full mode renders 1080 px foreground and
shadow passes, opaque background, preview and the Android resource tree.
Use --fetch to retrieve missing pinned maps. The source is never modified.

The camera and lighting are shared. A separate flat shadow receiver uses
a 25-degree key light and 35% opacity. The 108dp adaptive layer has a 66dp
safe circle; the 72dp visible viewport is used for 48dp legacy resources.
Monochrome masks are simplified silhouettes without material lighting.

## Build and cache

The normal scripts/build-kushion-patches.sh entry point prepares the
artwork before Gradle and supplies the generated resource directory.
A local build uses Blender from PATH (or KNIT_BLENDER) only on a cache miss.
KNIT_TEXTURES selects the shared texture cache.

    pixi run --locked python scripts/prepare_knit_artwork.py

The preparation script derives an exact cache key from the artwork
sources, the locked image toolchain and the platform. It validates the
resources and hashes before publishing a generated cache entry under
kushion-patches/patches/build/knit-artwork/<key>/. Only the 110 Android
resources and their cache manifest are retained; temporary master renders
and previews are not included.

Both Validate and Update restore this exact key using GitHub Actions cache.
On a miss they retrieve the SHA-256-pinned official Blender archive,
render on CPU, validate the outputs and save the resource entry. A hit
does not download or execute Blender or retrieve textures. GitHub can
evict a cache; a later cold build regenerates it. PR cache scope does not
make a PR's cache automatically available to main.

The same-source MPP identity includes the artwork source digest; the
existing handoff also checks the actual MPP bytes. A source change cannot
reuse a stale artwork key. A changed rendered byte stream after cache
eviction may invalidate downstream patch caches; exact cross-host pixel
identity is not assumed.

## Validation

Run pixi run --locked python tests/knit_branding_test.py and the repository
validation for the text source contracts. Preparation validates every
generated resource on both cache hits and misses. The Kotlin tests check
the resources packaged in the bundle. Actual APK resource and identity
validation remains part of the normal patching pipeline.

Texture source: https://polyhaven.com/a/knitted_fleece (CC0-1.0).
No upstream launcher bitmap is used.

The exported Android PNGs use Pillow's lossless encoding for both packaging profiles. The artwork cache and MPP are shared by dev and release. Only release APK finalization runs Oxipng/Zopfli on the compiled PNG resources.
