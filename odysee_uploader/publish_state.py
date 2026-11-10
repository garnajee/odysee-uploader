"""Restart-safe state for one Odysee claim publication.

Only non-secret identifiers are stored. Authentication and TUS bearer tokens
remain in memory and are deliberately excluded from the state document.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .errors import OdyseeUploaderError
from .util import read_json, utc_now_iso, write_json_atomic


PUBLISH_STATE_SCHEMA_VERSION = 1


class PublishStateStore:
    """Persist and validate progress for a single local video publication."""

    def __init__(
        self,
        path: Path | None,
        video: Path,
        claim_name: str,
        channel_id: str,
    ) -> None:
        stat = video.stat()
        self.path = path.expanduser().resolve() if path is not None else None
        self.identity: dict[str, Any] = {
            "video": str(video.resolve()),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "claim_name": claim_name,
            "channel_id": channel_id,
        }
        self.data: dict[str, Any] = {}

    def load(self, *, ignore_existing: bool = False) -> dict[str, Any]:
        """Load matching state or reject a document belonging to another video."""
        if self.path is None or ignore_existing:
            self.data = {}
            return {}
        document = read_json(self.path)
        if not document:
            if self.path.exists():
                raise OdyseeUploaderError(
                    "publish state is empty or invalid: %s; refusing a "
                    "possible duplicate upload" % self.path
                )
            self.data = {}
            return {}
        if document.get("schema_version") != PUBLISH_STATE_SCHEMA_VERSION:
            raise OdyseeUploaderError(
                "unsupported publish state schema in %s" % self.path
            )
        if document.get("identity") != self.identity:
            raise OdyseeUploaderError(
                "publish state belongs to another video or claim: %s; "
                "use --force-new-upload only after checking the remote claim"
                % self.path
            )
        self.data = document
        return dict(document)

    def save(self, phase: str, **values: Any) -> None:
        """Atomically record a phase transition and its non-secret evidence."""
        if self.path is None:
            return
        document = dict(self.data)
        document.update(values)
        document.update(
            {
                "schema_version": PUBLISH_STATE_SCHEMA_VERSION,
                "identity": self.identity,
                "phase": phase,
                "updated_at": utc_now_iso(),
            }
        )
        self.data = document
        write_json_atomic(self.path, document, mode=0o600)


__all__ = ["PUBLISH_STATE_SCHEMA_VERSION", "PublishStateStore"]
