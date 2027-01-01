#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
source utils.sh
primary=$'Name: Clone app\nName: GmsCore support'
bundle_listing=$'Name: KnitPhotos distribution identity\nName: Knit launcher branding'
[ "$(select_auxiliary_identity_patch apk KnitPhotos "$primary" "$bundle_listing")" = 'KnitPhotos distribution identity' ]
[ "$(select_auxiliary_identity_patch module KnitPhotos "$primary" "$bundle_listing")" = '' ]
! select_auxiliary_identity_patch apk KnitPhotos "$primary" 'Name: Clone app' >/dev/null 2>&1
[ "$(select_auxiliary_identity_patch apk KnitTube "$primary" 'Name: Clone app')" = '' ]
[ "$(select_auxiliary_identity_patch apk Other 'Name: Feature' 'Name: Clone app')" = 'Clone app' ]
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
printf 'fixture-mpp' > "$tmp/kushion-patches.mpp"
# Exercise the real patch runner with a CLI that can report success while
# skipping the explicitly required feature. No output may survive that case.
(
    TEMP_DIR="$tmp" OS=Linux
    APK_PATCHER_KEYSTORE=fixture APK_KEY_PASSWORD=fixture APK_KEYSTORE_PASSWORD=fixture
    APK_SIGNER_NAME=fixture APK_KEY_ALIAS=fixture
    java() {
        local out="" result="" keep="" save=""
        while [ "$#" -gt 0 ]; do
            case "$1" in
                -o) out=$2; shift ;;
                --result-file) result=$2; shift ;;
                --striplibs=*) keep=${1#*=} ;;
                --save-original=*) save=${1#*=} ;;
            esac
            shift
        done
        [ "$save" = OFF ] || return 1
        [ "$keep" = "${EXPECTED_KEEP:-arm64-v8a,armeabi-v7a,x86,x86_64,armeabi,mips,mips64}" ] || return 1
        printf 'fixture APK' > "$out"
        printf '%s' "$REPORT" > "$result"
    }
    required='KnitPhotos account-scoped backup folders'
    REPORT='{"success":true,"appliedPatches":[],"failedPatches":[]}'
    ! patch_apk input "$tmp/skipped.apk" '' cli mpp "$required"
    [ ! -e "$tmp/skipped.apk" ]
    REPORT='{"success":false,"appliedPatches":["KnitPhotos account-scoped backup folders"],"failedPatches":[{}]}'
    ! patch_apk input "$tmp/failed.apk" '' cli mpp "$required"
    [ ! -e "$tmp/failed.apk" ]
    REPORT='{"success":true,"appliedPatches":["KnitPhotos account-scoped backup folders"],"failedPatches":[]}'
    patch_apk input "$tmp/applied.apk" '' cli mpp "$required"
    [ -s "$tmp/applied.apk" ]
    EXPECTED_KEEP=mips64 patch_apk input "$tmp/module.apk" '' cli mpp "$required" mips64
    [ -s "$tmp/module.apk" ]
    ! patch_apk input "$tmp/overridden.apk" '--striplibs=x86' cli mpp "$required"
    ! patch_apk input "$tmp/overridden.apk" '--save-original=MOVE' cli mpp "$required"
    [ ! -e "$tmp/overridden.apk" ]
)
patch_apk() { printf '%s\n' "$3" > "$tmp/options"; printf '%s\n' "${6:-}" > "$tmp/required"; }
apply_kushion_patches input output KnitPhotos de.kwoo.shion.photos cli "$tmp/kushion-patches.mpp" apk
[ "$(cat "$tmp/options")" = '--exclusive -e "KnitPhotos distribution identity" -e "Knit launcher branding" -e "KnitPhotos account-scoped backup folders" -OtargetPackage=de.kwoo.shion.photos -OupstreamPackage=com.google.android.apps.photos' ]
[ "$(cat "$tmp/required")" = 'KnitPhotos account-scoped backup folders' ]
apply_kushion_patches input output KnitPhotos de.kwoo.shion.photos cli "$tmp/kushion-patches.mpp" module
[ "$(cat "$tmp/options")" = '--exclusive -e "Knit launcher branding" -e "KnitPhotos account-scoped backup folders"' ]
[ "$(cat "$tmp/required")" = 'KnitPhotos account-scoped backup folders' ]
apply_kushion_patches input output KnitMusic de.kwoo.shion.music cli "$tmp/kushion-patches.mpp"
[ "$(cat "$tmp/options")" = '--exclusive -e "Knit Google distribution identity" -e "Knit launcher branding"' ]
[ "$(cat "$tmp/required")" = 'Knit Google distribution identity' ]
apply_kushion_patches input output KnitTube de.kwoo.shion.youtube cli "$tmp/kushion-patches.mpp"
[ "$(cat "$tmp/options")" = '--exclusive -e "Knit Google distribution identity" -e "Knit launcher branding"' ]
[ "$(cat "$tmp/required")" = 'Knit Google distribution identity' ]
for target in KnitTube KnitMusic Knitstagram Knittenger; do
    apply_kushion_patches input output "$target" unused cli "$tmp/kushion-patches.mpp" module
    [ "$(cat "$tmp/options")" = '--exclusive -e "Knit launcher branding"' ]
    [ -z "$(cat "$tmp/required")" ]
    [ "$(python3 scripts/kushion_patches.py supports --target "$target" --mode module)" = true ]
