
import json
import base64
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fdroid_sources as f


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.repo = self.root / "repo"
        self.provenance = self.root / "provenance.json"
        self.config = self.root / "config.toml"
        self.config.write_text("""
config-version = 1
[fdroid]
max-repo-asset-size = 104857600
version-limit = 3
[apps.alpha]
package-name = "com.example.alpha"
[apps.alpha.build]
build-mode = "apk"
[apps.beta]
package-name = "com.example.beta"
[apps.beta.build]
build-mode = "apk"
[apps.ext]
package-name = "com.example.ext"
[apps.ext.release]
repository = "example/ext"
asset-patterns = ["*.apk"]
include-prereleases = true
certificates = ["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"]
""")
        self.enterContext(patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/self"}))
        self.identities = {}
        self.states = {}
        self.historical_configs = {}
        self.downloaded = []
        self.self_releases = []
        self.ext_releases = []
        self.enterContext(patch.object(f, "gh_json", side_effect=self.list_page))
        self.enterContext(patch.object(f, "download_asset", side_effect=self.download))
        self.enterContext(patch.object(f, "inspect_apk", side_effect=self.inspect))

    def asset(self, id, name, package, code, version, abi=(), size=200):
        self.identities[id] = [package, str(code), version, list(abi)]
        return {"id": id, "name": name, "size": size}

    def built(self, id, app, version, code, abi="arm64-v8a", size=200):
        return self.asset(id, f"{app}-morphe-v{version}-{abi}.apk",
                          "com.example." + app, code, str(version), (abi,), size)

    def release(self, tag, *assets, pre=False):
        result = {"tag_name": tag, "assets": list(assets), "prerelease": pre}
        # External releases do not use producer state; built fixtures do.
        rows = {}
        for asset in assets:
            package, code, version, abi = self.identities[asset["id"]]
            if package == "com.example.ext":
                continue
            digest = hashlib.sha256(json.dumps([asset["id"], self.identities[asset["id"]]]).encode()).hexdigest()
            rows[str(asset["id"])] = dict(mode="apk", target="arbitrary-target", packageName=package,
                version=version, assetId=asset["id"], assetName=asset["name"], sha256=digest, releaseTag=tag)
        if rows:
            state_id = 10000 + int(tag)
            self.states[state_id] = dict(schemaVersion=1, releaseTag=tag, artifactsByInputId=rows)
            result["assets"].append({"id":state_id,"name":"patched-kushion-build-state.json"})
        return result

    def list_page(self, endpoint, *, token_env):
        if "/contents/config.toml?ref=" in endpoint:
            tag = endpoint.rsplit("=", 1)[1]
            return {"content": base64.b64encode(self.historical_configs[tag].encode()).decode()}
        releases = self.self_releases if "example/self/" in endpoint else self.ext_releases
        page = int(endpoint.rsplit("=", 1)[1])
        return releases[(page-1)*100:page*100]

    def download(self, asset, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        if asset.asset_id in self.states:
            destination.write_text(json.dumps(self.states[asset.asset_id]))
            return
        destination.write_text(json.dumps([asset.asset_id, self.identities[asset.asset_id]]))
        self.downloaded.append(asset.asset_id)

    def inspect(self, path):
        _, (package, code, version, abis) = json.loads(path.read_text())
        return f.ApkIdentity(package, code, version, "A"*64, f.file_sha256(path), tuple(abis))

    def sync(self, publication=None):
        f.sync_sources(self.config, self.repo, self.provenance, publication)
        return json.loads(self.provenance.read_text())["packages"]

    def test_independent_versions_abi_fallback_and_noop(self):
        # The newest version of beta is over the blob limit. Its valid versions
        # are older than a complete first API page of unrelated releases.
        self.self_releases = [
            self.release("105", self.built(10, "alpha", 10, 100),
                         self.built(9, "alpha", 9, 90),
                         self.built(8, "alpha", 8, 80),
                         self.built(7, "alpha", 7, 70),
                         self.built(99, "beta", 9, 90, size=104857601)),
            self.release("104", self.built(11, "alpha", 10, 101, "x86_64"),
                         self.built(12, "alpha", 10, 100)),
            *[self.release(str(n)) for n in range(103, 5, -1)],
            self.release("5", self.built(5, "beta", 5, 50)),
            self.release("4", self.built(4, "beta", 4, 40)),
            self.release("3", self.built(3, "beta", 3, 30)),
        ]
        self.ext_releases = [
            self.release("v9", self.asset(109, "ext.apk", "com.example.ext", 9, "9"), pre=True),
            self.release("v8", self.asset(108, "ext.apk", "com.example.ext", 8, "8"), pre=True),
            self.release("v7", self.asset(107, "ext.apk", "com.example.ext", 7, "7"), pre=True),
            self.release("v6", self.asset(106, "ext.apk", "com.example.ext", 6, "6", size=104857601)),
            self.release("v5", self.asset(105, "ext.apk", "com.example.ext", 5, "5")),
        ]
        self.assertTrue(f.probe_sources(self.config, self.provenance))
        rows = self.sync()
        self.assertEqual({r["assetId"] for r in rows}, {10, 11, 9, 8, 5, 4, 3, 109, 108, 105})
        self.assertEqual(set(self.downloaded), {10, 11, 9, 8, 5, 4, 3, 109, 108, 105})
        self.assertEqual(len(list(self.repo.glob("*.apk"))), 10)
        self.assertFalse(f.probe_sources(self.config, self.provenance))
        self.downloaded.clear()
        self.sync()
        self.assertEqual(self.downloaded, [])
        # A config change must trigger even when the release inventory is unchanged.
        self.config.write_text(self.config.read_text().replace("version-limit = 3", "version-limit = 2"))
        self.assertTrue(f.probe_sources(self.config, self.provenance))
        rows = self.sync()
        self.assertEqual({r["assetId"] for r in rows}, {10, 11, 9, 5, 4, 109, 105})
        self.assertFalse(f.probe_sources(self.config, self.provenance))


    def test_legacy_names_share_current_package_retention(self):
        self.self_releases = [
            self.release("5", self.built(5, "alpha", 5, 50),
                         self.asset(6, "oldalpha-morphe-v6-arm64-v8a.apk", "com.example.alpha", 60, "6", ("arm64-v8a",)),
                         self.asset(7, "oldalpha-morphe-v7-arm64-v8a.apk", "com.retired.alpha", 70, "7"),
                         self.asset(8, "oldalpha-morphe-v8-arm64-v8a.apk", "com.example.alpha", 80, "8", size=104857601)),
            self.release("4", self.asset(4, "oldalpha-morphe-v5-x86.apk", "com.example.alpha", 51, "5", ("x86",)),
                         self.asset(3, "oldalpha-morphe-v4-arm64-v8a.apk", "com.example.alpha", 40, "4", ("arm64-v8a",)),
                         self.built(2, "alpha", 3, 30)),
        ]
        self.ext_releases = [self.release("v1", self.asset(101, "ext.apk", "com.example.ext", 1, "1"))]
        # Legacy metadata uses the release-tag config rather than a maintained
        # mapping to the current name. Renaming the current config again must
        # not change the selected APKs.
        for row in self.states[10004]["artifactsByInputId"].values():
            row.pop("packageName")
            row["target"] = "OldBrand"
            row.pop("version")
            row["arch"] = "x86" if row["assetId"] == 4 else "arm64-v8a"
        self.historical_configs["4"] = '[apps.OldBrand]\npackage-name="com.example.alpha"\n[apps.OldBrand.build]\nbuild-mode="apk"'
        rows = self.sync()
        self.assertEqual({r["assetId"] for r in rows}, {3, 4, 5, 6, 101})
        self.assertNotIn(8, self.downloaded)
        self.assertNotIn(2, self.downloaded)
        self.assertFalse(f.probe_sources(self.config, self.provenance))
        self.config.write_text(self.config.read_text().replace("apps.alpha", "apps.thirdbrand"))
        self.assertEqual({r["assetId"] for r in self.sync()}, {3, 4, 5, 6, 101})

    def test_metadata_cannot_target_another_active_package(self):
        self.self_releases = [self.release("1", self.asset(1, "oldalpha-morphe-v1-arm64-v8a.apk", "com.example.beta", 1, "1"))]
        self.states[10001]["artifactsByInputId"]["1"]["packageName"] = "com.example.alpha"
        with self.assertRaisesRegex(f.SourceError, "expected package"):
            self.sync()

    def test_missing_metadata_inspects_actual_identity(self):
        self.self_releases = [{"tag_name":"1", "assets":[self.asset(1,"opaque.apk","com.example.alpha",1,"1")] }]
        self.ext_releases = [self.release("v1", self.asset(101,"ext.apk","com.example.ext",1,"1"))]
        rows = self.sync()
        self.assertEqual({r["assetId"] for r in rows}, {1,101})
        self.assertEqual(self.downloaded.count(1),1)

    def test_verified_fallback_hints_are_reused_and_pruned(self):
        # This old APK is outside the retained versions, so its bytes are not
        # cached in the F-Droid repo. Only the verified identity hint persists.
        old = self.asset(1, "opaque.apk", "com.example.alpha", 1, "1")
        old["digest"] = "sha256:" + hashlib.sha256(json.dumps([1,self.identities[1]]).encode()).hexdigest()
        self.self_releases = [self.release("5", self.built(5,"alpha",5,5), self.built(4,"alpha",4,4), self.built(3,"alpha",3,3)),
                              {"tag_name":"1","assets":[old]}]
        self.ext_releases = [self.release("v1",self.asset(101,"ext.apk","com.example.ext",1,"1"))]
        self.assertEqual({r["assetId"] for r in self.sync()}, {3,4,5,101})
        self.assertIn(1,self.downloaded)
        self.assertEqual(json.loads(self.provenance.read_text())["verifiedIdentityHints"], {old["digest"]:["com.example.alpha","1"]})
        self.downloaded.clear()
        self.sync()
        self.assertEqual(self.downloaded,[])
        self.self_releases.pop()
        self.sync()
        self.assertEqual(json.loads(self.provenance.read_text())["verifiedIdentityHints"], {})

    def test_wrong_state_digest_rejected(self):
        self.self_releases = [self.release("1", self.built(1,"alpha",1,1))]
        self.states[10001]["artifactsByInputId"]["1"]["sha256"] = "B"*64
        with self.assertRaisesRegex(f.SourceError, "digest mismatch"):
            self.sync()

    def test_handoff_preserves_verified_older_versions_when_listing_fails(self):
        self.self_releases = [
            self.release("3", self.built(3, "alpha", 3, 30)),
            self.release("2", self.built(2, "alpha", 2, 20)),
            self.release("1", self.built(1, "beta", 1, 10)),
        ]
        self.ext_releases = [
            self.release("v1", self.asset(101, "ext.apk", "com.example.ext", 1, "1")),
        ]
        self.sync()
        self.downloaded.clear()
        publication = self.root / "publication.json"
        self.built(4, "alpha", 4, 40)
        publication.write_text(json.dumps({
            "schemaVersion": 1, "repository": "example/self", "releaseTag": "4",
            "assets": [
                {"target": "alpha", "version": "4", "arch": "arm64-v8a", "mode": "apk",
                 "assetId": 4, "assetName": "alpha-morphe-v4-arm64-v8a.apk", "size": 200},
            ],
        }))
        def list_with_failure(endpoint, *, token_env):
            if "example/self/" in endpoint:
                raise f.SourceError("listing unavailable")
            return self.list_page(endpoint, token_env=token_env)
        with patch.object(f, "gh_json", side_effect=list_with_failure):
            rows = self.sync(publication)
        self.assertEqual({r["assetId"] for r in rows}, {1, 2, 3, 4, 101})
        self.assertEqual(self.downloaded, [4])
        self.assertNotIn("patched-kushion", json.loads(self.provenance.read_text())["selectionDigests"])
        self.assertTrue(f.probe_sources(self.config, self.provenance))


class MicroGPackageMigrationTest(unittest.TestCase):
    def test_release_channels_preserve_independent_signed_packages(self):
        config = f.load_config(Path(__file__).resolve().parents[1] / "config.toml")
        sources = {source["name"]: source for source in config["source"]}
        legacy = sources["MicroG-RE"]
        current = sources["Morphe-MicroG"]
        def release(version, entries, pre=False):
            return {"tag_name": version, "prerelease": pre,
                    "assets": [{"id": id, "name": name, "size": size}
                               for id, name, size in entries]}
        # The new stable release is from the same upstream repository but a
        # different Android package; icon/noicon and prerelease are not aliases.
        releases = [
            release("8.0.1-dev.1", [(948282293, "microg-8.0.1-dev.1-icon-arm64-v8a.apk", 47358705)], True),
            release("8.0.0", [
                (940453605, "microg-8.0.0-icon-arm64-v8a.apk", 47358705),
                (940453609, "microg-8.0.0-icon-armeabi-v7a.apk", 45126401),
                (940453604, "microg-8.0.0-noicon-arm64-v8a.apk", 47358705),
                (940453608, "microg-8.0.0-noicon.apk", 90000000),  # reject even if under size cap
                (940453950, "microg-8.0.0.apk", 117881389),
            ]),
            release("7.6.2", [
                (881400644, "microg-7.6.2-icon-arm64-v8a.apk", 46200000),
                (881400649, "microg-7.6.2-noicon-arm64-v8a.apk", 46200000),
            ]),
        ]
        with patch.object(f, "gh_json", return_value=releases):
            for source, ids in ((legacy, {881400644}), (current, {940453605, 940453609})):
                assets = f.matching_assets(source, max_repo_asset_size=config["max-repo-asset-size"],
                                           newest_release_only=True)
                self.assertEqual({asset.asset_id for asset in assets}, ids)
        cert = "0B6C9515AFB195FAC59601696BA0A7907A0B217CCF720B43148427CCF64343E7"
        old = f.ApkIdentity("app.revanced.android.gms", "255070343", "7.6.2", cert, "a"*64, ("arm64-v8a",))
        new = f.ApkIdentity("app.morphe.android.gms", "255070352", "8.0.0", cert, "b"*64, ("arm64-v8a",))
        f.validate_source_pins(legacy, old)
        f.validate_source_pins(current, new)
        with self.assertRaises(f.SourceError):
            f.validate_source_pins(legacy, new)
        with self.assertRaises(f.SourceError):
            f.validate_source_pins(current, old)
        with self.assertRaises(f.SourceError):
            f.validate_source_pins(current, f.replace(new, certificate_sha256="0"*64))


if __name__ == "__main__":
    unittest.main()
