"""Envoi d'une vignette locale au service utilisé par le frontend Odysee.

Le service ``thumbs.odycdn.com/upload`` attend un ``multipart/form-data`` avec
un champ fichier nommé ``file-input`` et un champ ``upload=Upload``. La limite
observée est de 5 Mio.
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
    """Téléverse une image et retourne son URL publique."""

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
            raise OdyseeUploaderError("vignette introuvable : %s" % path)
        size = path.stat().st_size
        if size <= 0:
            raise OdyseeUploaderError("vignette vide : %s" % path)
        if size > MAX_THUMBNAIL_SIZE:
            raise OdyseeUploaderError(
                "vignette de %s supérieure à la limite de %s"
                % (format_bytes(size), format_bytes(MAX_THUMBNAIL_SIZE))
            )

        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        boundary = "----odysee-tus-%s" % os.urandom(16).hex()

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
                "upload de la vignette refusé (HTTP %d) : %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                )
            )

        try:
            payload = json.loads(response.body.decode("utf-8"))
        except Exception as exc:
            raise OdyseeUploaderError(
                "réponse inattendue du service de vignettes"
            ) from exc
        if not isinstance(payload, dict):
            raise OdyseeUploaderError("réponse inattendue du service de vignettes")
        if str(payload.get("type") or "").lower() != "success":
            raise OdyseeUploaderError(
                "upload de la vignette échoué : %s"
                % (payload.get("message") or payload.get("error") or payload)
            )

        url = str(payload.get("message") or payload.get("url") or "").strip()
        if not url.startswith(("https://", "http://")):
            raise OdyseeUploaderError(
                "le service de vignettes n'a pas renvoyé d'URL valide"
            )
        return url


__all__ = ["ThumbnailUploader"]
