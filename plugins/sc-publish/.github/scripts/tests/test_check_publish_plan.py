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
    assert kit_callers == []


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
