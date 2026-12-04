"""Deterministic tests for registry 429/5xx retry: injected clock and sleep, scripted responses."""
from __future__ import annotations

from datetime import datetime, timezone
import sys
from pathlib import Path
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import registry_retry  # noqa: E402
import release_manifest  # noqa: E402

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
CRATES_429 = (
    "the remote server responded with an error (status 429 Too Many Requests): You have published too many "
    "new crates in a short period of time. Please try again after Thu, 03 Dec 2026 12:10:00 GMT or email "
    "help@crates.io to have your limit increased."
)


def scripted(*responses):
    calls = []

    def call():
        calls.append(len(calls))
        return responses[len(calls) - 1]

    return call, calls


def run(call, **kwargs):
    sleeps = []
    result = registry_retry.call_with_retry(call, sleep=sleeps.append, now=lambda: NOW, log=lambda _: None, **kwargs)
    return result, sleeps


def test_success_runs_once_without_waiting():
    call, calls = scripted((0, ""))
    assert run(call) == ((0, ""), [])
    assert calls == [0]


def test_non_registry_failure_is_not_retried():
    call, calls = scripted((101, "error: crate version `1.0.0` is already uploaded (status 400 Bad Request)"))
    result, sleeps = run(call)
    assert result[0] == 101 and sleeps == [] and calls == [0]


def test_crates_io_new_crate_limit_waits_until_the_stated_time():
    call, calls = scripted((101, CRATES_429), (0, ""))
    assert run(call) == ((0, ""), [600.0])
    assert len(calls) == 2


def test_retry_after_seconds_is_honoured():
    call, _ = scripted((1, "HTTPError: 503 Service Unavailable Retry-After: 7"), (0, ""))
    assert run(call)[1] == [7.0]


def test_server_errors_without_a_stated_wait_back_off_then_stop():
    failure = (1, "npm error code E502")
    call, calls = scripted(*[failure] * 5)
    result, sleeps = run(call)
    assert result == failure
    assert sleeps == [30.0, 60.0, 120.0, 240.0]
    assert len(calls) == 5


def test_status_detection():
    assert registry_retry.retryable_status("HTTPError: 429 Too Many Requests from https://upload.pypi.org/") == 429
    assert registry_retry.retryable_status("(status 503 Service Unavailable)") == 503
    assert registry_retry.retryable_status("npm error code E429") == 429
    assert registry_retry.retryable_status("status 404") is None
    assert registry_retry.retryable_status("compiled 503 crates in 429s") is None


def test_registry_lookup_retries_429_with_retry_after_header():
    def http_error(code, headers):
        return urllib.error.HTTPError("https://registry.invalid", code, "", headers, None)

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    sleeps = []
    with patch("urllib.request.urlopen", side_effect=[http_error(429, {"Retry-After": "3"}), http_error(502, {}), Response()]):
        state = release_manifest.registry_version_state(
            "https://registry.invalid", sleep=sleeps.append, now=lambda: NOW)
    assert state == "published"
    assert sleeps == [3.0, 60.0]


TWINE_429_STDOUT = (
    "Uploading distributions to https://upload.pypi.org/legacy/\n"
    "Uploading example-1.0.0-py3-none-any.whl\n"
    "\x1b[31mERROR   \x1b[0m HTTPError: \x1b[1;36m429\x1b[0m Too Many Requests from https://upload.pypi.org/legacy/\n"
    "         Too Many Requests\n"
)


def test_twine_failure_on_stdout_with_ansi_codes_is_retried(tmp_path, capsys):
    counter = tmp_path / "attempts"
    script = (
        "import pathlib, sys\n"
        f"p = pathlib.Path({str(counter)!r})\n"
        "n = int(p.read_text()) if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
        f"if n == 0:\n    sys.stdout.write({TWINE_429_STDOUT!r}); sys.exit(1)\n"
        "print('View at: https://pypi.org/project/example/1.0.0/')\n"
    )
    result, sleeps = run(lambda: registry_retry.run_command([sys.executable, "-c", script]))
    assert result[0] == 0
    assert sleeps == [30.0]
    assert counter.read_text() == "2"
    out = capsys.readouterr().out
    assert "Too Many Requests" in out and "View at:" in out


def test_stated_wait_is_capped():
    call, _ = scripted((1, "status 429 Retry-After: 86400"), (0, ""))
    assert run(call)[1] == [float(registry_retry.MAX_WAIT_SECONDS)]
