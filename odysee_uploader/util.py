"""Small utility functions without business logic."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import platform
import time
from uuid import uuid4
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Time and files
# ---------------------------------------------------------------------------


def rfc3339_now() -> str:
    """Return the current instant in RFC 3339 with nanosecond precision."""
    nanoseconds = time.time_ns()
    seconds, fraction = divmod(nanoseconds, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + ".%09dZ" % fraction


def utc_now_iso() -> str:
    """Return the current UTC instant in ISO 8601 format (JSON metadata)."""
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    """Compute a file's SHA-256 without loading it entirely into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    """Read a JSON object, or return ``{}`` if the file is missing/invalid."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_json_atomic(path: Path, data: dict[str, Any], mode: int | None = None) -> None:
    """Write and sync JSON atomically before replacing the destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(".%s.%s.tmp" % (path.name, uuid4().hex))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if mode is not None:
        fd = os.open(str(temporary), flags, mode)
    else:
        fd = os.open(str(temporary), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(path))
        if mode is not None:
            try:
                os.chmod(str(path), mode)
            except OSError:
                pass
        directory_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def write_text_atomic(path: Path, text: str) -> None:
    """Write text atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(str(temporary), str(path))


def guess_mime_type(path: Path) -> str:
    """Guess a file's MIME type, with a generic fallback."""
    mime, _ = mimetypes.guess_type(path.name)
    return mime or "application/octet-stream"


# ---------------------------------------------------------------------------
# Display and platform
# ---------------------------------------------------------------------------


def format_bytes(value: int) -> str:
    """Format a byte count in readable units (KiB, MiB, GiB...)."""
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    number = float(value)
    for unit in units:
        if number < 1024.0 or unit == units[-1]:
            if unit == "B":
                return "%d %s" % (int(number), unit)
            return "%.2f %s" % (number, unit)
        number /= 1024.0
    return "%d B" % value


def go_platform() -> str:
    """Reproduce the platform format used by the OdyseeSync Go client."""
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
    """Build the User-Agent for the OdyseeSync transport."""
    return "OdySync/%s (%s)" % (app_version or "unknown", app_platform)


def build_access_token(access_token: str, channel_id: str) -> str:
    """Encode the token/channel_id pair expected by Receptacle."""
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
