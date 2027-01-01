import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fdroid_store as store
import app_catalog
import fdroid_sources


def png(color):
    output = io.BytesIO()
    Image.new("RGBA", (192, 192), color).save(output, format="PNG")
    return output.getvalue()


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.provenance = self.root / "provenance.json"
        self.catalog = store.load_store()
        self.artwork = self.root / "artwork"

    def write_provenance(self, packages):
        self.provenance.write_text(json.dumps({"schemaVersion": 4, "packages": packages}), encoding="utf-8")

    def test_catalog_covers_current_config(self):
        config = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        configured = {app["package-name"] for app in config["apps"].values()}
        self.assertLessEqual(set(self.catalog), configured)
        self.assertLessEqual({
            "de.kwoo.shion.youtube", "de.kwoo.shion.music", "de.kwoo.shion.photos",
            "de.kwoo.shion.instagram", "de.kwoo.shion.messenger",
            "app.revanced.android.gms", "app.morphe.android.gms", "io.nekohasekai.sfa",
        }, set(self.catalog))
        for entry in self.catalog.values():
            self.assertLessEqual(len(entry["summary"]), 80)

    def test_stage_verify_and_replace(self):
        package = "de.kwoo.shion.music"
        external = "io.nekohasekai.sfa"
        absent = "de.kwoo.shion.youtube"
        self.write_provenance([{"packageName": package}, {"packageName": external}])
        icon = self.artwork / "resources/knit/music/res/mipmap-xxxhdpi/knit_launcher.png"
        icon.parent.mkdir(parents=True)
        icon.write_bytes(png("red"))
        external_png = png("blue")
        self.catalog[external]["icon-sha256"] = hashlib.sha256(external_png).hexdigest()
        with patch.object(store, "load_store", return_value=self.catalog):
            def fetch(url):
                self.assertEqual(url, self.catalog[external]["icon-url"])
                return external_png
            store.stage(self.repo, self.provenance, self.artwork, fetch)
            self.assertFalse((self.repo / absent).exists())
            self.assertRaises(ValueError, store.icon_bytes, self.catalog[external], self.artwork, lambda _: b"wrong")
            index = {"packages": {}}
            for p in (package, external):
                path = self.repo / p / store.LOCALE / "icon.png"
                old = path.with_name("icon_old.png")
                old.write_bytes(path.read_bytes())
            store.stage(self.repo, self.provenance, self.artwork, fetch)
            for p in (package, external):
                path = self.repo / p / store.LOCALE / "icon.png"
                self.assertFalse(path.with_name("icon_old.png").exists())
                data = path.read_bytes()
                alias = path.with_name("icon_fixture.png")
                alias.write_bytes(data)
                entry = self.catalog[p]
                index["packages"][p] = {"metadata": {
                    "summary": {store.LOCALE: entry["summary"]},
                    "description": {store.LOCALE: entry["description"]},
                    "categories": entry["categories"],
                    "icon": {store.LOCALE: {"name": "/" + alias.relative_to(self.repo).as_posix(),
                                           "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}},
                }}
            index_path = self.repo / "index-v2.json"
            index_path.write_text(json.dumps(index), encoding="utf-8")
            store.verify(self.repo, self.provenance)
            (self.repo / package / store.LOCALE / "icon_fixture.png").write_bytes(b"wrong")
            self.assertRaises(ValueError, store.verify, self.repo, self.provenance)

    @unittest.skipIf(os.name == "nt", "fdroidserver graphic ingestion uses POSIX paths")
    def test_fdroidserver_graphic_ingestion(self):
        from fdroidserver import index, metadata, update

        package = "de.kwoo.shion.music"
        self.write_provenance([{"packageName": package}])
        icon = self.artwork / "resources/knit/music/res/mipmap-xxxhdpi/knit_launcher.png"
        icon.parent.mkdir(parents=True)
        icon.write_bytes(png("red"))
        entry = self.catalog[package]
        app = metadata.App()
        app.update({
            "id": package, "Name": "KnitMusic",
            "Summary": entry["summary"], "Description": entry["description"],
            "Categories": entry["categories"],
        })
        for _ in range(2):
            store.stage(self.repo, self.provenance, self.artwork)
            with contextlib.chdir(self.root):
                update.ingest_screenshots_from_repo_dir({package: app})
                app_meta = index.package_metadata(app, "repo")
            (self.repo / "index-v2.json").write_text(json.dumps({
                "packages": {package: {"metadata": app_meta}}
            }), encoding="utf-8")
            store.verify(self.repo, self.provenance)

    def test_metadata_from_both_generators(self):
        import yaml
        metadata = self.root / "metadata"
        config = ROOT / "config.toml"
        app_catalog.write_metadata(app_catalog.load_apps(config), metadata, "example/repo")
        sources = fdroid_sources.load_config(config)["source"]
        self.write_provenance([
            {"source": source["name"], "packageName": next(iter(source["package-certificates"])),
             "versionName": "1", "versionCode": 1, "prerelease": False}
            for source in sources if source["repository"] != "@self"
        ])
        fdroid_sources.write_source_metadata(config, self.provenance, metadata)
        for package, entry in self.catalog.items():
            actual = yaml.safe_load((metadata / (package + ".yml")).read_text(encoding="utf-8"))
            self.assertEqual(actual["Summary"], entry["summary"])
            self.assertTrue(actual["Description"].startswith(entry["description"]))
            self.assertEqual(actual["Categories"], entry["categories"])
        self.assertIn("Morphe NOTICE", (metadata / "de.kwoo.shion.music.yml").read_text(encoding="utf-8"))
        self.assertNotIn("Morphe NOTICE", (metadata / "de.kwoo.shion.photos.yml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
