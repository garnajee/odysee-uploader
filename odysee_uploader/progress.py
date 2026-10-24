"""Affichage de la progression d'un upload."""

from __future__ import annotations

import sys
import time

from .util import format_bytes


class ProgressPrinter:
    """Affiche pourcentage, débit et volumes sur ``stderr``.

    L'affichage est limité à deux rafraîchissements par seconde pour ne pas
    saturer les terminaux et les logs CI.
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
            # Reprise après retry : on accepte la baisse sans spammer.
            self.last_value = value
        if now - self.last_time < 0.5 and value < self.total:
            return
        self.last_time = now
        self.last_value = value

        percent = 100.0 * value / self.total
        elapsed = max(0.001, now - self.start_time)
        speed = value / elapsed
        print(
            "\r  %s : %6.2f%%  %s / %s  (%s/s)"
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
