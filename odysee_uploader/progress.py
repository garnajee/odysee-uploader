"""Upload progress display."""

from __future__ import annotations

import sys
import time

from .util import format_bytes


class ProgressPrinter:
    """Display percentage, throughput, and volumes on ``stderr``.

    The display is throttled to two refreshes per second to avoid flooding
    terminals and CI logs.
    """

    def __init__(self, total: int, label: str = "upload") -> None:
        self.total = max(1, total)
        self.label = label
        self.last_time = 0.0
        self.last_value = -1
        self.start_time = time.time()

    def __call__(self, value: int) -> None:
        now = time.time()
        if value < self.last_value:
            # Resume after a retry: accept the lower value without spamming.
            self.last_value = value
        if now - self.last_time < 0.5 and value < self.total:
            return
        self.last_time = now
        self.last_value = value

        percent = 100.0 * value / self.total
        elapsed = max(0.001, now - self.start_time)
        speed = value / elapsed
        print(
            "\r  %s: %6.2f%%  %s / %s  (%s/s)"
            % (
                self.label,
                percent,
                format_bytes(value),
                format_bytes(self.total),
                format_bytes(int(speed)),
            ),
            end="",
            file=sys.stderr,
            flush=True,
        )
        if value >= self.total:
            print(file=sys.stderr)

    def close(self) -> None:
        if self.last_value < self.total:
            print(file=sys.stderr)


__all__ = ["ProgressPrinter"]
