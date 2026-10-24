"""Petites fonctions utilitaires sans dépendance métier."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import platform
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Temps et fichiers
# ---------------------------------------------------------------------------


def rfc3339_now() -> str:
    """Retourne l'instant courant en RFC 3339 avec une précision nanoseconde."""
    nanoseconds = time.time_ns()
    seconds, fraction = divmod(nanoseconds, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + ".%09dZ" % fraction


def utc_now_iso() -> str:
    """Retourne l'instant courant en ISO 8601 UTC (métadonnées JSON)."""
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    """Calcule le SHA-256 d'un fichier sans le charger entièrement en mémoire."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    """Lit un objet JSON, ou retourne ``{}`` si le fichier est absent/invalide."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_json_atomic(path: Path, data: dict[str, Any], mode: int | None = None) -> None:
    """Écrit un JSON de façon atomique (fichier temporaire puis ``os.replace``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    if mode is not None:
        fd = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
    else:
        temporary.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    os.replace(str(temporary), str(path))
    if mode is not None:
        try:
            os.chmod(str(path), mode)
        except OSError:
            pass


def write_text_atomic(path: Path, text: str) -> None:
    """Écrit un texte de façon atomique."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(str(temporary), str(path))


def guess_mime_type(path: Path) -> str:
    """Devine le type MIME d'un fichier, avec un repli générique."""
    mime, _ = mimetypes.guess_type(path.name)
    return mime or "application/octet-stream"


# ---------------------------------------------------------------------------
# Affichage et plateforme
# ---------------------------------------------------------------------------


def format_bytes(value: int) -> str:
    """Formate un nombre d'octets en unités lisibles (Kio, Mio, Gio...)."""
    units = ["o", "Kio", "Mio", "Gio", "Tio"]
    number = float(value)
    for unit in units:
        if number < 1024.0 or unit == units[-1]:
            if unit == "o":
                return "%d %s" % (int(number), unit)
            return "%.2f %s" % (number, unit)
        number /= 1024.0
    return "%d o" % value


def go_platform() -> str:
    """Reproduit le format de plateforme utilisé par le client Go OdyseeSync."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    os_name = {"darwin": "darwin", "linux": "linux", "windows": "windows"}.get(
        system, system or "unknown"
    )
    arch = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "i386": "386",
        "i686": "386",
    }.get(machine, machine or "unknown")
    return "%s_%s" % (os_name, arch)


def make_user_agent(app_version: str, app_platform: str) -> str:
    """Construit le User-Agent du transport OdyseeSync."""
    return "OdySync/%s (%s)" % (app_version or "unknown", app_platform)


def build_access_token(access_token: str, channel_id: str) -> str:
    """Encode le couple token/channel_id attendu par Receptacle."""
    raw = ("%s:%s" % (access_token, channel_id)).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


__all__ = [
    "build_access_token",
    "format_bytes",
    "go_platform",
    "guess_mime_type",
    "make_user_agent",
    "read_json",
    "rfc3339_now",
    "sha256_file",
    "utc_now_iso",
    "write_json_atomic",
    "write_text_atomic",
]
