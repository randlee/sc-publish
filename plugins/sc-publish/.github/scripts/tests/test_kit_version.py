"""The kit version check runs only for a repository that declares it.

The kit remote is a local bare repository, so no test touches the network.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
CHECK = "bash .github/scripts/kit_version.sh"

# A minimal installer with install.py's contract: copy files/ into the
# consumer; --dry-run prints a unified-diff header per changed file and exits 1.
STUB_INSTALLER = '''\
import argparse, shutil, sys
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--dry-run", action="store_true")
parser.add_argument("--input", required=True)
parser.add_argument("consumer", type=Path)
args = parser.parse_args()
source = Path(__file__).parent / "files"
changed = False
for path in sorted(p for p in source.rglob("*") if p.is_file()):
    relative = path.relative_to(source)
    target = args.consumer / relative
    if target.exists() and target.read_bytes() == path.read_bytes():
        continue
    changed = True
    if args.dry_run:
        print(f"--- consumer/{relative}\\n+++ sc-publish/{relative}")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        print(f"copied {relative}")
sys.exit(1 if args.dry_run and changed else 0)
'''


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def kit_remote(tmp_path: Path, releases: dict[str, str]) -> tuple[Path, dict[str, str]]:
    """A bare kit repository with one commit per tag; returns tag -> commit."""
    work = tmp_path / "kit-work"
    git(tmp_path, "init", "-q", str(work))
    git(work, "config", "user.email", "kit@example.invalid")
    git(work, "config", "user.name", "kit")
    write(work / "plugins/sc-publish/install.py", STUB_INSTALLER)
    commits = {}
    for tag, content in releases.items():
        write(work / "plugins/sc-publish/files/.github/vendored.txt", content)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", tag)
        git(work, "tag", "-a", tag, "-m", tag)
        commits[tag] = git(work, "rev-parse", "HEAD")
    if not releases:
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "untagged")
    bare = tmp_path / "kit.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    return bare, commits


def consumer(tmp_path: Path, remote: Path, *, pin: str, vendored: str, declared: bool) -> Path:
    root = tmp_path / "consumer"
    shutil.copytree(PACKAGE_ROOT / ".github/scripts", root / ".github/scripts",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    write(root / ".github/vendored.txt", vendored)
    write(root / "release/sc-publish-pin.toml",
          f'[sc-publish]\nrepository = "{remote}"\n# kept comment\nrevision = "{pin}"\n')
    write(root / "release/install.json", "{}\n")
    write(root / "release/publish-preflight.toml", "schema_version = 1\n" + (
        f'[[checks]]\nid = "kit-version"\ndescription = "kit version"\nrun = "{CHECK}"\n'
        if declared else ""))
    git(tmp_path, "init", "-q", str(root))
    git(root, "config", "user.email", "consumer@example.invalid")
    git(root, "config", "user.name", "consumer")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "consumer")
    return root


def preflight(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", ".github/scripts/run-consumer-preflight.sh"], cwd=root,
                          text=True, capture_output=True, check=False)


def upgrade(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", ".github/scripts/kit_version.sh", "--upgrade"], cwd=root, text=True,
                          capture_output=True, check=False,
                          env={**os.environ, "SC_PUBLISH_INPUT": str(root / "release/install.json")})


def test_a_repository_that_does_not_declare_the_check_is_unchanged(tmp_path: Path) -> None:
    remote, _ = kit_remote(tmp_path, {"v0.1.0": "new\n"})
    root = consumer(tmp_path, remote, pin="0" * 40, vendored="old\n", declared=False)
    result = preflight(root)
    assert result.returncode == 0, result.stderr
    assert "kit_version" not in result.stdout + result.stderr
    kit_callers = [
        path for pattern in (".github/workflows/*.yml", ".github/scripts/*.sh", "release/*.j2")
        for path in PACKAGE_ROOT.glob(pattern)
        if path.name != "kit_version.sh" and "kit_version" in path.read_text(encoding="utf-8")
    ]
    assert kit_callers == []


def test_a_pin_at_the_newest_tag_passes(tmp_path: Path) -> None:
    remote, commits = kit_remote(tmp_path, {"v0.9.0": "a\n", "v0.10.0": "b\n"})
    root = consumer(tmp_path, remote, pin=commits["v0.10.0"], vendored="b\n", declared=True)
    result = preflight(root)
    assert result.returncode == 0, result.stderr
    assert f"pin matches v0.10.0 ({commits['v0.10.0']})" in result.stdout


def test_a_pin_behind_the_newest_tag_fails_without_changing_anything(tmp_path: Path) -> None:
    remote, commits = kit_remote(tmp_path, {"v0.1.0": "a\n", "v0.2.0": "b\n"})
    root = consumer(tmp_path, remote, pin=commits["v0.1.0"], vendored="a\n", declared=True)
    result = preflight(root)
    assert result.returncode == 1
    assert (f"pinned {commits['v0.1.0']}, latest v0.2.0 ({commits['v0.2.0']}): "
            "run kit_version.sh --upgrade") in result.stderr
    assert git(root, "status", "--porcelain") == ""


def test_a_kit_with_no_release_tag_fails_with_a_clear_message(tmp_path: Path) -> None:
    remote, _ = kit_remote(tmp_path, {})
    root = consumer(tmp_path, remote, pin="0" * 40, vendored="a\n", declared=True)
    result = preflight(root)
    assert result.returncode == 1
    assert "has no vX.Y.Z tag yet" in result.stderr
    assert git(root, "status", "--porcelain") == ""


def test_upgrade_installs_the_newest_tag_names_overwritten_files_and_rewrites_the_pin(tmp_path: Path) -> None:
    remote, commits = kit_remote(tmp_path, {"v0.1.0": "a\n", "v0.2.0": "b\n"})
    root = consumer(tmp_path, remote, pin=commits["v0.1.0"], vendored="locally edited\n", declared=True)
    result = upgrade(root)
    assert result.returncode == 0, result.stderr
    assert "kit_version: overwrote .github/vendored.txt with the v0.2.0 copy" in result.stderr
    assert "upgraded to v0.2.0" in result.stdout
    assert (root / ".github/vendored.txt").read_text(encoding="utf-8") == "b\n"
    assert (root / "release/sc-publish-pin.toml").read_text(encoding="utf-8") == (
        f'[sc-publish]\nrepository = "{remote}"\n# kept comment\nrevision = "{commits["v0.2.0"]}"\n')
    assert preflight(root).returncode == 0

    again = upgrade(root)
    assert again.returncode == 0, again.stderr
    assert "already at v0.2.0" in again.stdout
    assert "overwrote" not in again.stderr


def test_upgrade_without_install_input_fails(tmp_path: Path) -> None:
    remote, commits = kit_remote(tmp_path, {"v0.1.0": "a\n"})
    root = consumer(tmp_path, remote, pin="0" * 40, vendored="a\n", declared=True)
    env = {key: value for key, value in os.environ.items() if key != "SC_PUBLISH_INPUT"}
    result = subprocess.run(["bash", ".github/scripts/kit_version.sh", "--upgrade"], cwd=root,
                            text=True, capture_output=True, check=False, env=env)
    assert result.returncode == 1
    assert "--upgrade needs SC_PUBLISH_INPUT" in result.stderr
    assert git(root, "status", "--porcelain") == ""


def test_upgrade_with_the_real_installer_replaces_this_script_safely(tmp_path: Path) -> None:
    """The new tag's kit_version.sh is longer; bash must not read the new bytes mid-run."""
    import importlib.util
    import json

    import pytest

    if not (PACKAGE_ROOT / "install.py").is_file():
        pytest.skip("source installer integration")
    if importlib.util.find_spec("sc_compose") is None:
        pytest.skip("sc-compose bindings are not provisioned in this environment")
    spec = importlib.util.spec_from_file_location("kit_install_tests", Path(__file__).parent / "test_install.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    values = module.InstallValuesTests.valid_values()

    work = tmp_path / "kit-work"
    shutil.copytree(PACKAGE_ROOT, work / "plugins/sc-publish",
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    git(tmp_path, "init", "-q", str(work))
    git(work, "config", "user.email", "kit@example.invalid")
    git(work, "config", "user.name", "kit")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "v0.1.0")
    git(work, "tag", "-a", "v0.1.0", "-m", "v0.1.0")
    old = git(work, "rev-parse", "HEAD")
    script = work / "plugins/sc-publish/.github/scripts/kit_version.sh"
    lines = script.read_text(encoding="utf-8").splitlines(keepends=True)
    script.write_text(lines[0] + "".join(f"# added header line {n}\n" for n in range(40)) + "".join(lines[1:]),
                      encoding="utf-8")
    git(work, "commit", "-q", "-am", "v0.2.0")
    git(work, "tag", "-a", "v0.2.0", "-m", "v0.2.0")
    new = git(work, "rev-parse", "HEAD")
    remote = tmp_path / "kit.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(remote))

    root = tmp_path / "consumer"
    root.mkdir()
    install_json = tmp_path / "install.json"
    install_json.write_text(json.dumps(values), encoding="utf-8")
    git(work, "checkout", "-q", "v0.1.0")
    subprocess.run([sys.executable, str(work / "plugins/sc-publish/install.py"), "--input", str(install_json),
                    str(root)], check=True, capture_output=True, text=True)
    write(root / "release/sc-publish-pin.toml", f'[sc-publish]\nrepository = "{remote}"\nrevision = "{old}"\n')
    result = subprocess.run(
        ["bash", ".github/scripts/kit_version.sh", "--upgrade"], cwd=root, text=True, capture_output=True,
        check=False, env={**os.environ, "SC_PUBLISH_INPUT": str(install_json),
                          "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "syntax error" not in result.stderr
    assert "kit_version: overwrote .github/scripts/kit_version.sh with the v0.2.0 copy" in result.stderr
    assert (root / ".github/scripts/kit_version.sh").read_text(encoding="utf-8") == (
        git(work, "show", "v0.2.0:plugins/sc-publish/.github/scripts/kit_version.sh") + "\n")
    assert f'revision = "{new}"' in (root / "release/sc-publish-pin.toml").read_text(encoding="utf-8")
