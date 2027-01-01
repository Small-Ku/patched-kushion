"""Planner identity regression cases with synthetic release/version metadata."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory, NamedTemporaryFile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import pipeline_plan as planner
from kushion_patches import requires_bundle
from version_fanout import source_candidate_key, variant_for_version


def plan(root, text, profile="dev", declared=None):
    config = root / 'fixture.toml'
    config.write_text(text, encoding='utf-8')
    output = root / 'plan.json'
    release = {'tag_name': 'v1', 'assets': [
        {'id': 1, 'name': 'patches.mpp', 'digest': 'sha256:aa'},
        {'id': 2, 'name': 'cli.jar', 'digest': 'sha256:bb'},
    ]}
    with patch.multiple(planner,
        release_for=lambda *_: release,
        resolve_target_versions=lambda target, cfg, arches, *_: (['2.0'], arches, (declared or {}) if target == 'Knitstagram' else {}),
        release_tag_for_generation=lambda *_: '42',
        gh_json_optional=lambda *_: None,
        planned_bundle=lambda target, mode, *_: {'sha256': 'fixture-mpp'} if requires_bundle(target, mode) else None,
    ), patch.object(sys, 'argv', ['pipeline_plan.py', '--config', str(config),
            '--state', str(root / 'state.json'), '--output', str(output),
            '--repository', 'example/patched-kushion']), patch.dict(os.environ, {'PACKAGING_PROFILE': profile}), redirect_stdout(io.StringIO()):
        planner.main()
    return json.loads(output.read_text())


def changed_targets(before, after, field='inputId'):
    left = {r['key']: r for r in before['desired']}
    right = {r['key']: r for r in after['desired']}
    assert left.keys() == right.keys()
    return {row['target'] for key, row in left.items() if row[field] != right[key][field]}


def main():
    # Actual Piko CLI 3.13.0 output format. Same name and ABI are not
    # enough: the declared 386421780 excludes the provider's 386421837.
    from types import SimpleNamespace
    cli_output = """Most common compatible versions:
    458.0.0.58.163 [versionCodes: ARM64_V8A=386421780] (73 patches)
    456.0.0.47.66 (72 patches)
    """
    with patch.object(planner.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=cli_output, stderr='')):
        versions, codes = planner.resolve_patch_versions(Path('cli'), Path('patches'), 'com.instagram.android', 'auto')
    assert versions == ["458.0.0.58.163"]
    assert codes == {"458.0.0.58.163": {"arm64-v8a": 386421780}}
    version = versions[0]
    arch = "arm64-v8a"
    variant = {"key": "Knitstagram--arm64-v8a--apk", "mode": "apk",
               "candidateInputIds": {version: "exact-input"}, "forwardCompatibility": True,
               "declaredVersionCodes": {version: codes[version][arch]}}
    exact = variant_for_version(variant, version, "declared", source_candidate_key(version), arch)
    alternate_key = source_candidate_key(version, "forward-version-code")
    alternate = variant_for_version(variant, version, "forward-probe", alternate_key, arch,
                                    code_policy="forward-version-code")
    assert exact["resultKey"] != alternate["resultKey"] and exact["inputId"] != alternate["inputId"]
    assert alternate["compatibility"] == "forward-probe" and alternate["reuse"] is None
    for invalid in ({**variant, "forwardCompatibility": False}, {**variant, "declaredVersionCodes": {}}):
        try:
            variant_for_version(invalid, version, "forward-probe", alternate_key, arch,
                                code_policy="forward-version-code")
        except ValueError:
            pass
        else:
            raise AssertionError("alternate code accepted without declaration or opt-in")
    config = Path('config.toml').read_text(encoding='utf-8')
    with TemporaryDirectory() as temp:
        root = Path(temp)
        baseline = plan(root, config)
        all_targets = {row['target'] for row in baseline['desired']}
        assert changed_targets(baseline, plan(root, config + '\n# formatting only\n')) == set()
        fdroid = config.replace('max-repo-asset-size = 104857600', 'max-repo-asset-size = 100000000')
        assert fdroid != config
        assert changed_targets(baseline, plan(root, fdroid)) == set()
        photos = config.replace("'Spoof features'", "'Different fixture patch'")
        assert photos != config
        assert changed_targets(baseline, plan(root, photos)) == {'KnitPhotos'}
        assert changed_targets(baseline, plan(root, photos), 'patchProfileHash') == {'KnitPhotos'}
        declared = {"2.0": {"arm64-v8a": 386421780}}
        governed = plan(root, config, declared=declared)
        assert changed_targets(baseline, governed, 'sourcePolicyHash') == {'Knitstagram'}
        assert any(v.get('declaredVersionCodes') == {"2.0": 386421780}
                   for b in governed['branches'] for v in b['variants'])
        release = plan(root, config, 'release')
        assert changed_targets(baseline, release) == all_targets
        assert changed_targets(baseline, release, 'patchProfileHash') == set()
        compressed = config.replace('[build]\n', '[build]\ncompression-level = 1\n', 1)
        assert compressed != config
        assert changed_targets(baseline, plan(root, compressed)) == all_targets
        assert changed_targets(baseline, plan(root, compressed), 'patchProfileHash') == set()
        pin = re.sub(r'(?m)^("com\.google\.android\.apps\.photos" = \[")[0-9a-f]+("\])$', r'\g<1>' + 'a' * 64 + r'\2', config)
        assert pin != config
        pinned = plan(root, pin)
        assert changed_targets(baseline, pinned) == {'KnitPhotos'}
        assert changed_targets(baseline, pinned, 'sourcePolicyHash') == {'KnitPhotos'}
        security = config.replace('cross-source-verification = "opportunistic"', 'cross-source-verification = "off"')
        assert security != config
        assert changed_targets(baseline, plan(root, security)) == all_targets
        # A generated or ignored file must not become a builder input.
        with NamedTemporaryFile(dir='scripts', prefix='identity-fixture-', suffix='.pyc') as generated:
            generated.write(b'generated bytecode fixture')
            generated.flush()
            assert changed_targets(baseline, plan(root, config)) == set()
        # Reporting changes must not force a new release generation.
        for report in ('ci_summary.py', 'cache_metrics.py', 'build_diagnostics.py'):
            path = Path('scripts') / report
            original = path.read_bytes()
            try:
                path.write_bytes(original + b'\n# reporting fixture\n')
                updated = plan(root, config)
                assert updated['generation'] == baseline['generation'], report
            finally:
                path.write_bytes(original)
        # Artifact-producing code must still invalidate all affected variants.
        path = Path('scripts/optimize_zip.py')
        original = path.read_bytes()
        try:
            path.write_bytes(original + b'\n# package implementation fixture\n')
            updated = plan(root, config)
            assert changed_targets(baseline, updated) == all_targets
            assert changed_targets(baseline, updated, "patchProfileHash") == set()
        finally:
            path.write_bytes(original)
    print('input identity scope test passed')


if __name__ == '__main__':
    main()
