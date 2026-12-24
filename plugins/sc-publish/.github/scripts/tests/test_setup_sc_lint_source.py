"""Immutable checkout, provenance-mode and platform contracts for source setup."""
import importlib.util
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import yaml
import shutil
import tarfile
import zipfile
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'setup_sc_lint_source.py'
spec = importlib.util.spec_from_file_location('setup_source', SCRIPT)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class SourceSetupTests(unittest.TestCase):
    def test_refs_are_full_immutable_sha_only(self):
        for ref in ('main', 'v0.6.0', 'HEAD', 'abc123', 'a'*39, 'z'*40, 'a'*40+'\n', '--help', None):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                setup.revision(ref)
        self.assertEqual(setup.revision('a'*40), 'a'*40)

    def test_execution_smoke_retains_reported_findings(self):
        result = {'ok': True, 'data': {'status': 'fail', 'diagnostics': ['visible finding']}}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            setup.report_lint_smoke(result)
        self.assertIn('visible finding', output.getvalue())
        self.assertIn('reported lint status=fail', output.getvalue())
        for value in ({'ok': False}, {'ok': True, 'error': {'code': 'CLI.CONFIG_ERROR'}}):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, 'root discovery failed'):
                setup.report_lint_smoke(value)

    def test_paths_match_actual_unix_and_windows_helper_lookup(self):
        root = Path('consumer/.sc-lint/venv')
        self.assertEqual(setup.python_path(root, False), root / 'bin/python3')
        self.assertEqual(setup.python_path(root, True), root / 'Scripts/python.exe')

    def test_manifest_selection_is_opt_in_and_conflicts_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'manifest.toml'
            self.assertEqual(setup.selected_revision('', path), '')
            path.write_text('[project]\nsc_lint_source_revision="' + 'a'*40 + '"\n')
            self.assertEqual(setup.selected_revision('', path), 'a'*40)
            self.assertEqual(setup.selected_revision('a'*40, path), 'a'*40)
            with self.assertRaisesRegex(ValueError, 'differs'):
                setup.selected_revision('b'*40, path)
            for value in ('"main"', '""', 'false', '12'):
                path.write_text('[project]\nsc_lint_source_revision=' + value)
                with self.assertRaises(ValueError):
                    setup.selected_revision('', path)

    def test_real_git_checkout_must_match_exact_requested_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            origin = root / 'origin'
            origin.mkdir()
            setup.run(['git', 'init', '-q'], origin)
            (origin/'Cargo.lock').write_text('reviewed source')
            setup.run(['git', 'add', '.'], origin)
            setup.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test', 'commit', '-qm', 'source'], origin)
            sha = setup.run(['git', 'rev-parse', 'HEAD'], origin)
            target = root / 'checkout'
            setup.checkout(str(origin), sha, target)
            setup.verify_checkout(target, sha)
            with self.assertRaisesRegex(ValueError, 'does not match'):
                setup.verify_checkout(target, '0'*40)
            (target/'Cargo.lock').write_text('changed')
            with self.assertRaises(subprocess.CalledProcessError):
                setup.verify_checkout(target, sha)
            with self.assertRaises(subprocess.CalledProcessError):
                setup.checkout(str(origin), '0'*40, root/'missing')

    def test_release_cannot_silently_reuse_source_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'.sc-lint').mkdir()
            (root/'.sc-lint/source-install.json').write_text('{}')
            env = dict(os.environ, GITHUB_WORKSPACE=str(root), GITHUB_ENV=str(root/'env'), SC_LINT_SOURCE_REVISION_INPUT='')
            result = subprocess.run([sys.executable, SCRIPT, 'resolve'], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('cannot reuse', result.stderr)
            self.assertFalse((root/'env').exists())

    def test_default_action_resolution_needs_no_python_on_unix_or_windows(self):
        action = SCRIPT.parents[1] / 'actions/setup-sc-lint/action.yml'
        steps = yaml.safe_load(action.read_text())['runs']['steps']
        for label, shell in (('Unix', 'bash'), ('Windows', 'pwsh')):
            if not shutil.which(shell):
                continue
            with self.subTest(platform=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root/'release').mkdir()
                (root/'release/publish-artifacts.toml').write_text('[project]\nname="old-consumer"\n')
                # Any helper invocation fails: default mode must not reach Python.
                helper = root/'.github/scripts/setup_sc_lint_source.py'
                helper.parent.mkdir(parents=True)
                helper.write_text('raise RuntimeError("default release must not invoke source helper")')
                step = next(x for x in steps if x['name'] == f'Resolve immutable sc-lint source ({label})')
                script = root / ('resolve.ps1' if label == 'Windows' else 'resolve.sh')
                script.write_text(step['run'])
                env = dict(os.environ, GITHUB_ENV=str(root/'env'), SC_LINT_SOURCE_REVISION_INPUT='')
                cmd = [shell, '-NoProfile', '-File', str(script)] if label == 'Windows' else [shell, str(script)]
                result = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root/'env').read_text().strip(), 'SC_LINT_SOURCE_REVISION=')

    def test_action_default_meets_sc_lint_0_8_4_floor(self):
        action = SCRIPT.parents[1] / 'actions/setup-sc-lint/action.yml'
        manifest = yaml.safe_load(action.read_text())
        version = manifest['inputs']['version']['default']
        self.assertRegex(version, r'^\d+\.\d+\.\d+$')
        self.assertGreaterEqual(tuple(int(part) for part in version.split('.')), (0, 8, 4))

    def test_subprocess_timeout_fails_with_command_context(self):
        # Controlled TimeoutExpired at the subprocess boundary: no process is
        # started and nothing depends on wall-clock timing or scheduling.
        command = ['controlled-command', Path('argument')]
        timeout = subprocess.TimeoutExpired(['controlled-command', 'argument'], 7)
        with mock.patch.object(setup.subprocess, 'run', side_effect=timeout) as run:
            with self.assertRaises(RuntimeError) as caught:
                setup.run(command, Path('.'), timeout=7)
        self.assertEqual(
            str(caught.exception),
            "sc-lint source command timed out after 7s: ['controlled-command', 'argument']",
        )
        self.assertIs(caught.exception.__cause__, timeout)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ['controlled-command', 'argument'])
        self.assertEqual(run.call_args.kwargs['timeout'], 7)
        self.assertEqual(setup.BUILD_TIMEOUT_SECONDS, 1800)
        self.assertLess(setup.PROBE_TIMEOUT_SECONDS, setup.SETUP_TIMEOUT_SECONDS)

    def test_existing_python_environment_rejected_before_fetch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'.sc-lint/venv').mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'fresh consumer'):
                setup.install('example/unavailable', 'a'*40, root, root)
            self.assertEqual(list(root.glob('sc-lint-source-*')), [])


