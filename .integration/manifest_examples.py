#!/usr/bin/env python3
"""Render and install a complete generic publish manifest contract."""

from __future__ import annotations

import json
import importlib.util
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import sc_compose


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = REPOSITORY_ROOT / "plugins" / "sc-publish"
ARTIFACT_TEMPLATE = PACKAGE_ROOT / "release" / "publish-artifacts.toml.j2"
INSTALLER = PACKAGE_ROOT / "install.py"


def complete_values() -> dict[str, object]:
    """Return one generic complete contract, including both Python build paths."""
    return {
        "schema_version": 1,
        "project": {
            "name": "example",
            "archive_prefix": "example",
            "description": "Example release package",
            "homepage": "https://example.test/example",
            "license": "MIT",
            "readme_dependency_crate": "example-core",
            "renderer_archive_path": "bin/example",
            # Optional single-source declarations for the Cargo workspace
            # manifest path and the release Rust toolchain.
            "workspace_toml": "Cargo.toml",
            "rust_toolchain": "1.94.1",
        },
        "release_targets": [
            {"target": "x86_64-unknown-linux-gnu", "os": "ubuntu-latest", "archive": "tar.gz"},
            {"target": "aarch64-apple-darwin", "os": "macos-latest", "archive": "tar.gz"},
            {"target": "x86_64-apple-darwin", "os": "macos-latest", "archive": "tar.gz"},
            {"target": "x86_64-pc-windows-msvc", "os": "windows-latest", "archive": "zip"},
        ],
        "crates": [
            {
                "artifact": "example-core",
                "package": "example-core",
                "cargo_toml": "crates/example-core/Cargo.toml",
                "publish": True,
                "publish_order": 1,
                "wait_after_publish_seconds": 0,
            },
            {
                "artifact": "example-python",
                "package": "example-python",
                "cargo_toml": "crates/example-python/Cargo.toml",
                "publish": False,
                "publish_order": 0,
                "wait_after_publish_seconds": 0,
            },
        ],
        "release_binaries": [
            {
                "name": "example",
                "bundled_paths": [
                    {
                        "source": "docs",
                        "destination": "share/doc/example",
                        "homebrew_destination_components": ["pkgshare"],
                    }
                ],
            },
            {"name": "example-daemon"},
        ],
        "python_packages": [
            {
                "artifact": "example-wheel",
                "package": "example",
                "manifest": "python/pyproject.toml",
                "module": "example",
                "publish": "pypi",
            },
            {
                "artifact": "example-plugin-wheel",
                "package": "example-plugin",
                "manifest": "plugin/pyproject.toml",
                "module": "example_plugin",
                "publish": "pypi",
            },
        ],
        "python_distributions": [
            {
                "name": "example",
                "source": "python",
                "cargo_manifest": "crates/example-python/Cargo.toml",
                "module_path": "python/example",
                "sdist": True,
                "wheels": ["ubuntu-latest", "macos-latest", "windows-latest"],
            },
            {
                "name": "example-plugin",
                "source": "plugin",
                "build_system": "setuptools",
                "module_path": "plugin/src/example_plugin",
                "sdist": True,
                "wheels": ["ubuntu-latest"],
            },
        ],
        "channels": {
            "pypi": {
                "workflow": "pypi-publish.yml",
                "dispatch_inputs": {"target": "production"},
                "credential_rehearsal_inputs": {"target": "testpypi"},
                "test_repository": "testpypi",
                "production_repository": "pypi",
            },
            "homebrew": {
                "workflow": "homebrew-publish.yml",
                "dispatch_inputs": {},
                "tap_repository": "example/homebrew-tap",
                "renderer_target": "x86_64-unknown-linux-gnu",
                "formulas": [
                    {
                        "path": "Formula/example.rb",
                        "template": "release/homebrew/formula.rb.j2",
                        "class": "Example",
                        "binaries": ["example", "example-daemon"],
                        "test_binary": "example-daemon",
                        "test_command": "--help",
                        "test_output": "Example release package",
                        "release_track": "stable",
                    }
                ],
                "assets": [
                    {"key": "macos_arm", "target": "aarch64-apple-darwin"},
                    {"key": "macos_intel", "target": "x86_64-apple-darwin"},
                    {"key": "linux", "target": "x86_64-unknown-linux-gnu"},
                ],
            },
            "winget": {
                "workflow": "winget-publish.yml",
                "dispatch_inputs": {},
                "identifier": "example.example",
                "installer_target": "x86_64-pc-windows-msvc",
            },
            "scoop": {
                "workflow": "scoop-publish.yml",
                "dispatch_inputs": {},
                "bucket_repository": "example/scoop-bucket",
                "manifest_path": "bucket/example.json",
                "manifest_template": "release/scoop/manifest.json.j2",
                "installer_target": "x86_64-pc-windows-msvc",
                "binary": "bin/example.exe",
                "renderer_target": "x86_64-unknown-linux-gnu",
            },
        },
    }


