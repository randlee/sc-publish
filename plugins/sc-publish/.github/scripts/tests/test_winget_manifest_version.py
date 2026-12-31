from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile
from unittest.mock import patch

import pytest

from test_fail_closed_probes import extract_run_block
from test_release_artifacts import repo_root, scripts_root, write_repo_fixture
import test_install

INSTALL = test_install.INSTALL


def test_channel_config_passes_through_optional_version(tmp_path):
    _, manifest = write_repo_fixture(tmp_path, manifest_wheels=["ubuntu-latest"])
    def read():
        return subprocess.run([sys.executable, str(scripts_root() / "release_artifacts.py"),
                               "channel-config", "--manifest", str(manifest), "--channel", "winget",
                               "--tag", "v1.1.0"], cwd=tmp_path, capture_output=True, text=True)
    original = read()
    assert original.returncode == 0, original.stderr
    assert "manifest_version" not in json.loads(original.stdout)["channel"]
    text = manifest.read_text()
    manifest.write_text(text.replace('[channels.winget]\n', '[channels.winget]\nmanifest_version = "1.28.0"\n'))
    opted_in = read()
    assert opted_in.returncode == 0, opted_in.stderr
    assert json.loads(opted_in.stdout)["channel"]["manifest_version"] == "1.28.0"
    manifest.write_text(manifest.read_text().replace('manifest_version = "1.28.0"', 'manifest_version = "1.99.0"'))
    assert read().returncode != 0


def test_installer_render_preserves_original_bytes_without_opt_in(tmp_path):
    values = test_install.InstallValuesTests().valid_values()
    path = tmp_path / "input.json"
    output = tmp_path / "output.toml"
    def render():
        path.write_text(json.dumps(values))
        INSTALL.render_template(INSTALL.PACKAGE_ROOT / "release" / "publish-artifacts.toml.j2",
                                INSTALL.load_install_values(path), output)
        return output.read_bytes()
    original = render()
    template_path = INSTALL.PACKAGE_ROOT / "release" / "publish-artifacts.toml.j2"
    baseline = template_path.read_text().replace("  - channel_winget_manifest_version\n", "").replace("{{ channel_winget_manifest_version }}", "")
    baseline_template = tmp_path / "baseline.toml.j2"
    baseline_template.write_text(baseline)
    with patch.object(INSTALL, "PACKAGE_ROOT", tmp_path):
        INSTALL.render_template(baseline_template, INSTALL.load_install_values(path), output)
    assert output.read_bytes() == original
    values["channels"]["winget"]["manifest_version"] = "1.28.0"
    opted_in = render()
    assert opted_in.replace(b'\nmanifest_version = "1.28.0"', b'', 1) == original
    values["channels"]["winget"]["manifest_version"] = "1.99.0"
    with pytest.raises(Exception, match="manifest_version"):
        render()


def test_nested_paths_against_exact_selected_zip(tmp_path):
    archive = tmp_path / "asset.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("bin/app.exe", b"executable")
    url = archive.as_uri()
    manifest_dir = tmp_path / "manifests"
    manifest_dir.mkdir()
    common = 'PackageIdentifier: Example.App\nPackageVersion: 1.0.0\n'
    (manifest_dir / "app.installer.yaml").write_text(common +
        f'ManifestType: installer\nInstallers:\n  - InstallerUrl: "{url}"\n    NestedInstallerFiles:\n      - RelativeFilePath: bin/app.exe\n')
    for kind in ("version", "defaultLocale"):
        (manifest_dir / f"app.{kind}.yaml").write_text(common + f"ManifestType: {kind}\n")
    def validate(allowed):
        return subprocess.run([sys.executable, str(scripts_root() / "release_artifacts.py"),
                               "validate-winget-paths", str(manifest_dir), allowed],
                              capture_output=True, text=True)
    good = validate(url)
    assert good.returncode == 0, good.stderr
    installer = manifest_dir / "app.installer.yaml"
    installer.write_text(installer.read_text().replace("bin/app.exe", "bin/stale.exe"))
    missing = validate(url)
    assert missing.returncode != 0
    assert "nested installer path" in missing.stderr
    installer.write_text(installer.read_text().replace("bin/stale.exe", "bin/app.exe"))
    assert validate("file:///not-selected.zip").returncode != 0
    (manifest_dir / "app.version.yaml").unlink()
    assert validate(url).returncode != 0


def test_workflow_preserves_unset_commands_and_stops_before_submit_on_failed_validation(tmp_path):
    workflow = (repo_root() / ".github/workflows/winget-publish.yml").read_text()
    script = extract_run_block(workflow, "- name: Publish to Winget")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "commands"
    for name, body in {
        "gh": """if [[ "$1" == repo ]]; then
  printf 'sync %s %s\\n' "$GH_TOKEN" "$*" >> "$LOG"
else
  printf '%s\\n' '{"assets":[{"browser_download_url":"https://example.test/asset.zip","name":"asset.zip"}]}'
fi
""",
        "jq": 'printf \'%s\\n\' https://example.test/asset.zip\n',
        "komac": 'printf \'komac %s\\n\' "$*" >> "$LOG"\n',
        "komac-submit": 'printf \'submit %s\\n\' "$*" >> "$LOG"\n',
    }.items():
        f = bindir / name
        f.write_text("#!/bin/bash\n" + body)
        f.chmod(0o755)
    submit_dir = tmp_path / "submit"
    (submit_dir / "venv/bin").mkdir(parents=True)
    python = submit_dir / "venv/bin/python"
    python.write_text('#!/bin/bash\nprintf "validate\\n" >> "$LOG"\nexit 1\n')
    python.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "LOG": str(log),
           "RELEASE_TAG": "v1.2.3", "RELEASE_REPOSITORY": "example/repo", "IDENTIFIER": "Example.App",
           "ASSET_PATTERN": "*.zip", "MANIFEST_VERSION": "", "KOMAC_SUBMIT_DIR": str(submit_dir),
           "MANIFEST_OUTPUT": str(tmp_path / "out"), "GITHUB_TOKEN": "publish-token", "KOMAC_FORK_OWNER": "fork-owner"}
    plain = subprocess.run(["bash"], input=script, text=True, capture_output=True, env=env)
    assert plain.returncode == 0, plain.stderr
    assert log.read_text().splitlines() == ["sync publish-token repo sync fork-owner/winget-pkgs --source microsoft/winget-pkgs", "komac update Example.App --version 1.2.3 --submit --urls https://example.test/asset.zip", "komac cleanup --only-merged"]
    log.unlink()
    env["MANIFEST_VERSION"] = "1.28.0"
    opted_in = subprocess.run(["bash"], input=script, text=True, capture_output=True, env=env)
    assert opted_in.returncode != 0
    assert log.read_text().splitlines() == [f"komac update Example.App --version 1.2.3 --dry-run --output {tmp_path / 'out'} --urls https://example.test/asset.zip", "validate"]

    python.write_text('#!/bin/bash\nprintf "validate\\n" >> "$LOG"\nexit 0\n')
    log.unlink()
    success = subprocess.run(["bash"], input=script, text=True, capture_output=True, env=env)
    assert success.returncode == 0, success.stderr
    commands = log.read_text().splitlines()
    assert commands[1:] == ["validate", "sync publish-token repo sync fork-owner/winget-pkgs --source microsoft/winget-pkgs", f"submit submit {tmp_path / 'out'} --yes", "komac cleanup --only-merged"]
