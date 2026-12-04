#!/usr/bin/env python3
"""Compare the manifest publish list with the packages in the repository.

``publish_inventory`` is the one reading of the manifest's publish plan: the
release build matrices are printed from it, and this check compares it with
the workspace (declared in ``preflight_checks``) or, with ``--asset-dir``,
with the collected release assets. The asset comparison does nothing unless
the manifest sets ``[publish_plan] verify_collected_assets = true``.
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
from release_python import matrix_entry, wheel_targets

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[no-redef]

# PyPI refuses uploads carrying this classifier: the Python `publish = false`.
PRIVATE_CLASSIFIER = "Private :: Do Not Upload"


def _python_builds(manifest: dict, kind: str) -> list[dict]:
    continuity = "publication_continuity" in manifest
    distributions = _python_distribution_entries(manifest)
    if kind == "sdists":
        return [matrix_entry(distribution) for distribution in distributions if distribution["sdist"]]
    return [
        {**matrix_entry(distribution), **(wheel if wheel["target"] else {"os": wheel["os"]})}
        for distribution in distributions
        for wheel in wheel_targets(distribution, continuity=continuity)
    ]


INVENTORY_KINDS = {
    "crates": lambda manifest: [c for c in manifest["crates"] if c.get("publish", True)],
    "python_projects": lambda manifest: [
        entry for entry in manifest["python_packages"] if entry.get("publish", True)
    ],
    "wheels": lambda manifest: _python_builds(manifest, "wheels"),
    "sdists": lambda manifest: _python_builds(manifest, "sdists"),
    "archives": lambda manifest: (
        list(_release_targets_by_name(manifest).values()) if manifest["release_targets"] else []
    ),
}


def publish_inventory(manifest: dict, kind: str) -> list[dict]:
    """One kind of what the manifest plans to publish; zero is valid.

    Only the requested kind is read, so each build matrix reads exactly the
    manifest tables it read before.
    """
    return INVENTORY_KINDS[kind](manifest)


def _cargo_metadata(cargo_toml: Path) -> dict:
    return json.loads(subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--no-deps",
         "--manifest-path", str(cargo_toml)],
        check=True, capture_output=True, text=True,
    ).stdout)


def cargo_packages(cargo_toml: Path) -> dict[Path, tuple[str, bool]]:
    """Return {manifest path: (name, publishable)} for a Cargo workspace."""
    # `publish` is null when unrestricted and [] for `publish = false`.
    return {
        Path(package["manifest_path"]).resolve(): (package["name"], package["publish"] != [])
        for package in _cargo_metadata(cargo_toml)["packages"]
    }


def crate_differences(manifest: dict, workspace_toml: Path) -> list[str]:
    root = workspace_toml.resolve().parent
    workspace = cargo_packages(workspace_toml) if workspace_toml.is_file() else {}
    planned = {
        (root / crate["cargo_toml"]).resolve(): crate["package"]
        for crate in publish_inventory(manifest, "crates")
    }
    packages = dict(workspace)
    for path in planned:
        if path not in packages and path.is_file():  # a crate outside the workspace
            packages.update({path: cargo_packages(path)[path]})
    publishable = {path: name for path, (name, publish) in packages.items() if publish}
    return [
        f"publishable crate missing from the publish list: {publishable[path]}"
        for path in sorted(publishable.keys() - planned.keys())
    ] + [
        f"crate in the publish list is not publishable: {planned[path]}"
        for path in sorted(planned.keys() - publishable.keys())
    ]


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
    for entry in publish_inventory(manifest, "python_projects"):
        pyproject = root / entry["manifest"]
        if not pyproject.is_file():
            differences.append(f"Python project in the publish list has no pyproject: {entry['package']}")
        elif PRIVATE_CLASSIFIER in tomllib.loads(pyproject.read_text(encoding="utf-8")).get(
            "project", {}
        ).get("classifiers", []):
            differences.append(f"Python project in the publish list is not publishable: {entry['package']}")
    for build in publish_inventory(manifest, "wheels") + publish_inventory(manifest, "sdists"):
        if not (root / build["source"]).is_dir():
            differences.append(f"Python distribution source is missing: {build['name']} ({build['source']})")
    return differences


def archive_differences(manifest: dict, workspace_toml: Path) -> list[str]:
    """Each declared release binary must be a bin target in the workspace."""
    if not publish_inventory(manifest, "archives") or not manifest["release_binaries"]:
        return []
    bins = set()
    if workspace_toml.is_file():
        for package in _cargo_metadata(workspace_toml)["packages"]:
            bins.update(t["name"] for t in package.get("targets", []) if "bin" in t.get("kind", []))
    return [
        f"release binary is not a bin target in the workspace: {binary['name']}"
        for binary in manifest["release_binaries"]
        if binary["name"] not in bins
    ]


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def asset_differences(manifest: dict, asset_dir: Path) -> list[str]:
    """Compare the planned wheels and archives with the collected assets."""
    files = sorted(path.name for path in asset_dir.iterdir() if path.is_file()) if asset_dir.is_dir() else []
    differences = []
    planned_wheels: dict[str, int] = {}
    for wheel in publish_inventory(manifest, "wheels"):
        planned_wheels[_normalized(wheel["name"])] = planned_wheels.get(_normalized(wheel["name"]), 0) + 1
    found_wheels: dict[str, int] = {}
    for name in files:
        if name.endswith(".whl"):
            key = _normalized(name.split("-", 1)[0])
            found_wheels[key] = found_wheels.get(key, 0) + 1
    for key in sorted(planned_wheels.keys() | found_wheels.keys()):
        planned, found = planned_wheels.get(key, 0), found_wheels.get(key, 0)
        if planned != found:
            differences.append(f"wheels for {key}: planned {planned}, collected {found}")
    archives_planned = publish_inventory(manifest, "archives")
    if manifest["release_binaries"] and archives_planned:
        prefix = re.escape(_require_project(manifest)["archive_prefix"])
        archives = [name for name in files if re.match(rf"^{prefix}_.*\.(?:tar\.gz|zip)$", name)]
        planned = {
            f"{target['target']}.{target['archive']}": re.compile(
                rf"^{prefix}_.*_{re.escape(target['target'])}\.{re.escape(target['archive'])}$")
            for target in archives_planned
        }
        for label, pattern in sorted(planned.items()):
            count = sum(1 for name in archives if pattern.match(name))
            if count != 1:
                differences.append(f"release archive for {label}: planned 1, collected {count}")
        for name in archives:
            if not any(pattern.match(name) for pattern in planned.values()):
                differences.append(f"release archive not in the publish plan: {name}")
    return differences


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--workspace-toml", default="Cargo.toml")
    parser.add_argument("--asset-dir", help="compare the collected release assets instead of the workspace")
    args = parser.parse_args()
    manifest = load_manifest(Path(args.manifest))
    if args.asset_dir is not None:
        if not manifest.get("publish_plan", {}).get("verify_collected_assets", False):
            return 0
        differences = asset_differences(manifest, Path(args.asset_dir))
        if differences:
            raise SystemExit("collected release assets differ from the publish plan:\n  - " + "\n  - ".join(differences))
        print("ok: the collected release assets match the publish plan")
        return 0
    workspace_toml = Path(args.workspace_toml)
    differences = crate_differences(manifest, workspace_toml)
    differences += python_differences(manifest, workspace_toml.resolve().parent)
    differences += archive_differences(manifest, workspace_toml)
    if differences:
        raise SystemExit("publish list differs from the repository:\n  - " + "\n  - ".join(differences))
    print("ok: the publish list matches the publishable crates and maturin projects")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
