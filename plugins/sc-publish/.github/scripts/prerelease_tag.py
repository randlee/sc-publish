#!/usr/bin/env python3
"""Select, commit and tag one immutable GitHub prerelease for sc-publish consumers.

This is the kit-provided default `[prerelease].tag_script` used by the sc-publish
prerelease skill. It never takes a version argument. Policy:

* The workspace version (`Cargo.toml` `[workspace.package]`) is used as-is only
  when it has never been published: no `prerelease/vX.Y.Z` or production
  `vX.Y.Z` tag exists locally or on `origin`, and no declared crate or Python package is
  published at that version on its registry.
* Otherwise the PATCH number alone is incremented until a never-used version is
  found. Minor and major numbers are never changed, so a chosen production
  `1.8.0` can only become `1.8.N`, never `1.9.0`. The bump is applied to every
  lockstep version file and committed on the current non-protected branch.
* A tag is only ever created, never moved, deleted or overwritten, and no force
  push is used. Any failed lookup stops the run (fail closed).

`--dry-run` is local-only: it runs read-only git commands, makes no network
call and mutates nothing. Because it cannot see `origin` or the registries it
says so, and the real run re-checks both before changing anything.

A real run prints `created and pushed prerelease/vX.Y.Z from <commit>`, the
line the prerelease skill parses.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Callable, Sequence

MANIFEST = Path("release/publish-artifacts.toml")


def workspace_toml(root: Path) -> Path:
    manifest = tomllib.loads((root / MANIFEST).read_text(encoding="utf-8"))
    path = Path(manifest["project"].get("workspace_toml", "Cargo.toml"))
    if path.is_absolute() or ".." in path.parts:
        raise TagError("MANIFEST_INVALID", "workspace_toml must be repository-relative")
    return path


def python_projects(root: Path) -> tuple[Path, ...]:
    manifest = tomllib.loads((root / MANIFEST).read_text(encoding="utf-8"))
    return tuple(
        Path(package["manifest"]) for package in manifest.get("python_packages", [])
    )


SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
MAX_PATCH_STEPS = 100


class TagError(SystemExit):
    """A fail-closed refusal with a stable code."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"PRERELEASE_TAG.{code}: {detail}")


Runner = Callable[[Sequence[str]], str]
RegistryCheck = Callable[[str], bool]


