"""Retry an opted-in cargo publish only when crates.io states a 429 wait."""

from __future__ import annotations

import email.utils
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Callable

_STATUS_429 = re.compile(r"\bstatus\s+429\b", re.IGNORECASE)
_RETRY_AFTER = re.compile(
    r"Retry-After:?\s*(\d+|[A-Z][a-z]{2}, \d{1,2} [A-Z][a-z]{2} \d{4} [\d:]+ GMT)",
    re.IGNORECASE,
)
_CRATES_WAIT = re.compile(r"try again after ([A-Z][a-z]{2}, \d{1,2} [A-Z][a-z]{2} \d{4} [\d:]+ GMT)")
MAX_ATTEMPTS = 5
MAX_WAIT_SECONDS = 600


def stated_wait_seconds(text: str, now: datetime) -> float | None:
    """Return crates.io's explicit wait only for a reported HTTP 429."""
    if not _STATUS_429.search(text):
        return None
    retry_after = _RETRY_AFTER.search(text)
    if retry_after:
        value = retry_after.group(1)
        if value.isdigit():
            return float(value)
        return max(0.0, (email.utils.parsedate_to_datetime(value) - now).total_seconds())
    date = _CRATES_WAIT.search(text)
    if date:
        retry_at = email.utils.parsedate_to_datetime(date.group(1))
        return max(0.0, (retry_at - now).total_seconds())
    return None


def call_with_retry(
    call: Callable[[], tuple[int, str, str]],
    *,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    max_attempts: int = MAX_ATTEMPTS,
) -> tuple[int, str, str]:
    """Retry only a failed cargo publish with a 429 and stated wait."""
    for attempt in range(max_attempts):
        result = call()
        status, stdout, stderr = result
        if status == 0 or attempt + 1 == max_attempts:
            return result
        wait = stated_wait_seconds(stdout + "\n" + stderr, now())
        if wait is None:
            return result
        wait = min(wait, float(MAX_WAIT_SECONDS))
        print(f"crates.io returned HTTP 429; retrying after {wait:.0f}s", file=sys.stderr)
        if wait:
            sleep(wait)
    raise AssertionError("unreachable")


def run_command(command: list[str]) -> tuple[int, str, str]:
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.returncode, result.stdout, result.stderr


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "--" or len(argv) == 1:
        raise SystemExit("usage: retry_cargo_publish.py -- cargo publish [args...]")
    command = argv[1:]
    return call_with_retry(lambda: run_command(command))[0]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
