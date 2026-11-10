"""Application error hierarchy.

All business errors inherit from :class:`OdyseeUploaderError`, allowing the
entry points to distinguish expected errors from real bugs. Authentication
errors have their own class so they can return a distinct exit code (2).
"""

from __future__ import annotations


class OdyseeUploaderError(Exception):
    """Expected application error."""


class ConfigurationError(OdyseeUploaderError):
    """Missing, unreadable, or invalid configuration."""


class PreparationError(OdyseeUploaderError):
    """Error while preparing a video."""


class MediaError(PreparationError):
    """ffprobe/ffmpeg error or incompatible media."""


class MetadataError(PreparationError):
    """Error while building claim metadata."""


class PackageError(OdyseeUploaderError):
    """Invalid OdyseeSync package or package that cannot be built."""


class AuthenticationError(OdyseeUploaderError):
    """Missing, invalid, or rejected token."""


class UploadNotFoundError(OdyseeUploaderError):
    """The TUS upload no longer exists on the server (403/404/410)."""


class PublishFailedError(OdyseeUploaderError):
    """The remote ``stream_create`` query reached a terminal failure."""


class PublishTimeoutError(OdyseeUploaderError):
    """The remote publication is still unresolved after the polling deadline."""


class HttpError(OdyseeUploaderError):
    """Unexpected HTTP response."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = body
        self.headers = headers or {}

    def body_text(self, limit: int = 1000) -> str:
        """Return the response body as text, truncated for logs."""
        try:
            return self.body.decode("utf-8", "replace")[:limit]
        except Exception:
            return repr(self.body[:limit])


class RetryableHttpError(HttpError):
    """Temporary error: 409, 423, 429, 5xx, or network interruption."""


__all__ = [
    "AuthenticationError",
    "ConfigurationError",
    "HttpError",
    "MediaError",
    "MetadataError",
    "OdyseeUploaderError",
    "PackageError",
    "PreparationError",
    "PublishFailedError",
    "PublishTimeoutError",
    "RetryableHttpError",
    "UploadNotFoundError",
]
