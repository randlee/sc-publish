#!/usr/bin/env python3
"""Tag the checked-out main commit as the next kit release, vX.Y.Z.

The next tag is the newest vX.Y.Z with its patch number raised by one, or
v0.1.0 when there is none. A commit that already carries a vX.Y.Z tag is left
alone. The tag is annotated and pushed to `origin`.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

RELEASE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def releases(names: str) -> list[tuple[int, int, int]]:
    return [tuple(map(int, match.groups()))  # type: ignore[misc]
            for name in names.split() if (match := RELEASE.fullmatch(name))]


def main(repo: Path) -> int:
    on_head = releases(git(repo, "tag", "--list", "v*", "--points-at", "HEAD"))
    if on_head:
        print("tag_main: HEAD is already v{}.{}.{}".format(*max(on_head)))
        return 0
    known = releases(git(repo, "tag", "--list", "v*"))
    major, minor, patch = max(known) if known else (0, 1, -1)
    tag = f"v{major}.{minor}.{patch + 1}"
    git(repo, "tag", "-a", tag, "-m", f"sc-publish {tag}")
    git(repo, "push", "origin", f"refs/tags/{tag}")
    print(f"tag_main: pushed {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()))