done
[ "$(python3 scripts/kushion_patches.py supports --target KnitPhotos --mode module)" = true ]
[ "$(python3 scripts/kushion_patches.py supports --target sing-box --mode module)" = false ]
python3 - <<'PY'
import json, sys, tempfile, tomllib
from pathlib import Path
sys.path.insert(0, 'scripts')
import kushion_patches as kushion
from pipeline_plan import patch_profile_hash, sha_json
from validate_photos_identity import parse_xmltree, validate
from validate_knit_branding import xmltree, find_app, validate_microg8_identity
config = tomllib.loads(Path('config.toml').read_text())['apps']
for target, (package, name) in kushion.KNIT_TARGETS.items():
    build = config[target]['build']
    assert config[target]['package-name'] == package
    assert config[target]['display-name'] == name
    assert kushion.supports_target(target)
    assert kushion.planned_bundle(target, 'apk', package, None)['kind'] == 'in-repo'
    assert kushion.planned_bundle(target, 'module', package, None)['kind'] == 'in-repo'
assert kushion.planned_bundle('sing-box', 'apk', 'io.nekohasekai.sfa', None) is None
assert not any('launcher-' in key for app in config.values() for key in app.get('build', {}))
assert 'identity-patches-source' not in config['KnitPhotos']['build']
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    bundle = root / kushion.BUNDLE
    bundle.write_bytes(b'kushion-mpp-one')
    one = kushion.bundle_identity(bundle)
    (root/'kushion-patches.json').write_text(json.dumps(one))
    assert kushion.verify(root, one) == one
    bundle.write_bytes(b'kushion-mpp-two')
    two = kushion.bundle_identity(bundle)
    try: kushion.verify(root)
    except SystemExit: pass
    else: raise AssertionError('tampered MPP accepted')
    assert sha_json({'kushionPatches': one}) != sha_json({'kushionPatches': two})
    assert patch_profile_hash({}, {}, None, one, {}, 'apk', 'de.kwoo.shion.photos', 'fixture-implementation') != patch_profile_hash({}, {}, None, two, {}, 'apk', 'de.kwoo.shion.photos', 'fixture-implementation')
    assert patch_profile_hash({}, {}, None, one, {}, 'module', '', 'fixture-implementation') != patch_profile_hash({}, {}, None, two, {}, 'module', '', 'fixture-implementation')
    source = root/'source'; source.mkdir()
    file = source/'patch.kt'; file.write_text('one')
    first = kushion.source_digest(source)
    file.write_text('two')
    assert first != kushion.source_digest(source)
    second = kushion.source_digest(source)
    (source/'build').mkdir(); (source/'build'/'output.mpp').write_bytes(b'generated')
    assert kushion.source_digest(source) == second
    # The canonical order is case-sensitive component order, not native
    # Path ordering or flattened path-string ordering.
    import hashlib
    (source/'Z-dir').mkdir(); (source/'Z-dir'/'a.kt').write_bytes(b'nested')
    (source/'Z-dir.kt').write_bytes(b'flat')
    (source/'a.kt').write_bytes(b'lower')
    expected = hashlib.sha256()
    for name in ('Z-dir/a.kt', 'Z-dir.kt', 'a.kt', 'patch.kt'):
        expected.update(name.encode() + b'\0' + (source/name).read_bytes() + b'\0')
    expected.update(Path('LICENSE').read_bytes())
    assert kushion.source_digest(source) == expected.hexdigest()
    # Mirror actions/download-artifact's production layout: it expands the
    # uploaded artifact files directly under the configured path. Keep that
    # path separate from the checked-out source tree that source_digest hashes.
    repo_source_digest = kushion.source_digest()
    artifact = root/'built-artifact'; artifact.mkdir()
    (artifact/kushion.BUNDLE).write_bytes(b'production-build-mpp')
    built_identity = kushion.bundle_identity(artifact/kushion.BUNDLE)
    (artifact/'kushion-patches.json').write_text(json.dumps(built_identity))
    handoff = root/'kushion-patches-handoff'; handoff.mkdir()
    for file in artifact.iterdir():
        (handoff/file.name).write_bytes(file.read_bytes())
    planned = kushion.planned_bundle('KnitPhotos', 'apk', 'de.kwoo.shion.photos', handoff/'kushion-patches.json')
    assert planned == built_identity
    assert kushion.planned_bundle('KnitPhotos', 'module', 'de.kwoo.shion.photos', handoff/'kushion-patches.json') == built_identity
    assert kushion.verify(handoff, planned) == built_identity
    assert kushion.source_digest() == repo_source_digest