def write_declared_files(root: Path, values: dict[str, object]) -> None:
    """Write the metadata files the manifest declares, as a real consumer repository holds them."""
    for package in values["python_packages"]:
        path = root / package["manifest"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'[project]\nname = "{package["package"]}"\nversion = "1.0.0"\n', encoding="utf-8")
    for distribution in values["python_distributions"]:
        if distribution.get("cargo_manifest"):
            path = root / distribution["cargo_manifest"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'[package]\nname = "{distribution["name"]}"\nversion = "1.0.0"\n', encoding="utf-8")


def render(values: dict[str, object]) -> dict[str, object]:
    """Render the full manifest through the pinned Python binding contract."""
    spec = importlib.util.spec_from_file_location("sc_publish_install", INSTALLER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    request = sc_compose.ComposeRequest(
        root=PACKAGE_ROOT,
        mode=sc_compose.ComposeMode.file(str(ARTIFACT_TEMPLATE.relative_to(PACKAGE_ROOT))),
        vars_input=module.template_values(values),
        policy=sc_compose.ComposePolicy(strict_undeclared_variables=True),
    )
    return tomllib.loads(sc_compose.compose_file(request).rendered_text)


def verify_complete_contract() -> None:
    """Assert rendering preserves every required manifest section."""
    values = complete_values()
    assert render(values) == values

    # Post-release channels are opt-in per consumer: undeclared channels must
    # render no table at all, and the declared subset must round-trip.
    subset = complete_values()
    subset["channels"] = {"pypi": subset["channels"]["pypi"]}
    # Only Homebrew/Scoop consumers require a published renderer archive path.
    del subset["project"]["renderer_archive_path"]
    rendered_subset = render(subset)
    assert set(rendered_subset["channels"]) == {"pypi"}
    assert rendered_subset == subset

    # A wheels-only consumer (no release binaries) can opt into prereleases:
    # [prerelease].binaries may be empty, and the manifest round-trips.
    wheels_only = complete_values()
    wheels_only["release_binaries"] = []
    wheels_only["channels"] = {"pypi": wheels_only["channels"]["pypi"]}
    del wheels_only["project"]["renderer_archive_path"]
    wheels_only["prerelease"] = {
        "tag_prefix": "prerelease/v",
        "tag_script": "scripts/prerelease_tag.py",
        "install_root": "~/.example-builds",
        "binaries": [],
        "protected_branches": ["develop", "main"],
        "selector_dir": {
            "darwin": "~/.example-builds/selectors/darwin",
            "linux": "~/.example-builds/selectors/linux",
            "windows": "%LOCALAPPDATA%\\Example\\prerelease-selectors",
        },
        "post_install": "{python} -m pip install --force-reinstall {wheels}",
        "verify": "{python} -m pip show example",
    }
    rendered_wheels_only = render(wheels_only)
    # An empty [[release_binaries]] array renders as no table at all.
    assert "release_binaries" not in rendered_wheels_only
    assert rendered_wheels_only["prerelease"]["binaries"] == []
    assert rendered_wheels_only == {
        key: value for key, value in wheels_only.items() if key != "release_binaries"
    }

    # A crates-only consumer (crates.io plus the GitHub Release; no binaries,
    # Python or npm packages, and no post-release channels) round-trips too.
    crates_only = complete_values()
    crates_only["release_binaries"] = []
    crates_only["python_packages"] = []
    crates_only["python_distributions"] = []
    crates_only["channels"] = {}
    del crates_only["project"]["renderer_archive_path"]
    # Empty arrays and an empty channels table render as no table at all.
    absent = {"release_binaries", "python_packages", "python_distributions", "channels"}
    assert render(crates_only) == {
        key: value for key, value in crates_only.items() if key not in absent
    }

    with tempfile.TemporaryDirectory() as directory:
        temporary = Path(directory)
        consumer = temporary / "consumer"
        consumer.mkdir()
        input_path = temporary / "install.json"
        input_path.write_text(json.dumps(values), encoding="utf-8")
        command = [sys.executable, str(INSTALLER), "--input", str(input_path), str(consumer)]
        subprocess.run(command, check=True)
        with (consumer / "release" / "publish-artifacts.toml").open("rb") as source:
            assert tomllib.load(source) == values
        rerun = subprocess.run([*command, "--dry-run"], text=True, capture_output=True, check=False)
        assert rerun.returncode == 0, rerun.stdout + rerun.stderr


if __name__ == "__main__":
    verify_complete_contract()
    print("complete publish manifest contract passed; installer rerun is clean")
