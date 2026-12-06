"""The publish-list comparison runs only for a repository that declares it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
CHECK = "python3 .github/scripts/check_publish_plan.py --manifest release/publish-artifacts.toml"
# Failure-only backstop; successful tests are driven by child completion.
HANG_GUARD = 1800


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def consumer(tmp_path: Path, *, listed: list[str], crates: dict[str, bool], declared: bool) -> Path:
    """A consumer repository with a fake `cargo metadata`."""
    root = tmp_path / "consumer"
    shutil.copytree(PACKAGE_ROOT / ".github/scripts", root / ".github/scripts",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    write(root / "Cargo.toml", "[workspace]\n")
    packages = []
    for name, publish in crates.items():
        write(root / name / "Cargo.toml", f'[package]\nname = "{name}"\n')
        packages.append({"name": name, "manifest_path": str((root / name / "Cargo.toml").resolve()),
                         "publish": None if publish else []})
    write(root / "metadata.json", json.dumps({"packages": packages}))
    write(root / "bin/cargo", f'#!/bin/sh\ncat "{root / "metadata.json"}"\n')
    (root / "bin/cargo").chmod(0o755)
    write(root / "release/publish-artifacts.toml", "".join(
        f'[[crates]]\nartifact = "{name}"\npackage = "{name}"\ncargo_toml = "{name}/Cargo.toml"\n'
        f"publish = true\npublish_order = {order}\n"
        for order, name in enumerate(listed, start=1)))
    write(root / "release/publish-preflight.toml", "schema_version = 1\n" + (
        f'[[checks]]\nid = "publish-list"\ndescription = "publish list"\nrun = "{CHECK}"\n'
        if declared else ""))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, timeout=HANG_GUARD)
    return root


def preflight(root: Path) -> subprocess.CompletedProcess[str]:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, timeout=HANG_GUARD)
    return subprocess.run(
        ["bash", ".github/scripts/run-consumer-preflight.sh"], cwd=root, text=True,
        capture_output=True, check=False, timeout=HANG_GUARD,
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
    assert len(kit_callers) == 1
    assert kit_callers[0].name == "release.yml"
    assert "--asset-dir" in kit_callers[0].read_text(encoding="utf-8")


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


def test_collected_asset_check_is_opt_in_and_checks_wheels_and_archives(tmp_path: Path) -> None:
    root = consumer(tmp_path, listed=["kept"], crates={"kept": True}, declared=False)
    manifest = root / "release/publish-artifacts.toml"
    manifest.write_text(
        manifest.read_text()
        + '''
[project]
name = "tool"
archive_prefix = "tool"
description = "Tool release"
homepage = "https://example.test/tool"
license = "MIT"

[[release_targets]]
target = "x86_64-unknown-linux-gnu"
os = "ubuntu-latest"
archive = "tar.gz"

[[release_targets]]
target = "x86_64-pc-windows-msvc"
os = "windows-latest"
archive = "zip"

[[release_binaries]]
name = "tool"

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
'''
    )
    asset_dir = root / "assets"
    matching = [
        "tool_1.0.0_x86_64-unknown-linux-gnu.tar.gz",
        "tool_1.0.0_x86_64-pc-windows-msvc.zip",
        "binding-1.0.0-cp312-cp312-manylinux_2_28_x86_64.whl",
        "binding-1.0.0-cp312-cp312-macosx_11_0_arm64.whl",
    ]
    for name in matching:
        write(asset_dir / name, "")

    command = [
        "python3", ".github/scripts/check_publish_plan.py", "--manifest",
        "release/publish-artifacts.toml", "--asset-dir", str(asset_dir),
    ]
    disabled = subprocess.run(
        command, cwd=root, text=True, capture_output=True, check=False, timeout=HANG_GUARD
    )
    assert (disabled.returncode, disabled.stdout, disabled.stderr) == (0, "", "")

    manifest.write_text(manifest.read_text() + "\n[publish_plan]\nverify_collected_assets = true\n")
    enabled = subprocess.run(
        command, cwd=root, text=True, capture_output=True, check=False, timeout=HANG_GUARD
    )
    assert enabled.returncode == 0, enabled.stderr
    assert "ok: the collected release assets match the publish plan" in enabled.stdout

    (asset_dir / matching[1]).unlink()
    write(asset_dir / "other-1.0.0-py3-none-any.whl", "")
    mismatch = subprocess.run(
        command, cwd=root, text=True, capture_output=True, check=False, timeout=HANG_GUARD
    )
    assert mismatch.returncode != 0
    assert "release archive for x86_64-pc-windows-msvc.zip: planned 1, collected 0" in mismatch.stderr
    assert "wheels for other: planned 0, collected 1" in mismatch.stderr


def cargo_dependency_check(
    root: Path, *, publish_storage: bool = False, listed_storage: bool = False,
    excluded: bool = False, table: str = "dependencies", renamed: bool = False,
    optional: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run the real checker and Cargo metadata on a two-crate local workspace."""
    members = ["consumer-lib"] if excluded else ["consumer-lib", "local-dep"]
    write(root / "Cargo.toml", '[workspace]\nresolver = "2"\n'
          f'members = {json.dumps(members)}\n' + ('exclude = ["local-dep"]\n' if excluded else ""))
    alias = "storage_alias" if renamed else "local-dep"
    dependency = f'{alias} = {{ package = "local-dep", path = "../local-dep", version = "0.1.0"'
    dependency += ", optional = true" if optional else ""
    write(root / "consumer-lib/Cargo.toml",
          '[package]\nname = "consumer-lib"\nversion = "0.1.0"\nedition = "2021"\n'
          f'[{table}]\n{dependency} }}\n')
    write(root / "local-dep/Cargo.toml",
          '[package]\nname = "local-dep"\nversion = "0.1.0"\nedition = "2021"\n'
          f'publish = {str(publish_storage).lower()}\n')
    for name in ["consumer-lib", "local-dep"]:
        write(root / name / "src/lib.rs", "")
    listed = ["consumer-lib", "local-dep"] if listed_storage else ["consumer-lib"]
    manifest = root / "release/publish-artifacts.toml"
    write(manifest, "".join(
        f'[[crates]]\nartifact = "{name}"\npackage = "{name}"\ncargo_toml = "{name}/Cargo.toml"\n'
        f'publish = true\npublish_order = {order}\n'
        for order, name in enumerate(listed, start=1)))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, timeout=HANG_GUARD)
    return subprocess.run(
        [sys.executable, str(PACKAGE_ROOT / ".github/scripts/check_publish_plan.py"),
         "--manifest", str(manifest), "--workspace-toml", str(root / "Cargo.toml")],
        cwd=root, text=True, capture_output=True, check=False, timeout=HANG_GUARD,
        env={**os.environ, "CARGO_NET_OFFLINE": "true"},
    )