correct = '''E: manifest (line=1)
  A: package="de.kwoo.shion.photos" (Raw: "de.kwoo.shion.photos")
  E: application (line=2)
    E: provider (line=3)
      A: android:name(0x01010003)="com.google.android.libraries.photos.api.mars.MarsStoreProvider" (Raw: "com.google.android.libraries.photos.api.mars.MarsStoreProvider")
      A: android:authorities(0x01010018)="de.kwoo.shion.photos.api.mars" (Raw: "de.kwoo.shion.photos.api.mars")
    E: activity (line=4)
      E: intent-filter (line=5)
        E: data (line=6)
          A: android:host(0x01010028)="de.kwoo.shion.photos.api.mars" (Raw: "de.kwoo.shion.photos.api.mars")
    E: meta-data (line=7)
      A: android:name(0x01010003)="app.revanced.android.gms.SPOOFED_PACKAGE_NAME"
'''
validate(parse_xmltree(correct))
validate(parse_xmltree(correct.replace('android:', 'http://schemas.android.com/apk/res/android:')))
for wrong in ('app.revanced.android.apps.photos.api.mars', 'com.google.android.libraries.photos.api.mars', 'app.morphe.android.apps.photos.api.mars'):
    for occurrence in ('authorities', 'host'):
        bad = correct.replace(f'android:{occurrence}(0x010100' + ('18' if occurrence == 'authorities' else '28') + ')="de.kwoo.shion.photos.api.mars"', f'android:{occurrence}="{wrong}"')
        try: validate(parse_xmltree(bad))
        except ValueError: pass
        else: raise AssertionError(f'colliding {occurrence} accepted')
for bad in ('', correct.replace('E: intent-filter', 'E: unrelated'), correct.replace('A: package="de.kwoo.shion.photos"', 'A: package="other.app"')):
    try: validate(parse_xmltree(bad))
    except ValueError: pass
    else: raise AssertionError('missing/incorrect contract accepted')
music = """E: manifest (line=1)
  A: package="de.kwoo.shion.music"
  E: queries (line=2)
    E: package (line=3)
      A: android:name="app.morphe.android.gms"
  E: application (line=4)
    E: meta-data (line=5)
      A: android:name="app.morphe.android.gms.SPOOFED_PACKAGE_NAME"
      A: android:value="com.google.android.apps.youtube.music"
    E: meta-data (line=6)
      A: android:name="app.morphe.android.gms.SPOOFED_PACKAGE_SIGNATURE"
      A: android:value="afb0fed5eeaebdd86f56a97742f4b6b33ef59875"
    E: provider (line=7)
      A: android:authorities="de.kwoo.shion.music.fileprovider"
"""
def verify_music(text):
    root = xmltree(text)
    validate_microg8_identity(root, find_app(root), "de.kwoo.shion.music", "com.google.android.apps.youtube.music")