def run_git(args: Sequence[str], cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise TagError(
            "GIT_FAILED",
            f"git {' '.join(args)}: {result.stderr.strip() or result.stdout.strip()}",
        )
    return result.stdout


def parse_version(value: str) -> tuple[int, int, int]:
    match = SEMVER.match(value)
    if match is None:
        raise TagError(
            "VERSION_INVALID", f"{value!r} is not a plain X.Y.Z release version"
        )
    return int(match[1]), int(match[2]), int(match[3])


def workspace_version(root: Path) -> str:
    data = tomllib.loads((root / workspace_toml(root)).read_text(encoding="utf-8"))
    version = data.get("workspace", {}).get("package", {}).get("version")
    if not isinstance(version, str):
        raise TagError(
            "VERSION_INVALID", "Cargo.toml has no [workspace.package].version"
        )
    parse_version(version)
    return version


def prerelease_config(root: Path) -> dict[str, object]:
    manifest = tomllib.loads((root / MANIFEST).read_text(encoding="utf-8"))
    config = manifest.get("prerelease")
    if not isinstance(config, dict):
        raise TagError("MANIFEST_INVALID", f"{MANIFEST} has no [prerelease] table")
    prefix = config.get("tag_prefix")
    protected = config.get("protected_branches")
    if not isinstance(prefix, str) or not prefix:
        raise TagError(
            "MANIFEST_INVALID", "[prerelease].tag_prefix must be a non-empty string"
        )
    if (
        not isinstance(protected, list)
        or not protected
        or not all(isinstance(b, str) for b in protected)
    ):
        raise TagError(
            "MANIFEST_INVALID",
            "[prerelease].protected_branches must be a non-empty string list",
        )
    return config


def check_branch(root: Path, protected: Sequence[str]) -> str:
    branch = run_git(["branch", "--show-current"], root).strip()
    if not branch:
        raise TagError("DETACHED_HEAD", "a prerelease needs an attached branch")
    if branch in protected:
        raise TagError(
            "PROTECTED_BRANCH",
            f"{branch!r} is protected ({', '.join(protected)}); use a feature branch",
        )
    if run_git(["status", "--porcelain", "--untracked-files=normal"], root).strip():
        raise TagError(
            "DIRTY_TREE", "tracked or untracked files have uncommitted changes"
        )
    return branch


def local_tags(root: Path) -> set[str]:
    return set(run_git(["tag", "--list"], root).split())


def remote_tags(root: Path) -> set[str]:
    out = run_git(["ls-remote", "--tags", "--refs", "origin"], root)
    return {
        line.split("refs/tags/", 1)[1]
        for line in out.splitlines()
        if "refs/tags/" in line
    }


def bump_patch(version: str) -> str:
    major, minor, patch = parse_version(version)
    return f"{major}.{minor}.{patch + 1}"


def select_version(
    base: str,
    prefix: str,
    tags: set[str],
    registry_published: RegistryCheck | None,
) -> str:
    """Return the first never-used version at or above `base`, patch bumps only."""
    candidate = base
    for _ in range(MAX_PATCH_STEPS):
        used = {f"{prefix}{candidate}", f"v{candidate}"} & tags
        if not used and (
            registry_published is None or not registry_published(candidate)
        ):
            return candidate
        candidate = bump_patch(candidate)
    raise TagError(
        "NO_FREE_VERSION",
        f"no unused patch version within {MAX_PATCH_STEPS} steps of {base}",
    )


def apply_patch_bump(root: Path, old: str, new: str) -> list[Path]:
    """Prepare and apply a lockstep workspace patch bump, failing before writes."""
    old_re = re.escape(old)
    workspace_path = workspace_toml(root)
    lock_path = workspace_path.parent / "Cargo.lock"
    changes: dict[Path, str] = {}
    workspace_text = (root / workspace_path).read_text(encoding="utf-8")
    workspace = tomllib.loads(workspace_text)
    members = workspace.get("workspace", {}).get("members", [])
    manifests = sorted(
        {
            manifest
            for member in members
            for manifest in (root / workspace_path.parent).glob(f"{member}/Cargo.toml")
        }
    )
    if (root / workspace_path) not in manifests and workspace.get("package"):
        manifests.append(root / workspace_path)
    section = re.search(
        r"(?ms)^\[workspace\.package\]\s*$(.*?)(?=^\[|\Z)", workspace_text
    )
    if section is None:
        raise TagError("LOCKSTEP_EDIT", "workspace package section missing")
    updated_section, count = re.subn(
        rf'(?m)^version = "{old_re}"$', f'version = "{new}"', section.group(), count=1
    )
    if count != 1:
        raise TagError("LOCKSTEP_EDIT", "workspace version does not match")
    changes[workspace_path] = (
        workspace_text[: section.start()]
        + updated_section
        + workspace_text[section.end() :]
    )
    local_names = set()
    member_dirs = {manifest.parent.resolve() for manifest in manifests}

    def rewrite_member_pins(text: str, base: Path) -> str:
        pattern = r"(?m)^(?=[^\n]*\bpath\s*=)(?=[^\n]*\bversion\s*=)[^\n]+$"

        def update_line(match: re.Match[str]) -> str:
            path = re.search(r'\bpath\s*=\s*"([^"]+)"', match.group())
            if not path or (base / path.group(1)).resolve() not in member_dirs:
                return match.group()
            return re.sub(
                rf'(version\s*=\s*")(=?)' + old_re + r'(")',
                rf"\g<1>\g<2>{new}\g<3>",
                match.group(),
            )

        return re.sub(pattern, update_line, text)

    def check_member_pins(value: object, base: Path, relative: Path) -> None:
        if isinstance(value, dict):
            path, version = value.get("path"), value.get("version")
            if (
                isinstance(path, str)
                and isinstance(version, str)
                and version.lstrip("=") == old
                and (base / path).resolve() in member_dirs
            ):
                raise TagError(
                    "LOCKSTEP_EDIT",
                    f"{relative}: member path dependency needs manual version update",
                )
            for child in value.values():
                check_member_pins(child, base, relative)
        elif isinstance(value, list):
            for child in value:
                check_member_pins(child, base, relative)

    for manifest in manifests:
        relative = manifest.relative_to(root)
        text = changes.get(relative, manifest.read_text(encoding="utf-8"))
        package = tomllib.loads(text).get("package", {})
        version = package.get("version")
        if isinstance(package.get("name"), str) and (
            version == old or version == {"workspace": True}
        ):
            local_names.add(package["name"])
        if version == old:
            section = re.search(r"(?ms)^\[package\]\s*$(.*?)(?=^\[|\Z)", text)
            if section is None:
                raise TagError("LOCKSTEP_EDIT", f"{relative}: package section missing")
            updated, count = re.subn(
                rf'(?m)^version = "{old_re}"$',
                f'version = "{new}"',
                section.group(),
                count=1,
            )
            if count != 1:
                raise TagError(
                    "LOCKSTEP_EDIT", f"{relative}: cannot update package version"
                )
            text = text[: section.start()] + updated + text[section.end() :]
        original = changes.get(relative, manifest.read_text(encoding="utf-8"))
        text = rewrite_member_pins(text, manifest.parent)
        if text != original or relative in changes:
            changes[relative] = text
    # Workspace dependencies use paths relative to the workspace manifest.
    changes[workspace_path] = rewrite_member_pins(
        changes[workspace_path], (root / workspace_path).parent
    )
    for relative in {
        workspace_path,
        *(manifest.relative_to(root) for manifest in manifests),
    }:
        text = changes.get(relative, (root / relative).read_text(encoding="utf-8"))
        check_member_pins(tomllib.loads(text), (root / relative).parent, relative)
    for path in dict.fromkeys(python_projects(root)):
        text = (root / path).read_text(encoding="utf-8")
        updated, count = re.subn(
            rf'(?m)^version = "{old_re}"$', f'version = "{new}"', text
        )
        if count != 1:
            raise TagError(
                "LOCKSTEP_EDIT", f"{path}: expected one version site, found {count}"
            )
        changes[path] = updated
    lock = (root / lock_path).read_text(encoding="utf-8")
    blocks = lock.split("\n[[package]]\n")
    changed = 0
    for index, block in enumerate(blocks):
        name = re.search(r'(?m)^name = "([^"]+)"$', block)
        if (
            name
            and name.group(1) in local_names
            and f'version = "{old}"' in block.split("\n")
            and "\nsource = " not in f"\n{block}"
        ):
            blocks[index] = block.replace(f'version = "{old}"', f'version = "{new}"', 1)
            changed += 1
    if changed == 0:
        raise TagError(
            "LOCKSTEP_EDIT", f"{lock_path}: no matching workspace packages at {old}"
        )
    lock = "\n[[package]]\n".join(blocks)
    for name in local_names:
        lock = lock.replace(f'"{name} {old}"', f'"{name} {new}"')
    changes[lock_path] = lock
    for path, contents in changes.items():
        (root / path).write_text(contents, encoding="utf-8")
    return list(changes)


def registry_published_default(root: Path) -> RegistryCheck:
    """Check declared crates and Python distributions; fail closed on lookup errors."""
    sys.path.insert(0, str(root / ".github" / "scripts"))
    from release_manifest import (  # noqa: PLC0415
        _public_registry_checks,
        check_version_publication,
        load_manifest,
        registry_version_state,
    )

    def published(version: str) -> bool:
        unexpected, preserved = check_version_publication(root / MANIFEST, version, "")
        manifest = load_manifest(root / MANIFEST, with_channel_contracts=True)
        for package in manifest["python_packages"]:
            if package.get("publish") != "pypi":
                continue
            for check in _public_registry_checks(
                manifest["channel_contracts"], "pypi", package["package"], version
            ):
                if registry_version_state(check["version_lookup_url"]) == "published":
                    return True
        return bool(unexpected or preserved)

    return published


def plan_lines(
    base: str, chosen: str, prefix: str, branch: str, remote_checked: bool
) -> list[str]:
    lines = [f"branch: {branch} (attached, not protected, tracked tree clean)"]
    lines.append(f"workspace version: {base}")
    if chosen == base:
        lines.append(
            f"would create tag {prefix}{chosen}: version {base} is unused in the checked scope"
        )
    else:
        lines.append(
            f"would PATCH-BUMP {base} -> {chosen} (patch only; major and minor stay) in Cargo.toml, "
            "local dependency manifests, declared Python pyproject files and Cargo.lock, commit it on this branch, then tag "
            f"{prefix}{chosen}"
        )
        lines.append(
            f"note: promoting this prerelease requires the release history to include "
            f"the {chosen} bump commit and its prerelease tag"
        )
    if not remote_checked:
        lines.append(
            "dry-run is local-only: origin tags and registry versions were NOT checked; "
            "the real run checks both first and refuses on any lookup failure or collision"
        )
    return lines


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    registry_published: RegistryCheck | None = None,
    remote_tag_lister: Callable[[Path], set[str]] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan; local-only, no network, no mutation",
    )
    args = parser.parse_args(argv)
    root = (root or Path.cwd()).resolve()

    config = prerelease_config(root)
    prefix = str(config["tag_prefix"])
    branch = check_branch(root, list(config["protected_branches"]))  # type: ignore[arg-type]
    base = workspace_version(root)
    tags = local_tags(root)

    if args.dry_run:
        chosen = select_version(base, prefix, tags, None)
        print("\n".join(plan_lines(base, chosen, prefix, branch, remote_checked=False)))
        return 0

    tags |= (remote_tag_lister or remote_tags)(root)
    check = (
        registry_published
        if registry_published is not None
        else registry_published_default(root)
    )
    chosen = select_version(base, prefix, tags, check)
    tag = f"{prefix}{chosen}"
    if chosen != base:
        files = apply_patch_bump(root, base, chosen)
        run_git(["add", "--", *[str(path) for path in files]], root)
        run_git(
            [
                "commit",
                "-m",
                f"chore(release): prerelease patch bump {base} to {chosen}",
            ],
            root,
        )
    commit = run_git(["rev-parse", "HEAD"], root).strip()
    run_git(["tag", "-a", tag, "-m", f"Prerelease {chosen}", commit], root)
    run_git(
        ["push", "--atomic", "origin", f"HEAD:refs/heads/{branch}", f"refs/tags/{tag}"],
        root,
    )
    print(f"created and pushed {tag} from {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
