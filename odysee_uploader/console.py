"""Sortie console cohérente pour les scripts en ligne de commande.

Les messages de progression et les avertissements vont sur ``stderr`` afin que
``--json`` puisse produire un objet propre sur ``stdout``.
"""

from __future__ import annotations

import sys


def info(message: str = "") -> None:
    """Écrit une ligne d'information sur ``stderr``."""
    print(message, file=sys.stderr)


def warn(message: str) -> None:
    """Écrit un avertissement préfixé, sur le modèle des outils Unix."""
    print("  ! %s" % message, file=sys.stderr)


def field(label: str, value: object, width: int = 11) -> None:
    """Affiche un champ aligné ``Label : valeur`` sur ``stderr``."""
    print("  %-*s: %s" % (width, label, value), file=sys.stderr)


__all__ = ["field", "info", "warn"]
