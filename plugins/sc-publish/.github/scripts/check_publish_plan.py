#!/usr/bin/env python3
"""Compare the manifest publish list with the packages in the repository.

Nothing in the kit runs this: a repository declares it in ``preflight_checks``.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

from release_manifest import (
    _python_distribution_entries,
    _release_targets_by_name,
    _require_project,
    load_manifest,
)
from release_python import wheel_targets

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[no-redef]

# PyPI refuses uploads carrying this classifier: the Python `publish = false`.
PRIVATE_CLASSIFIER = "Private :: Do Not Upload"


def asset_differences(manifest: dict, asset_dir: Path) -> list[str]:
    """Compare the planned wheels and release archives with collected files."""
    files = (
        sorted(path.name for path in asset_dir.iterdir() if path.is_file())
        if asset_dir.is_dir()
        else []
    )
    planned_wheels: dict[str, int] = {}
    distributions = _python_distribution_entries(manifest)
    for distribution in distributions:
        for wheel in wheel_targets(
            distribution, continuity="publication_continuity" in manifest
        ):
            key = re.sub(r"[-_.]+", "_", distribution["name"]).lower()
            planned_wheels[key] = planned_wheels.get(key, 0) + 1

    found_wheels: dict[str, int] = {}
    for name in files:
        if name.endswith(".whl"):
            key = re.sub(r"[-_.]+", "_", name.split("-", 1)[0]).lower()
            found_wheels[key] = found_wheels.get(key, 0) + 1

    differences = []
    for key in sorted(planned_wheels.keys() | found_wheels.keys()):
        planned, found = planned_wheels.get(key, 0), found_wheels.get(key, 0)
        if planned != found:
            differences.append(f"wheels for {key}: planned {planned}, collected {found}")

    targets = _release_targets_by_name(manifest) if manifest["release_targets"] else {}
    if manifest["release_binaries"] and targets:
        prefix = re.escape(_require_project(manifest)["archive_prefix"])
        archives = [
            name for name in files if re.match(rf"^{prefix}_.*\.(?:tar\.gz|zip)$", name)
        ]
        planned = {
            f"{target}.{archive['archive']}": re.compile(
                rf"^{prefix}_.*_{re.escape(target)}\.{re.escape(archive['archive'])}$"
            )
            for target, archive in targets.items()
        }
        for label, pattern in sorted(planned.items()):
            count = sum(1 for name in archives if pattern.match(name))
            if count != 1:
                differences.append(f"release archive for {label}: planned 1, collected {count}")
        for name in archives:
            if not any(pattern.match(name) for pattern in planned.values()):
                differences.append(f"release archive not in the publish plan: {name}")
    return differences


def cargo_packages(cargo_toml: Path) -> dict[Path, dict]:
    """Return Cargo package metadata keyed by resolved manifest path."""
    output = subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--no-deps",
         "--manifest-path", str(cargo_toml)],
        check=True, capture_output=True, text=True,
    ).stdout
    return {
        Path(package["manifest_path"]).resolve(): package
        for package in json.loads(output)["packages"]
    }


def crate_differences(manifest: dict, workspace_toml: Path) -> list[str]:
    root = workspace_toml.resolve().parent
    workspace = cargo_packages(workspace_toml) if workspace_toml.is_file() else {}
    planned = {
        (root / crate["cargo_toml"]).resolve(): crate["package"]
        for crate in manifest["crates"]
        if crate.get("publish", True)
    }
    packages = dict(workspace)
    for path in planned:
        if path not in packages and path.is_file():  # a crate outside the workspace
            packages.update({path: cargo_packages(path)[path]})
    # `publish` is null when unrestricted and [] for `publish = false`.
    publishable = {
        path: package["name"] for path, package in packages.items() if package["publish"] != []
    }
    differences = [
        f"publishable crate missing from the publish list: {publishable[path]}"
        for path in sorted(publishable.keys() - planned.keys())
    ] + [
        f"crate in the publish list is not publishable: {planned[path]}"
        for path in sorted(planned.keys() - publishable.keys())
    ]
    for path in sorted(planned.keys() & publishable.keys()):
        package = packages[path]
        # Registry dependencies have their own publication lifecycle. Local
        # non-dev dependencies must be publishable and in this release plan,
        # including optional/target-specific edges and renamed dependencies.
        dependencies = {
            (Path(dependency["path"]) / "Cargo.toml").resolve(): dependency["name"]
            for dependency in package.get("dependencies", [])
            if dependency.get("path") and dependency.get("kind") != "dev"
        }
        for target, name in sorted(dependencies.items()):
            edge = f"{package['name']} -> {name}"
            if target in packages and packages[target]["publish"] == []:
                differences.append(f"dependency is not publishable: {edge}")
            if target not in planned:
                differences.append(f"dependency missing from the publish list: {edge}")
    return differences


def python_differences(manifest: dict, root: Path) -> list[str]:
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", "pyproject.toml", "*/pyproject.toml"],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout
    listed = {(root / entry["manifest"]).resolve() for entry in manifest["python_packages"]}
    differences = []
    for name in sorted(filter(None, tracked.split("\0"))):
        data = tomllib.loads((root / name).read_text(encoding="utf-8"))
        project = data.get("project", {})
        if (
            data.get("build-system", {}).get("build-backend") == "maturin"
            and PRIVATE_CLASSIFIER not in project.get("classifiers", [])
            and (root / name).resolve() not in listed
        ):
            differences.append(
                f"maturin project missing from the publish list: {project.get('name', name)} ({name})"
            )
    return differences


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--workspace-toml", default="Cargo.toml")
    parser.add_argument(
        "--asset-dir", help="compare collected release assets instead of workspace contents"
    )
    args = parser.parse_args()
    manifest = load_manifest(Path(args.manifest))
    if args.asset_dir is not None:
        if not manifest.get("publish_plan", {}).get("verify_collected_assets", False):
            return 0
        differences = asset_differences(manifest, Path(args.asset_dir))
        if differences:
            raise SystemExit(
                "collected release assets differ from the publish plan:\n  - "
                + "\n  - ".join(differences)
            )
        print("ok: the collected release assets match the publish plan")
        return 0
    workspace_toml = Path(args.workspace_toml)
    differences = crate_differences(manifest, workspace_toml)
    differences += python_differences(manifest, workspace_toml.resolve().parent)
    if differences:
        raise SystemExit("publish list differs from the repository:\n  - " + "\n  - ".join(differences))
    print("ok: the publish list matches the publishable crates and maturin projects")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
