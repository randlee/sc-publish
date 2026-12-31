"""The real Winget workflow must synchronize the fork before submission."""

import os
import subprocess
from pathlib import Path

import pytest

from test_fail_closed_probes import extract_run_block


@pytest.mark.parametrize("fail_sync", [False, True])
def test_publish_syncs_fork_with_publish_credential_before_komac(tmp_path: Path, fail_sync: bool) -> None:
    workflow = Path(__file__).resolve().parents[2] / "workflows" / "winget-publish.yml"
    script = extract_run_block(workflow.read_text(), "- name: Publish to Winget")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('''#!/bin/bash
set -eu
if [[ "$1" == api ]]; then
  printf '%s' '{"assets":[{"name":"app.zip","browser_download_url":"https://example.invalid/app.zip"}]}'
elif [[ "$1 $2" == 'repo sync' ]]; then
  [[ "$3" == 'fork-owner/winget-pkgs' && "$GH_TOKEN" == 'publish-token' ]] || exit 4
  [[ "$4" == '--source' && "$5" == 'microsoft/winget-pkgs' ]] || exit 5
  [[ "$FAIL_SYNC" != 1 ]] || exit 7
  touch "$SYNCED"
else
  exit 3
fi
''')
    komac = bin_dir / "komac"
    komac.write_text('''#!/bin/bash
set -eu
if [[ "$1" == update ]]; then
  [[ -f "$SYNCED" ]] || exit 6
  touch "$SUBMITTED"
fi
''')
    for executable in (gh, komac):
        executable.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GITHUB_TOKEN": "publish-token",
        "GH_TOKEN": "read-token",
        "KOMAC_FORK_OWNER": "fork-owner",
        "IDENTIFIER": "Example.App",
        "ASSET_PATTERN": r".*\.zip$",
        "RELEASE_TAG": "v1.2.3",
        "RELEASE_REPOSITORY": "example/app",
        "SYNCED": str(tmp_path / "synced"),
        "SUBMITTED": str(tmp_path / "submitted"),
        "FAIL_SYNC": str(int(fail_sync)),
    }
    result = subprocess.run(["bash"], input=script, text=True, capture_output=True, env=env, check=False)
    if fail_sync:
        assert result.returncode != 0
        assert not (tmp_path / "submitted").exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "synced").exists()
        assert (tmp_path / "submitted").exists()
