"""Upload a local thumbnail to the service used by the Odysee frontend.

The ``thumbs.odycdn.com/upload`` service expects a ``multipart/form-data``
request with a file field named ``file-input`` and an ``upload=Upload`` field.
The observed size limit is 5 MiB.
"""

from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path

from .constants import (
    DEFAULT_HTTP_TIMEOUT,
    DEFAULT_THUMBNAIL_UPLOAD,
    MAX_THUMBNAIL_SIZE,
)
from .errors import OdyseeUploaderError
from .http import HttpClient
from .util import format_bytes


class ThumbnailUploader:
    """Upload an image and return its public URL."""

    def __init__(
        self,
        http_client: HttpClient | None = None,
        endpoint: str = DEFAULT_THUMBNAIL_UPLOAD,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
        user_agent: str = "",
    ) -> None:
        self.http = http_client or HttpClient(timeout=timeout)
        self.endpoint = endpoint
        self.timeout = timeout
        self.user_agent = user_agent

    def upload(self, path: Path) -> str:
        if not path.is_file():
            raise OdyseeUploaderError("thumbnail not found: %s" % path)
        size = path.stat().st_size
        if size <= 0:
            raise OdyseeUploaderError("empty thumbnail: %s" % path)
        if size > MAX_THUMBNAIL_SIZE:
            raise OdyseeUploaderError(
                "thumbnail size %s exceeds the %s limit"
                % (format_bytes(size), format_bytes(MAX_THUMBNAIL_SIZE))
            )

        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        boundary = "----odysee-upload-%s" % os.urandom(16).hex()

        body = bytearray()
        body.extend(("--%s\r\n" % boundary).encode("ascii"))
        body.extend(
            (
                'Content-Disposition: form-data; name="file-input"; filename="%s"\r\n'
                % path.name.replace('"', "_")
            ).encode("utf-8")
        )
        body.extend(("Content-Type: %s\r\n\r\n" % mime).encode("ascii"))
        body.extend(path.read_bytes())
        body.extend(("\r\n--%s\r\n" % boundary).encode("ascii"))
        body.extend(b'Content-Disposition: form-data; name="upload"\r\n\r\n')
        body.extend(b"Upload\r\n")
        body.extend(("--%s--\r\n" % boundary).encode("ascii"))

        headers = {
            "Accept": "application/json",
            "Content-Type": "multipart/form-data; boundary=%s" % boundary,
            "Content-Length": str(len(body)),
            "Connection": "close",
        }
        if self.user_agent:
            headers["User-Agent"] = self.user_agent

        response = self.http.request(
            "POST",
            self.endpoint,
            headers=headers,
            body=bytes(body),
            timeout=self.timeout,
        )
        if response.status < 200 or response.status >= 300:
            raise OdyseeUploaderError(
                "thumbnail upload rejected (HTTP %d): %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                )
            )

        try:
            payload = json.loads(response.body.decode("utf-8"))
        except Exception as exc:
            raise OdyseeUploaderError(
                "unexpected response from the thumbnail service"
            ) from exc
        if not isinstance(payload, dict):
            raise OdyseeUploaderError("unexpected response from the thumbnail service")
        if str(payload.get("type") or "").lower() != "success":
            raise OdyseeUploaderError(
                "thumbnail upload failed: %s"
                % (payload.get("message") or payload.get("error") or payload)
            )

        url = str(payload.get("message") or payload.get("url") or "").strip()
        if not url.startswith(("https://", "http://")):
            raise OdyseeUploaderError(
                "the thumbnail service did not return a valid URL"
            )
        return url


__all__ = ["ThumbnailUploader"]