def test_real_cargo_rejects_normal_dependency_on_private_library(tmp_path: Path) -> None:
    result = cargo_dependency_check(tmp_path)
    assert result.returncode != 0
    assert "dependency is not publishable: consumer-lib -> local-dep" in result.stderr
    assert "dependency missing from the publish list: consumer-lib -> local-dep" in result.stderr


def test_listing_private_storage_does_not_make_the_normal_dependency_publishable(tmp_path: Path) -> None:
    result = cargo_dependency_check(tmp_path, listed_storage=True)
    assert result.returncode != 0
    assert "dependency is not publishable: consumer-lib -> local-dep" in result.stderr
    assert "dependency missing from the publish list" not in result.stderr


def test_real_cargo_rejects_unlisted_dependency_outside_workspace(tmp_path: Path) -> None:
    result = cargo_dependency_check(tmp_path, publish_storage=True, excluded=True)
    assert result.returncode != 0
    assert "dependency missing from the publish list: consumer-lib -> local-dep" in result.stderr
    assert "publishable crate missing from the publish list" not in result.stderr


def test_real_cargo_accepts_listed_publishable_normal_dependency(tmp_path: Path) -> None:
    result = cargo_dependency_check(tmp_path, publish_storage=True, listed_storage=True)
    assert result.returncode == 0, result.stderr


def test_private_dev_dependency_is_exempt(tmp_path: Path) -> None:
    result = cargo_dependency_check(tmp_path, table="dev-dependencies")
    assert result.returncode == 0, result.stderr


def test_real_cargo_rejects_private_build_dependency(tmp_path: Path) -> None:
    result = cargo_dependency_check(tmp_path, table="build-dependencies")
    assert result.returncode != 0
    assert "dependency is not publishable: consumer-lib -> local-dep" in result.stderr
    assert "dependency missing from the publish list: consumer-lib -> local-dep" in result.stderr


def test_optional_renamed_target_specific_normal_dependency_is_checked(tmp_path: Path) -> None:
    result = cargo_dependency_check(
        tmp_path, table="target.'cfg(windows)'.dependencies", renamed=True, optional=True,
    )
    assert result.returncode != 0
    assert "dependency is not publishable: consumer-lib -> local-dep" in result.stderr


def test_registry_normal_dependencies_do_not_need_local_release_entries(tmp_path: Path) -> None:
    root = consumer(tmp_path, listed=["kept"], crates={"kept": True}, declared=True)
    data = json.loads((root / "metadata.json").read_text())
    data["packages"][0]["dependencies"] = [{"name": "serde", "kind": None, "path": None}]
    write(root / "metadata.json", json.dumps(data))
    result = preflight(root)
    assert result.returncode == 0, result.stderr
