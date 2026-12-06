"""Deterministic tests for opted-in, stated-wait crates.io publication retries."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import release_manifest  # noqa: E402
import retry_cargo_publish  # noqa: E402

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def test_only_429_with_explicit_wait_is_retryable():
    message = "status 429 Too Many Requests. Please try again after Sun, 06 Dec 2026 12:10:00 GMT"
    assert retry_cargo_publish.stated_wait_seconds(message, NOW) == 600.0
    assert retry_cargo_publish.stated_wait_seconds("status 429 Too Many Requests", NOW) is None
    assert retry_cargo_publish.stated_wait_seconds("status 503 Retry-After: 30", NOW) is None
    assert retry_cargo_publish.stated_wait_seconds("status 400 Retry-After: 30", NOW) is None


def test_retry_after_seconds_and_http_date_are_parsed():
    assert retry_cargo_publish.stated_wait_seconds(
        "status 429 Retry-After: 7", NOW
    ) == 7.0
    assert retry_cargo_publish.stated_wait_seconds(
        "status 429 Retry-After: Sun, 06 Dec 2026 12:00:07 GMT", NOW
    ) == 7.0


def test_scripted_retry_waits_only_for_stated_429():
    results = iter(
        [
            (1, "", "status 429 Too Many Requests. try again after Sun, 06 Dec 2026 12:10:00 GMT"),
            (0, "published", ""),
        ]
    )
    calls, sleeps = [], []

    def call():
        calls.append(1)
        return next(results)

    result = retry_cargo_publish.call_with_retry(
        call, sleep=sleeps.append, now=lambda: NOW
    )
    assert result == (0, "published", "")
    assert len(calls) == 2
    assert sleeps == [600.0]


def test_non_429_and_unstated_429_run_once():
    for response in ((1, "", "status 503 Retry-After: 60"), (1, "", "status 429")):
        calls = []

        def call():
            calls.append(1)
            return response

        result = retry_cargo_publish.call_with_retry(call, sleep=lambda _: None)
        assert result == response
        assert len(calls) == 1


def test_stated_wait_is_capped_and_retries_stop_after_five_attempts():
    response = (1, "", "status 429 Retry-After: 3600")
    assert retry_cargo_publish.stated_wait_seconds(response[2], NOW) == 3600.0
    calls, sleeps = [], []

    def call():
        calls.append(1)
        return response

    result = retry_cargo_publish.call_with_retry(
        call, sleep=sleeps.append, now=lambda: NOW
    )
    assert result == response
    assert len(calls) == retry_cargo_publish.MAX_ATTEMPTS
    assert sleeps == [float(retry_cargo_publish.MAX_WAIT_SECONDS)] * (
        retry_cargo_publish.MAX_ATTEMPTS - 1
    )


def test_manifest_opt_in_preserves_default_plan_output(tmp_path: Path, capsys):
    manifest = tmp_path / "publish-artifacts.toml"
    prefix = """[[crates]]
artifact = "crate-a"
package = "crate-a"
cargo_toml = "crates/crate-a/Cargo.toml"
publish_order = 1
wait_after_publish_seconds = 0
"""
    manifest.write_text(prefix)
    release_manifest.cmd_list_publish_plan(
        SimpleNamespace(manifest=str(manifest), include_manifest=False, include_visibility=False)
    )
    assert capsys.readouterr().out == "crate-a|0\n"

    manifest.write_text(prefix + "\n[publish_plan]\nretry_stated_crates_io_429 = true\n")
    release_manifest.cmd_list_publish_plan(
        SimpleNamespace(manifest=str(manifest), include_manifest=False, include_visibility=False)
    )
    assert capsys.readouterr().out == "crate-a|0|true\n"

