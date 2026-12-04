"""Consumer checks use the existing preflight verdict."""
from pathlib import Path
import shutil
import subprocess

RUNNER = Path(__file__).resolve().parents[1] / "run-consumer-preflight.sh"


def setup_repo(tmp_path):
    script = tmp_path / ".github/scripts/run-consumer-preflight.sh"
    script.parent.mkdir(parents=True)
    shutil.copyfile(RUNNER, script)
    (tmp_path / "release").mkdir()
    return script


def run(script):
    return subprocess.run(["bash", str(script)], capture_output=True, text=True)


def test_no_checks_declared_is_noop(tmp_path):
    script = setup_repo(tmp_path)
    assert run(script).returncode == 0
    (tmp_path / "release/publish-preflight.toml").write_text("schema_version = 1\n")
    assert run(script).returncode == 0


def test_check_outcomes_and_stderr(tmp_path):
    script = setup_repo(tmp_path)
    (tmp_path / "release/publish-preflight.toml").write_text(
        "[[checks]]\nid = 'failure'\nrun = \"printf 'diagnostic!\\n' >&2; exit 7\"\n"
        "[[checks]]\nid = 'later'\nrun = 'exit 0'\n"
    )
    result = run(script)
    assert result.returncode == 1
    assert "diagnostic!\n" in result.stderr
    assert "failure: exit 7" in result.stdout
    assert "later: exit 0" in result.stdout


def test_bad_configuration_rejected_before_any_command(tmp_path):
    script = setup_repo(tmp_path)
    (tmp_path / "release/publish-preflight.toml").write_text(
        "[[checks]]\nid='first'\nrun='touch should-not-exist'\n"
        "[[checks]]\nid='invalid'\nrun=123\n"
    )
    assert run(script).returncode == 1
    assert not (tmp_path / "should-not-exist").exists()


RELEASE_WORKFLOW = Path(__file__).resolve().parents[2] / "workflows/release.yml"


def release_jobs():
    import yaml

    return yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def needs_of(job):
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def test_release_runs_consumer_checks_first_and_every_job_needs_them():
    jobs = release_jobs()
    first = jobs["consumer-preflight"]
    assert needs_of(first) == []
    checkout = first["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert first["steps"][-1]["run"] == "bash .github/scripts/run-consumer-preflight.sh"
    assert "if" not in first["steps"][-1]

    def ancestors(name, seen=None):
        seen = set() if seen is None else seen
        for parent in needs_of(jobs[name]):
            if parent not in seen:
                seen.add(parent)
                ancestors(parent, seen)
        return seen

    for name in jobs:
        if name != "consumer-preflight":
            assert "consumer-preflight" in ancestors(name), name


def run_first_job(tmp_path, manifest_text):
    """Run the first release job's shell steps, as written, in a consumer checkout."""
    import os
    import sys

    script = setup_repo(tmp_path)
    if manifest_text is not None:
        (tmp_path / "release/publish-preflight.toml").write_text(manifest_text)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "python3").symlink_to(sys.executable)
    output = tmp_path / "github_output"
    output.write_text("")
    env = dict(os.environ, PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}", GITHUB_OUTPUT=str(output))
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "c"], cwd=tmp_path, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True,
                          capture_output=True, text=True).stdout.strip()
    steps = {step.get("id"): step for step in release_jobs()["consumer-preflight"]["steps"]}
    detect = subprocess.run(["bash", "-c", steps["declared"]["run"]], cwd=tmp_path, env=env,
                            capture_output=True, text=True)
    assert detect.returncode == 0, detect.stderr
    runner = subprocess.run(["bash", "-c", release_jobs()["consumer-preflight"]["steps"][-1]["run"]],
                            cwd=tmp_path, env=env, capture_output=True, text=True)
    assert script.exists()
    outputs = output.read_text()
    assert outputs.endswith(f"checked_sha={head}\n")
    return outputs.removesuffix(f"checked_sha={head}\n"), runner


def test_release_first_job_is_noop_for_consumers_without_declared_checks(tmp_path):
    for case, manifest in (("absent", None), ("empty", "schema_version = 1\n")):
        root = tmp_path / case
        root.mkdir()
        outputs, runner = run_first_job(root, manifest)
        assert outputs == "declared=false\n"
        assert runner.returncode == 0, runner.stderr
        assert "FAIL" not in runner.stdout + runner.stderr


def test_release_first_job_fails_on_a_failing_declared_check(tmp_path):
    outputs, runner = run_first_job(tmp_path, "[[checks]]\nid = 'broken'\nrun = 'exit 3'\n")
    assert outputs == "declared=true\n"
    assert runner.returncode == 1
    assert "FAIL broken: exit 3" in runner.stderr


def run_commit_gate(declared, checked, released):
    """Run gate-and-tag's preflight-commit step, as written, when its condition holds."""
    import os

    jobs = release_jobs()
    assert jobs["consumer-preflight"]["outputs"]["checked_sha"] == "${{ steps.declared.outputs.checked_sha }}"
    step = next(s for s in jobs["gate-and-tag"]["steps"] if s.get("id") == "preflight_commit")
    assert step["if"] == "${{ needs.consumer-preflight.outputs.declared == 'true' }}"
    assert step["env"]["RELEASE_SHA"] == "${{ steps.release_gate.outputs.release_sha }}"
    if declared != "true":
        return None  # the step is skipped: nothing runs for non-declaring consumers
    env = dict(os.environ, CHECKED_SHA=checked, RELEASE_SHA=released)
    return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)


def test_release_refuses_a_commit_other_than_the_one_preflight_checked():
    a, b = "a" * 40, "b" * 40
    assert run_commit_gate("true", a, a).returncode == 0
    refused = run_commit_gate("true", a, b)
    assert refused.returncode == 1
    assert f"ran on {a}, but the release commit is {b}" in refused.stderr
    assert run_commit_gate("true", "", b).returncode == 1
    assert run_commit_gate("false", a, b) is None


def test_consumer_preflight_job_has_release_preflight_token_scope():
    import yaml

    preflight = yaml.safe_load((RELEASE_WORKFLOW.parent / "release-preflight.yml").read_text(encoding="utf-8"))
    assert release_jobs()["consumer-preflight"]["permissions"] == preflight["permissions"] == "read-all"