verify_music(music)
for wrong in (
    music.replace('android:name="app.morphe.android.gms"', 'android:name="app.revanced.android.gms"'),
    music.replace('android:value="com.google.android.apps.youtube.music"', 'android:value="de.kwoo.shion.music"'),
    music.replace('afb0fed5eeaebdd86f56a97742f4b6b33ef59875', 'wrong'),
    music.replace('android:authorities="de.kwoo.shion.music.fileprovider"', 'android:authorities="app.morphe.de.kwoo.shion.music.fileprovider"'),
):
    try: verify_music(wrong)
    except SystemExit: pass
    else: raise AssertionError("invalid MicroG8 identity accepted")
pipeline = Path('.github/workflows/pipeline.yml').read_text()
action = Path('.github/actions/build-kushion-patches/action.yml').read_text()
for caller in ('pipeline', 'validate', 'validate-ranked-real'):
    workflow = Path(f'.github/workflows/{caller}.yml').read_text()
    assert workflow.count('uses: ./.github/actions/build-kushion-patches') == 1
    assert 'bash scripts/build-kushion-patches.sh' not in workflow
assert action.count('bash scripts/build-kushion-patches.sh') == 1
assert action.index('Restore Gradle Dependencies') < action.index('run: |') < action.index('Save Gradle Dependencies')
assert action.count('~/.gradle/caches/modules-2/files-2.1') == 2
assert action.count('~/.gradle/caches/modules-2/metadata-2.*') == 2
assert 'export GRADLE_USER_HOME="$HOME/.gradle"' in action
assert 'restore-keys:' not in action
assert 'key: ${{ steps.dependencies.outputs.cache-primary-key }}' in action
assert 'if: steps.dependencies.outputs.cache-hit != \'true\'' in action
assert 'actions/cache/restore@v6' in action and 'actions/cache/save@v6' in action
assert "'kushion-patches/**/*.gradle.kts'" in action and "'kushion-patches/gradle/**'" in action
assert '--offline' not in action and 'continue-on-error:' not in action
assert 'signing/' not in action and 'gradle.properties\n' not in action
assert pipeline.index('Build Kushion Patches') < pipeline.index('Create Build Plan')
assert '--kushion-patches "$RUNNER_TEMP/kushion-patches/kushion-patches.json"' in pipeline
arch = Path('.github/workflows/build-arch.yml').read_text()
assert 'Download Kushion Patches' in arch and 'Verify Planned Kushion Patches' in arch
assert 'scripts/build-kushion-patches.sh' not in arch
assert 'matrix.variant.kushionPatches != null' in arch
assert 'app_args[target]=$table_name' in Path('build.sh').read_text()
assert 'compatibleWith(*PHOTOS_PACKAGES.toTypedArray())' in Path('kushion-patches/patches/src/main/kotlin/de/kwoo/shion/patches/photos/AccountScopedFoldersPatch.kt').read_text()
assert 'path: kushion-patches-handoff' in arch
assert 'verify --root kushion-patches-handoff' in arch
assert "KUSHION_PATCHES_DIR: ${{ matrix.variant.kushionPatches != null" in arch
assert "jq '.kushionPatches'" in arch
assert 'version "1.3.4"' in Path('kushion-patches/settings.gradle.kts').read_text()
assert 'projectsPath = null' not in Path('kushion-patches/settings.gradle.kts').read_text()
assert 'extensions/photos-account-backup.mpe' in Path('kushion-patches/extensions/photos-account-backup/build.gradle.kts').read_text()
assert 'Kushion Android extension requires JDK 21' in Path('scripts/build-kushion-patches.sh').read_text()
assert 'manifest.attributes["Timestamp"] = "0"' in Path('kushion-patches/patches/build.gradle.kts').read_text()
assert 'export ANDROID_HOME="$output/no-platform-sdk"' in Path('scripts/build-kushion-patches.sh').read_text()
assert 'export JAVA_HOME="$CONDA_PREFIX"' in Path('scripts/build-kushion-patches.sh').read_text()
assert not Path('settings.gradle.kts').exists()
PY
echo 'Kushion Patches selection, handoff, hashing and validator tests passed'
