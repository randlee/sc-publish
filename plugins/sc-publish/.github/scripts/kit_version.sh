#!/usr/bin/env bash
# Opt-in kit version check, declared by a repository in preflight_checks.
#
#   kit_version.sh            verify release/sc-publish-pin.toml pins the
#                             newest vX.Y.Z tag of its kit repository; never
#                             changes a file.
#   kit_version.sh --upgrade  release prep, run locally: install that tag
#                             (SC_PUBLISH_INPUT names the install JSON), name
#                             every vendored file it overwrites, and rewrite
#                             the pin. Commit the result with the version bump.
#
# The kit repository is the pin's [sc-publish].repository.
set -euo pipefail

# One compound command: bash parses the whole script before running it, so
# --upgrade can replace this file without bash reading the new bytes.
{
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
case "${1:-}" in
  "") MODE=check ;;
  --upgrade) MODE=upgrade ;;
  *) echo "usage: kit_version.sh [--upgrade]" >&2; exit 2 ;;
esac

python3 - "$ROOT" "$MODE" <<'PY'
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[no-redef]

root, mode = Path(sys.argv[1]), sys.argv[2]
pin_path = root / "release/sc-publish-pin.toml"


def fail(message: str) -> None:
    print(f"kit_version: {message}", file=sys.stderr)
    sys.exit(1)


if not pin_path.is_file():
    fail(f"no {pin_path.relative_to(root)}; copy release/sc-publish-pin.toml.example and run --upgrade")
pin = tomllib.loads(pin_path.read_text(encoding="utf-8")).get("sc-publish", {})
repository, revision = pin.get("repository"), pin.get("revision")
if not isinstance(repository, str) or not repository or not isinstance(revision, str):
    fail(f"{pin_path.relative_to(root)} must set [sc-publish] repository and revision")

listing = subprocess.run(["git", "ls-remote", "--tags", repository, "v*"],
                         capture_output=True, text=True, check=False)
if listing.returncode != 0:
    fail(f"cannot list tags of {repository}: {listing.stderr.strip()}")
commits: dict[str, str] = {}
for line in listing.stdout.splitlines():
    sha, ref = line.split("\t")
    peeled = ref.endswith("^{}")
    name = ref.removeprefix("refs/tags/").removesuffix("^{}")
    if re.fullmatch(r"v\d+\.\d+\.\d+", name) and (peeled or name not in commits):
        commits[name] = sha
if not commits:
    fail(f"{repository} has no vX.Y.Z tag yet, so there is no release to pin; "
         "remove the kit-version check until the kit is tagged")
tag = max(commits, key=lambda name: tuple(int(part) for part in name[1:].split(".")))
latest = commits[tag]

if mode == "check":
    if revision != latest:
        fail(f"pinned {revision}, latest {tag} ({latest}): run kit_version.sh --upgrade "
             "as the first step of release prep and commit it with the version bump")
    print(f"kit_version: pin matches {tag} ({latest})")
    sys.exit(0)

install_input = os.environ.get("SC_PUBLISH_INPUT")
if not install_input:
    fail("--upgrade needs SC_PUBLISH_INPUT, the install JSON path")
with tempfile.TemporaryDirectory() as temporary:
    kit = Path(temporary) / "kit"
    subprocess.run(["git", "-c", "advice.detachedHead=false", "clone", "-q", "--branch", tag, repository, str(kit)], check=True)
    head = subprocess.run(["git", "-C", str(kit), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    if head != latest:
        fail(f"{tag} resolved to {head} after clone, expected {latest}")
    installer = kit / "plugins/sc-publish/install.py"
    command = [sys.executable, str(installer), "--input", install_input, str(root)]
    plan = subprocess.run([*command[:2], "--dry-run", *command[2:]], capture_output=True, text=True,
                          check=False, cwd=root)
    if plan.returncode not in (0, 1):
        sys.stderr.write(plan.stderr)
        fail(f"install.py --dry-run at {tag} failed with exit {plan.returncode}")
    changing = re.findall(r"^--- consumer/(.+)$", plan.stdout, flags=re.MULTILINE)
    overwritten = [path for path in changing if (root / path).exists()]
    subprocess.run(command, check=True, cwd=root)
for path in overwritten:
    print(f"kit_version: overwrote {path} with the {tag} copy", file=sys.stderr)

text = pin_path.read_text(encoding="utf-8")
updated = re.sub(r'(?m)^(revision\s*=\s*)"[^"]*"', lambda match: f'{match.group(1)}"{latest}"', text, count=1)
pin_path.write_text(updated, encoding="utf-8")
if updated == text and not changing:
    print(f"kit_version: already at {tag} ({latest}); nothing changed")
else:
    print(f"kit_version: upgraded to {tag} ({latest}); commit it with the release's version bump")
PY
exit
}