# Execute the shipped release steps with deterministic, local download archives.
_RELEASE_CASES = [
    ('legacy', False, 'crate_version', 'runner', False, False),
    ('current-version-field', False, 'version', 'runner', False, False),
    ('nested-only-prerelease', True, 'version', 'prerelease', False, False),
    ('nested-no-helpers', True, 'version', 'none', False, False),
    ('wrong-version', False, 'crate_version', 'runner', True, False),
    ('missing-sibling', False, 'crate_version', 'runner', False, True),
]


def _release_archive(path, members, windows):
    if windows:
        with zipfile.ZipFile(path, 'w') as archive:
            for name, data in members.items():
                archive.writestr(name, data)
    else:
        with tarfile.open(path, 'w:gz') as archive:
            for name, data in members.items():
                payload = data.encode()
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                info.mode = 0o755
                archive.addfile(info, io.BytesIO(payload))


@pytest.mark.parametrize('shell', ['bash', 'pwsh'])
@pytest.mark.parametrize('case,nested,field,utilities,wrong,missing', _RELEASE_CASES,
                         ids=[row[0] for row in _RELEASE_CASES])
def test_release_steps_handle_published_archive_contracts(tmp_path, shell, case, nested, field, utilities, wrong, missing):
    if not shutil.which(shell):
        pytest.skip(shell + ' is not installed')
    windows = shell == 'pwsh'
    version = '0.4.0' if field == 'crate_version' else '0.8.4'
    target = 'x86_64-pc-windows-msvc' if windows else 'x86_64-unknown-linux-gnu'
    prefix = f'sc-lint_{version}_{target}/bin/' if nested else ''
    document = json.dumps({'ok': True, 'data': {field: '0.0.0' if wrong else version}})
    binary = tmp_path / ('binary.zip' if windows else 'binary.tar.gz')
    names = ['sc-lint', 'sc-lint-boundary', 'sc-lint-portability', 'sc-lint-runtime']
    if missing:
        names.remove('sc-lint-runtime')
    executable = '#!/bin/sh\nprintf \'%s\\n\' \'' + document + "'\n"
    _release_archive(binary, {prefix + name + ('.exe' if windows else ''): executable for name in names}, windows)
    source = tmp_path / ('source.zip' if windows else 'source.tar.gz')
    helpers = {'source/.just/run_lint.py': 'runner', 'source/.just/helper.py': 'helper'} if utilities == 'runner' else {}
    if utilities == 'prerelease':
        helpers['source/.just/prerelease_tag.py'] = 'must not overwrite consumer'
    helpers['source/README.md'] = 'release source'
    _release_archive(source, helpers, windows)
    workspace, runner, tools = (tmp_path / name for name in ('consumer', 'runner', 'tools'))
    for path in (workspace, runner, tools):
        path.mkdir()
    (workspace / '.just').mkdir()
    sentinel = workspace / '.just/prerelease_tag.py'
    sentinel.write_text('consumer-owned')
    # No network is reachable through these download stand-ins.
    curl = tools / 'curl'
    curl.write_text('''#!/bin/sh
while [ "$#" -gt 0 ]; do
  case "$1" in --output) output="$2"; shift 2 ;; *) url="$1"; shift ;; esac
done
case "$url" in */archive/*) input="$STUB_SOURCE" ;; *) input="$STUB_BINARY" ;; esac
cp "$input" "$output"
''')
    curl.chmod(0o755)
    github_path = tmp_path / 'github-path'
    env = dict(os.environ, RUNNER_TEMP=str(runner), RUNNER_OS='Linux', RUNNER_ARCH='X64',
               GITHUB_WORKSPACE=str(workspace), GITHUB_PATH=str(github_path), SC_LINT_VERSION=version,
               SC_LINT_REPOSITORY='example/sc-lint', STUB_BINARY=str(binary), STUB_SOURCE=str(source),
               STUB_VERSION_JSON=document, PATH=str(tools) + os.pathsep + os.environ['PATH'])
    action = SCRIPT.parents[1] / 'actions/setup-sc-lint/action.yml'
    steps = yaml.safe_load(action.read_text())['runs']['steps']
    suffix = 'Windows' if windows else 'Unix'
    names = [f'Install sc-lint release ({suffix})',
             'Verify sc-lint version contract' + (' (Windows)' if windows else ''),
             f'Materialize pinned sc-lint Python utilities ({suffix})']
    prelude = '''$ErrorActionPreference = 'Stop'
function Invoke-WebRequest {
  param($Uri, $OutFile)
  $inputPath = if ($Uri -like '*/archive/*') { $env:STUB_SOURCE } else { $env:STUB_BINARY }
  Copy-Item -LiteralPath $inputPath -Destination $OutFile
}
function sc-lint { $env:STUB_VERSION_JSON }
''' if windows else ''
    results = []
    for index, name in enumerate(names):
        body = next(step['run'] for step in steps if step['name'] == name)
        script = tmp_path / (f'step-{index}.ps1' if windows else f'step-{index}.sh')
        script.write_text(prelude + body)
        command = [shell, '-NoProfile', '-File', str(script)] if windows else [shell, str(script)]
        result = subprocess.run(command, cwd=workspace, env=env, capture_output=True, text=True, timeout=30)
        results.append(result)
        if result.returncode:
            break
        if index == 0:
            installed = Path(github_path.read_text(encoding='utf-8-sig').strip())
            assert installed.name == ('bin' if nested else target)
            assert (installed / ('sc-lint.exe' if windows else 'sc-lint')).is_file()
            env['PATH'] = str(installed) + os.pathsep + env['PATH']
    if wrong or missing:
        assert results[-1].returncode != 0
        assert len(results) == (1 if missing else 2)
        assert ('missing sibling' if missing else ('expected version ' if windows else 'expected ') + version) in results[-1].stderr
    else:
        assert len(results) == 3 and all(result.returncode == 0 for result in results), [
            (result.stdout, result.stderr) for result in results]
        if utilities == 'runner':
            assert (workspace / '.just/run_lint.py').read_text() == 'runner'
            assert (workspace / '.just/helper.py').read_text() == 'helper'
            assert (workspace / '.just/.sc-lint-runtime-version').read_text().strip() == version
        else:
            assert sorted(path.name for path in (workspace / '.just').iterdir()) == ['prerelease_tag.py']
        assert sentinel.read_text() == 'consumer-owned'


if __name__ == '__main__':
    unittest.main()
