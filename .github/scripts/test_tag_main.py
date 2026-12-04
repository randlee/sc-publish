"""tag_main.py tags main as the next vX.Y.Z; the remote is a local bare repository."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "tag_main.py"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class TagMainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        self.remote = base / "kit.git"
        git(base, "init", "-q", "--bare", str(self.remote))
        self.clone = base / "clone"
        git(base, "clone", "-q", str(self.remote), str(self.clone))
        git(self.clone, "config", "user.email", "ci@example.invalid")
        git(self.clone, "config", "user.name", "ci")
        self.commit("first")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def commit(self, message: str) -> None:
        git(self.clone, "commit", "-q", "--allow-empty", "-m", message)

    def run_script(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(SCRIPT), str(self.clone)], text=True,
                              capture_output=True, check=False)

    def remote_tags(self) -> list[str]:
        return git(self.remote, "tag", "--list").split()

    def test_first_release_is_v0_1_0_and_points_at_head(self) -> None:
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pushed v0.1.0", result.stdout)
        self.assertEqual(self.remote_tags(), ["v0.1.0"])
        self.assertEqual(git(self.remote, "rev-parse", "v0.1.0^{commit}"), git(self.clone, "rev-parse", "HEAD"))
        self.assertEqual(git(self.remote, "cat-file", "-t", "v0.1.0"), "tag")

    def test_next_release_raises_the_patch_of_the_newest_tag(self) -> None:
        git(self.clone, "tag", "v0.9.3")
        git(self.clone, "tag", "v0.10.1")
        git(self.clone, "tag", "v0.10.1-rc1")
        self.commit("second")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remote_tags(), ["v0.10.2"])

    def test_an_already_tagged_head_is_left_alone(self) -> None:
        git(self.clone, "tag", "v0.3.0")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already v0.3.0", result.stdout)
        self.assertEqual(self.remote_tags(), [])


if __name__ == "__main__":
    unittest.main()
