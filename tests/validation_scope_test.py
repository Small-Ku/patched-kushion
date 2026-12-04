import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import validation_scope as scope


class ValidationScopeTests(unittest.TestCase):
    def test_repository_only(self):
        for path in scope.REPOSITORY_ONLY:
            with self.subTest(path=path):
                self.assertFalse(scope.requires_patch_build([path]))
        for path in ("fdroid/releaseChannels.yml", "module/service.sh", "tests/new-test.sh", "docs/fdroid.md"):
            self.assertFalse(scope.requires_patch_build([path]))

    def test_patch_and_shared_inputs(self):
        for path in (
            "kushion-patches/patches/src/test/Test.kt", "branding/knit/recipes/tube.toml",
            "scripts/build-kushion-patches.sh", "scripts/prepare_knit_artwork.py",
            "scripts/knit_artwork.py", "scripts/kushion_patches.py",
            "pixi.toml", "pixi.lock", "mise.toml", "LICENSE", "NOTICE",
            ".github/actions/setup-toolchain/action.yml",
            ".github/actions/prepare-knit-artwork/action.yml",
            ".github/workflows/validate.yml", ".github/workflows/pipeline.yml",
            "scripts/validation_scope.py", "scripts/future_helper.py",
        ):
            with self.subTest(path=path):
                self.assertTrue(scope.requires_patch_build(["scripts/fdroid_sources.py", path]))
        self.assertTrue(scope.requires_patch_build([]))

    def test_manual_and_failure(self):
        with patch.object(scope, "changed_paths") as changed:
            self.assertTrue(scope.select("workflow_dispatch", "")[0])
            changed.assert_not_called()
            changed.side_effect = subprocess.CalledProcessError(1, "git")
            self.assertTrue(scope.select("push", "a" * 40)[0])
        self.assertTrue(scope.select("push", "0" * 40)[0])
        self.assertTrue(scope.select("push", "")[0])

    def test_exact_tree_diff_and_renames(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path.cwd()
            try:
                os.chdir(tmp)
                def git(*args):
                    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE).decode().strip()
                git("init", "-q")
                git("config", "user.name", "Test")
                git("config", "user.email", "test@example.invalid")
                git("config", "commit.gpgsign", "false")
                Path("kushion-patches").mkdir()
                Path("kushion-patches/input.kt").write_text("patch")
                git("add", ".")
                git("commit", "-qm", "base")
                base = git("rev-parse", "HEAD")
                Path("docs").mkdir()
                Path("docs/file with spaces.md").write_text("documentation")
                git("add", ".")
                git("commit", "-qm", "docs")
                docs = git("rev-parse", "HEAD")
                self.assertEqual(scope.changed_paths(base), ["docs/file with spaces.md"])
                self.assertFalse(scope.select("pull_request", base)[0])
                git("mv", "kushion-patches/input.kt", "docs/input.kt")
                git("commit", "-qm", "rename")
                self.assertEqual(set(scope.changed_paths(docs)), {"kushion-patches/input.kt", "docs/input.kt"})
                self.assertTrue(scope.select("push", base)[0])
                self.assertTrue(scope.select("pull_request", docs)[0])
            finally:
                os.chdir(previous)


    def test_fetch_only_missing_base_in_shallow_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path.cwd()
            try:
                source = Path(tmp) / "source"
                source.mkdir()
                os.chdir(source)
                def git(*args):
                    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE).decode().strip()
                git("init", "-q")
                git("config", "user.name", "Test")
                git("config", "user.email", "test@example.invalid")
                git("config", "commit.gpgsign", "false")
                Path("config.toml").write_text("old")
                git("add", ".")
                git("commit", "-qm", "base")
                base = git("rev-parse", "HEAD")
                Path("config.toml").write_text("new")
                git("commit", "-qam", "config")
                clone = Path(tmp) / "clone"
                git("clone", "--depth=1", source.as_uri(), str(clone))
                os.chdir(clone)
                self.assertEqual(git("rev-parse", "--is-shallow-repository"), "true")
                with self.assertRaises(subprocess.CalledProcessError):
                    git("cat-file", "-e", base)
                self.assertFalse(scope.select("push", base)[0])
                self.assertEqual(scope.changed_paths(base), ["config.toml"])
                self.assertEqual(git("rev-parse", "--is-shallow-repository"), "true")
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
