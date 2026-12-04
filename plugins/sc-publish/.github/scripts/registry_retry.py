"""Retry registry calls that fail with HTTP 429 or 5xx, honouring the server's wait.

A call that succeeds, or fails for any other reason, runs exactly once, as before.
crates.io answers a burst of new crate names with 429 and "try again after
<date>"; waiting until that date paces new-crate publication without any
consumer configuration.

CLI: ``registry_retry.py -- <command> [args...]`` runs the command with stdout
untouched and stderr passed through unchanged, and exits with its final status.
"""
from __future__ import annotations

import email.utils
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Callable

MAX_ATTEMPTS = 5
BACKOFF_SECONDS = 30  # doubled per retry when the registry states no wait

_STATUS = re.compile(
    r"(?:[Ss]tatus(?: code)?:?|HTTPError:|HTTP(?:/[\d.]+)?|\bE)\s*\(?\s*(429|5\d\d)\b"
)
_RETRY_AFTER_SECONDS = re.compile(r"Retry-After:?\s*(\d+)", re.IGNORECASE)
_TRY_AGAIN_AFTER = re.compile(r"try again after ([A-Z][a-z]{2}, \d{1,2} [A-Z][a-z]{2} \d{4} [\d:]+ GMT)")


def retryable_status(text: str) -> int | None:
    """Return the 429/5xx status a registry failure reports, or None."""
    match = _STATUS.search(text or "")
    return int(match.group(1)) if match else None


def retry_after_seconds(text: str, now: datetime) -> float | None:
    """Return the wait a registry asked for (seconds or an HTTP date), or None."""
    text = text or ""
    match = _RETRY_AFTER_SECONDS.search(text)
    if match:
        return float(match.group(1))
    match = _TRY_AGAIN_AFTER.search(text) or re.search(
        r"Retry-After:?\s*([A-Z][a-z]{2}, \d{1,2} [A-Z][a-z]{2} \d{4} [\d:]+ GMT)", text
    )
    if match:
        when = email.utils.parsedate_to_datetime(match.group(1))
        return max(0.0, (when - now).total_seconds())
    return None


def call_with_retry(
    call: Callable[[], tuple[int, str]],
    *,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    max_attempts: int = MAX_ATTEMPTS,
    log: Callable[[str], None] = lambda message: print(message, file=sys.stderr),
):
    """Run ``call`` until it succeeds, fails non-retryably, or attempts run out.

    ``call`` returns ``(status, diagnostic_text)``; status 0 is success. The
    last call's full return value is returned.
    """
    for attempt in range(1, max_attempts + 1):
        result = call()
        status, text = result[0], result[1]
        if status == 0 or attempt == max_attempts:
            return result
        http_status = retryable_status(text)
        if http_status is None:
            return result
        wait = retry_after_seconds(text, now())
        if wait is None:
            wait = float(BACKOFF_SECONDS * 2 ** (attempt - 1))
        log(f"registry returned HTTP {http_status}; retrying in {wait:.0f}s (attempt {attempt + 1} of {max_attempts})")
        if wait > 0:
            sleep(wait)
    raise AssertionError("unreachable")


def run_command(command: list[str]) -> tuple[int, str]:
    """Run a command, passing stderr through unchanged while keeping a copy."""
    process = subprocess.Popen(command, stderr=subprocess.PIPE, text=True)
    captured = []
    assert process.stderr is not None
    for line in process.stderr:
        sys.stderr.write(line)
        sys.stderr.flush()
        captured.append(line)
    return process.wait(), "".join(captured)


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "--" or len(argv) < 2:
        raise SystemExit("usage: registry_retry.py -- <command> [args...]")
    return call_with_retry(lambda: run_command(argv[1:]))[0]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
