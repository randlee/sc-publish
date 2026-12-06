"""Exercise kit-owned prerelease tag policy using only temporary Git repos."""

import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "prerelease_tag.py"
spec = importlib.util.spec_from_file_location("prerelease_tag", SCRIPT)
tag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tag)


class PrereleaseTagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work = self.root / "work"
        self.remote = self.root / "remote.git"
        self.work.mkdir()
        subprocess.run(
            ["git", "init", "-q", "--initial-branch=feature/test", str(self.work)],
            check=True,
        )
        subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "tag.gpgsign", "false")
        self.write(
            "release/publish-artifacts.toml",
            """[project]
workspace_toml = "Cargo.toml"
[prerelease]
tag_prefix = "prerelease/v"
protected_branches = ["develop", "main"]
[[python_packages]]
manifest = "crates/binding/pyproject.toml"
""",
        )
        self.write(
            "Cargo.toml",
            '[workspace]\nmembers = ["crates/*"]\n[workspace.package]\nversion = "1.2.3"\n',
        )
        self.write(
            "crates/core/Cargo.toml",
            '[package]\nname = "core-example"\nversion.workspace = true\n',
        )
        self.write(
            "crates/binding/Cargo.toml",
            '[package]\nname = "binding-example"\nversion.workspace = true\n[dependencies]\ncore-example = { path = "../core", version = "1.2.3" }\n',
        )
        self.write(
            "crates/binding/pyproject.toml",
            '[project]\nname = "example-binding"\nversion = "1.2.3"\n',
        )
        self.write(
            "Cargo.lock",
            'version = 4\n\n[[package]]\nname = "core-example"\nversion = "1.2.3"\n\n[[package]]\nname = "binding-example"\nversion = "1.2.3"\n',
        )
        self.git("add", ".")
        self.git("commit", "-m", "source")
        self.git("remote", "add", "origin", str(self.remote))

    def write(self, name, data):
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)

    def git(self, *args):
        return subprocess.run(
            [
                "git",
                "-C",
                str(self.work),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def test_dry_run_is_non_mutating_and_dirty_tree_is_refused(self):
        before = self.git("rev-parse", "HEAD")
        self.assertEqual(tag.main(["--dry-run"], root=self.work), 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.write("untracked.rs", "code")
        with self.assertRaisesRegex(tag.TagError, "DIRTY_TREE"):
            tag.main(["--dry-run"], root=self.work)

    def test_workspace_manifest_defaults_to_root_cargo_toml(self):
        manifest = self.work / "release/publish-artifacts.toml"
        manifest.write_text(
            manifest.read_text().replace('workspace_toml = "Cargo.toml"\n', "")
        )
        self.assertEqual(tag.workspace_version(self.work), "1.2.3")

    def test_nonmember_dependency_version_is_preserved(self):
        manifest = self.work / "crates/binding/Cargo.toml"
        manifest.write_text(
            manifest.read_text()
            + 'other = { path = "../../external", version = "1.2.3" }\n'
        )
        tag.apply_patch_bump(self.work, "1.2.3", "1.2.4")
        self.assertIn(
            'other = { path = "../../external", version = "1.2.3" }',
            manifest.read_text(),
        )

    def test_table_form_member_dependency_refuses_without_partial_edits(self):
        manifest = self.work / "crates/binding/Cargo.toml"
        manifest.write_text(
            '[package]\nname = "binding-example"\nversion.workspace = true\n[dependencies.core-example]\npath = "../core"\nversion = "1.2.3"\n'
        )
        before = (self.work / "Cargo.toml").read_text()
        with self.assertRaisesRegex(tag.TagError, "member path dependency"):
            tag.apply_patch_bump(self.work, "1.2.3", "1.2.4")
        self.assertEqual((self.work / "Cargo.toml").read_text(), before)

    def test_failed_bump_validation_does_not_write_partial_versions(self):
        self.write(
            "crates/binding/pyproject.toml",
            '[project]\nname = "example-binding"\nversion = "9.0.0"\n',
        )
        original = (self.work / "Cargo.toml").read_text()
        with self.assertRaisesRegex(tag.TagError, "LOCKSTEP_EDIT"):
            tag.apply_patch_bump(self.work, "1.2.3", "1.2.4")
        self.assertEqual((self.work / "Cargo.toml").read_text(), original)

    def test_unrelated_local_lock_version_is_not_changed(self):
        lock = self.work / "Cargo.lock"
        lock.write_text(
            lock.read_text()
            + '\n[[package]]\nname = "other-local"\nversion = "1.2.3"\n'
        )
        tag.apply_patch_bump(self.work, "1.2.3", "1.2.4")
        self.assertIn('name = "other-local"\nversion = "1.2.3"', lock.read_text())

    def test_collision_patch_bumps_and_pushes_branch_and_tag(self):
        self.assertEqual(
            tag.main(
                [],
                root=self.work,
                remote_tag_lister=lambda _: {"prerelease/v1.2.3"},
                registry_published=lambda _: False,
            ),
            0,
        )
        refs = subprocess.check_output(
            ["git", "--git-dir", str(self.remote), "show-ref"], text=True
        )
        self.assertIn("refs/tags/prerelease/v1.2.4", refs)
        self.assertIn("refs/heads/", refs)
        for name in (
            "Cargo.toml",
            "Cargo.lock",
            "crates/binding/Cargo.toml",
            "crates/binding/pyproject.toml",
        ):
            self.assertIn("1.2.4", (self.work / name).read_text())


if __name__ == "__main__":
    unittest.main()
