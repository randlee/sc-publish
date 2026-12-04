"""The publish-list comparison runs only for a repository that declares it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
CHECK = "python3 .github/scripts/check_publish_plan.py --manifest release/publish-artifacts.toml"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def consumer(tmp_path: Path, *, listed: list[str], crates: dict[str, bool], declared: bool,
             bins: dict[str, list[str]] | None = None, extra_manifest: str = "") -> Path:
    """A consumer repository with a fake `cargo metadata`."""
    root = tmp_path / "consumer"
    shutil.copytree(PACKAGE_ROOT / ".github/scripts", root / ".github/scripts",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    write(root / "Cargo.toml", "[workspace]\n")
    packages = []
    for name, publish in crates.items():
        write(root / name / "Cargo.toml", f'[package]\nname = "{name}"\n')
        packages.append({"name": name, "manifest_path": str((root / name / "Cargo.toml").resolve()),
                         "publish": None if publish else [],
                         "targets": [{"name": b, "kind": ["bin"]} for b in (bins or {}).get(name, [])]})
    write(root / "metadata.json", json.dumps({"packages": packages}))
    write(root / "bin/cargo", f'#!/bin/sh\ncat "{root / "metadata.json"}"\n')
    (root / "bin/cargo").chmod(0o755)
    write(root / "release/publish-artifacts.toml", "".join(
        f'[[crates]]\nartifact = "{name}"\npackage = "{name}"\ncargo_toml = "{name}/Cargo.toml"\n'
        f"publish = true\npublish_order = {order}\n"
        for order, name in enumerate(listed, start=1)) + extra_manifest)
    write(root / "release/publish-preflight.toml", "schema_version = 1\n" + (
        f'[[checks]]\nid = "publish-list"\ndescription = "publish list"\nrun = "{CHECK}"\n'
        if declared else ""))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


def preflight(root: Path) -> subprocess.CompletedProcess[str]:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return subprocess.run(
        ["bash", ".github/scripts/run-consumer-preflight.sh"], cwd=root, text=True,
        capture_output=True, check=False,
        env={**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}"},
    )


def test_a_repository_that_does_not_declare_the_check_is_unchanged(tmp_path: Path) -> None:
    root = consumer(tmp_path, listed=["held"], crates={"held": False, "new": True}, declared=False)
    result = preflight(root)
    assert result.returncode == 0, result.stderr
    assert "publish list" not in result.stdout + result.stderr
    kit_callers = [
        path for pattern in (".github/workflows/*.yml", ".github/scripts/*.sh", "release/*.j2")
        for path in PACKAGE_ROOT.glob(pattern)
        if "check_publish_plan" in path.read_text(encoding="utf-8")
    ]
    # The kit runs it only in release.yml's asset mode, which the manifest must enable.
    assert [path.name for path in kit_callers] == ["release.yml"]
    calls = [line for line in kit_callers[0].read_text(encoding="utf-8").splitlines()
             if "check_publish_plan" in line]
    assert calls and all("--asset-dir" in line for line in calls)


def test_a_declared_check_fails_with_the_difference(tmp_path: Path) -> None:
    root = consumer(tmp_path, listed=["kept", "held"],
                    crates={"kept": True, "held": False, "new": True}, declared=True)
    write(root / "binding/pyproject.toml",
          '[build-system]\nbuild-backend = "maturin"\n[project]\nname = "binding"\n')
    write(root / "private/pyproject.toml",
          '[build-system]\nbuild-backend = "maturin"\n[project]\nname = "private"\n'
          'classifiers = ["Private :: Do Not Upload"]\n')
    result = preflight(root)
    assert result.returncode != 0
    assert "publishable crate missing from the publish list: new" in result.stderr
    assert "crate in the publish list is not publishable: held" in result.stderr
    assert "maturin project missing from the publish list: binding" in result.stderr
    assert "private" not in result.stderr


def test_a_declared_check_passes_a_matching_list(tmp_path: Path) -> None:
    root = consumer(tmp_path, listed=["kept"], crates={"kept": True, "held": False}, declared=True)
    result = preflight(root)
    assert result.returncode == 0, result.stderr
    assert "ok: the publish list matches" in result.stdout


RELEASE = """
[project]
name = "tool"
archive_prefix = "tool"
description = "d"
homepage = "https://example.invalid"
license = "MIT"
[[release_binaries]]
name = "tool"
[[release_targets]]
target = "x86_64-unknown-linux-gnu"
os = "ubuntu-latest"
archive = "tar.gz"
[[release_targets]]
target = "x86_64-pc-windows-msvc"
os = "windows-latest"
archive = "zip"
[[python_packages]]
artifact = "binding"
package = "binding"
manifest = "binding/pyproject.toml"
module = "binding"
publish = true
[[python_distributions]]
name = "binding"
source = "binding"
cargo_manifest = "binding/Cargo.toml"
sdist = true
wheels = ["ubuntu-latest", "macos-latest"]
"""
OPT_IN = "[publish_plan]\nverify_collected_assets = true\n"
MATURIN = '[build-system]\nbuild-backend = "maturin"\n[project]\nname = "binding"\n'


def release_consumer(tmp_path: Path, *, opted_in: bool) -> Path:
    root = consumer(tmp_path, listed=["kept"], crates={"kept": True}, declared=True,
                    bins={"kept": ["tool"]}, extra_manifest=RELEASE + (OPT_IN if opted_in else ""))
    write(root / "binding/pyproject.toml", MATURIN)
    return root


def collected(root: Path, names: list[str]) -> Path:
    for name in names:
        write(root / "assets" / name, "")
    (root / "assets").mkdir(exist_ok=True)
    return root / "assets"


def check_assets(root: Path, asset_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", ".github/scripts/check_publish_plan.py", "--manifest",
         "release/publish-artifacts.toml", "--asset-dir", str(asset_dir)],
        cwd=root, text=True, capture_output=True, check=False)


def release_command(root: Path, *args: str) -> dict:
    result = subprocess.run(["python3", ".github/scripts/release_artifacts.py", *args, "--manifest",
                             "release/publish-artifacts.toml"], cwd=root, text=True,
                            capture_output=True, check=True)
    return json.loads(result.stdout)


MATCHING = ["tool_1.0.0_x86_64-unknown-linux-gnu.tar.gz", "tool_1.0.0_x86_64-pc-windows-msvc.zip",
            "binding-1.0.0-cp312-cp312-manylinux_2_28_x86_64.whl",
            "binding-1.0.0-cp312-cp312-macosx_11_0_arm64.whl", "binding-1.0.0.tar.gz"]


def test_the_build_matrices_are_the_publish_inventory(tmp_path: Path) -> None:
    root = release_consumer(tmp_path, opted_in=False)
    assert release_command(root, "release-target-matrix") == {"include": [
        {"target": "x86_64-unknown-linux-gnu", "os": "ubuntu-latest", "archive": "tar.gz"},
        {"target": "x86_64-pc-windows-msvc", "os": "windows-latest", "archive": "zip"}]}
    common = {"artifact": "binding", "name": "binding", "source": "binding",
              "pyproject": "binding/pyproject.toml", "cargo_manifest": "binding/Cargo.toml",
              "build_system": "maturin"}
    assert release_command(root, "python-wheel-matrix") == {"include": [
        {**common, "os": "ubuntu-latest"}, {**common, "os": "macos-latest"}]}
    assert release_command(root, "python-sdist-matrix") == {"include": [common]}


def test_asset_comparison_does_nothing_unless_the_manifest_enables_it(tmp_path: Path) -> None:
    root = release_consumer(tmp_path, opted_in=False)
    result = check_assets(root, collected(root, ["tool_1.0.0_aarch64-apple-darwin.tar.gz"]))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_enabled_asset_comparison_passes_the_planned_assets(tmp_path: Path) -> None:
    root = release_consumer(tmp_path, opted_in=True)
    result = check_assets(root, collected(root, MATCHING))
    assert result.returncode == 0, result.stderr
    assert "ok: the collected release assets match the publish plan" in result.stdout


def test_enabled_asset_comparison_reports_both_directions(tmp_path: Path) -> None:
    root = release_consumer(tmp_path, opted_in=True)
    names = [n for n in MATCHING if "windows" not in n and "macosx" not in n]
    names.append("tool_1.0.0_aarch64-apple-darwin.tar.gz")
    names.append("other-1.0.0-py3-none-any.whl")
    result = check_assets(root, collected(root, names))
    assert result.returncode != 0
    assert "release archive for x86_64-pc-windows-msvc.zip: planned 1, collected 0" in result.stderr
    assert "release archive not in the publish plan: tool_1.0.0_aarch64-apple-darwin.tar.gz" in result.stderr
    assert "wheels for binding: planned 2, collected 1" in result.stderr
    assert "wheels for other: planned 0, collected 1" in result.stderr


def test_zero_archives_are_a_valid_plan(tmp_path: Path) -> None:
    root = consumer(tmp_path, listed=["kept"], crates={"kept": True}, declared=True,
                    extra_manifest=OPT_IN)
    unchanged = subprocess.run(["python3", ".github/scripts/release_artifacts.py", "release-target-matrix",
                                "--manifest", "release/publish-artifacts.toml"], cwd=root, text=True,
                               capture_output=True, check=False)
    assert (unchanged.returncode, unchanged.stderr) == (1, "manifest must define [[release_targets]]\n")
    assert check_assets(root, collected(root, [])).returncode == 0
    result = preflight(root)
    assert result.returncode == 0, result.stderr


def test_declared_check_reports_listed_projects_and_binaries_the_workspace_lacks(tmp_path: Path) -> None:
    root = consumer(tmp_path, listed=["kept"], crates={"kept": True}, declared=True,
                    bins={"kept": ["other"]}, extra_manifest=RELEASE)
    write(root / "binding/pyproject.toml", MATURIN + 'classifiers = ["Private :: Do Not Upload"]\n')
    result = preflight(root)
    assert result.returncode != 0
    assert "Python project in the publish list is not publishable: binding" in result.stderr
    assert "release binary is not a bin target in the workspace: tool" in result.stderr


def test_declared_check_passes_a_matching_release_plan(tmp_path: Path) -> None:
    root = release_consumer(tmp_path, opted_in=False)
    result = preflight(root)
    assert result.returncode == 0, result.stderr


def test_the_archive_matrix_does_not_read_python_tables(tmp_path: Path) -> None:
    # A distribution without a python_packages entry never stopped the archive matrix.
    orphan = RELEASE[:RELEASE.index("[[python_packages]]")] + RELEASE[RELEASE.index("[[python_distributions]]"):]
    root = consumer(tmp_path, listed=["kept"], crates={"kept": True}, declared=False,
                    extra_manifest=orphan)
    assert release_command(root, "release-target-matrix") == {"include": [
        {"target": "x86_64-unknown-linux-gnu", "os": "ubuntu-latest", "archive": "tar.gz"},
        {"target": "x86_64-pc-windows-msvc", "os": "windows-latest", "archive": "zip"}]}
