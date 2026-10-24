"""Implémentation minimale du protocole TUS.

Compatible avec le service ``uploads-v4`` d'Odysee et avec Receptacle :

- ``OPTIONS`` pour découvrir les capabilities ;
- ``POST`` pour créer un upload ;
- ``PATCH`` pour envoyer des blocs ;
- ``HEAD`` pour reprendre et vérifier un upload.

La reprise se fait toujours à l'offset retourné par le serveur, jamais à partir
d'une estimation locale.
"""

from __future__ import annotations

import base64
import http.client
import time
import urllib.parse
from typing import Any, Callable

from .console import info
from .constants import (
    DEFAULT_CHUNK_SIZE,
    DEFAULT_UPLOAD_TIMEOUT,
    MAX_CREATE_ATTEMPTS,
    MAX_UPLOAD_ATTEMPTS,
    TUS_VERSION,
)
from .errors import (
    AuthenticationError,
    HttpError,
    OdyseeUploaderError,
    RetryableHttpError,
    UploadNotFoundError,
)
from .http import HttpClient


# ---------------------------------------------------------------------------
# Métadonnées TUS
# ---------------------------------------------------------------------------


def _b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def encode_tus_metadata(metadata: dict[str, str]) -> str:
    """Encode ``Upload-Metadata`` au format ``clé base64(valeur),...``."""
    return ",".join("%s %s" % (key, _b64(value)) for key, value in metadata.items())


def decode_tus_metadata(value: str) -> dict[str, str]:
    """Décode l'en-tête ``Upload-Metadata`` d'une réponse TUS."""
    result: dict[str, str] = {}
    if not value:
        return result
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        fields = part.split(" ", 1)
        key = fields[0]
        if len(fields) == 1:
            result[key] = ""
            continue
        try:
            result[key] = base64.b64decode(fields[1]).decode("utf-8", "replace")
        except Exception:
            result[key] = fields[1]
    return result


# ---------------------------------------------------------------------------
# Corps de requête borné
# ---------------------------------------------------------------------------


class FileSlice:
    """Vue bornée sur un fichier, avec callback de progression.

    Le corps envoyé à ``http.client`` ne lit jamais au-delà de la taille du
    chunk, même si la connexion redemande des données.
    """

    def __init__(
        self,
        fileobj: Any,
        length: int,
        callback: Callable[[int], None] | None = None,
        base_offset: int = 0,
    ) -> None:
        self.fileobj = fileobj
        self.remaining = length
        self.callback = callback
        self.base_offset = base_offset
        self.sent = 0

    def read(self, size: int = -1) -> bytes:
        if self.remaining <= 0:
            return b""
        if size is None or size < 0 or size > self.remaining:
            size = self.remaining
        data = self.fileobj.read(size)
        if not data:
            raise OdyseeUploaderError(
                "fin de fichier prématurée : %d octets encore attendus"
                % self.remaining
            )
        self.remaining -= len(data)
        self.sent += len(data)
        if self.callback is not None:
            self.callback(self.base_offset + self.sent)
        return data


# ---------------------------------------------------------------------------
# Client TUS
# ---------------------------------------------------------------------------


class TusClient:
    """Client TUS sans état, paramétré pour un serveur donné."""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        user_agent: str = "",
        timeout: float = DEFAULT_UPLOAD_TIMEOUT,
        http_client: HttpClient | None = None,
    ) -> None:
        self.base_url = normalize_tus_url(base_url)
        self.token = token
        self.user_agent = user_agent
        self.timeout = timeout
        self.http = http_client or HttpClient(timeout=timeout)
        self._server_info: tuple[list[str], int | None] | None = None

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers: dict[str, str] = {
            "Tus-Resumable": TUS_VERSION,
            "Connection": "close",
        }
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if self.user_agent:
            headers["User-Agent"] = self.user_agent
        if extra:
            headers.update(extra)
        return headers

    def check_server(self) -> tuple[list[str], int | None]:
        """Interroge ``OPTIONS`` et met les capabilities en cache."""
        if self._server_info is not None:
            return self._server_info

        response = self.http.request(
            "OPTIONS",
            self.base_url,
            headers=self._headers(),
            timeout=self.timeout,
        )
        if response.status not in (200, 204):
            raise HttpError(
                "OPTIONS TUS a échoué (HTTP %d)" % response.status,
                response.status,
                response.body,
                response.headers,
            )

        extensions = [
            item.strip()
            for item in response.headers.get("tus-extension", "").split(",")
            if item.strip()
        ]
        max_size: int | None = None
        raw_max = response.headers.get("tus-max-size")
        if raw_max:
            try:
                max_size = int(raw_max)
            except ValueError:
                max_size = None
        self._server_info = (extensions, max_size)
        return self._server_info

    def create(self, size: int, metadata: dict[str, str]) -> str:
        """Crée un upload et retourne son URL absolue."""
        extensions, _ = self.check_server()
        if extensions and "creation" not in extensions:
            raise OdyseeUploaderError(
                "le serveur TUS n'annonce pas l'extension 'creation'"
            )

        headers = self._headers(
            {
                "Upload-Length": str(size),
                "Upload-Metadata": encode_tus_metadata(metadata),
                "Content-Length": "0",
            }
        )

        last_error: Exception | None = None
        for attempt in range(MAX_CREATE_ATTEMPTS):
            try:
                response = self.http.request(
                    "POST",
                    self.base_url,
                    headers=headers,
                    body=b"",
                    timeout=self.timeout,
                )
                if response.status in (200, 201):
                    location = response.headers.get("location")
                    if not location:
                        raise HttpError(
                            "création TUS sans en-tête Location",
                            response.status,
                            response.body,
                            response.headers,
                        )
                    return urllib.parse.urljoin(self.base_url, location)
                if response.status in (401, 403):
                    raise AuthenticationError(
                        "création TUS refusée (HTTP %d) : %s"
                        % (
                            response.status,
                            response.body.decode("utf-8", "replace"),
                        )
                    )
                if response.status in (409, 423, 429) or response.status >= 500:
                    last_error = RetryableHttpError(
                        "création TUS temporairement refusée (HTTP %d)"
                        % response.status,
                        response.status,
                        response.body,
                        response.headers,
                    )
                else:
                    raise HttpError(
                        "création TUS échouée (HTTP %d) : %s"
                        % (
                            response.status,
                            response.body.decode("utf-8", "replace"),
                        ),
                        response.status,
                        response.body,
                        response.headers,
                    )
            except (OSError, http.client.HTTPException) as exc:
                last_error = exc
            if attempt + 1 < MAX_CREATE_ATTEMPTS:
                time.sleep(0.5 * (attempt + 1))

        raise OdyseeUploaderError("création TUS impossible : %s" % last_error)

    def head(
        self, upload_url: str
    ) -> tuple[int, int | None, dict[str, str], dict[str, str]]:
        """Retourne offset, longueur, métadonnées et en-têtes d'un upload."""
        response = self.http.request(
            "HEAD",
            upload_url,
            headers=self._headers(),
            timeout=self.timeout,
        )
        if response.status in (403, 404, 410):
            raise UploadNotFoundError(
                "upload TUS introuvable (HTTP %d)" % response.status
            )
        if response.status != 200:
            raise HttpError(
                "HEAD TUS échoué (HTTP %d) : %s"
                % (response.status, response.body.decode("utf-8", "replace")),
                response.status,
                response.body,
                response.headers,
            )

        raw_offset = response.headers.get("upload-offset")
        if raw_offset is None:
            raise HttpError(
                "HEAD TUS sans Upload-Offset",
                response.status,
                response.body,
                response.headers,
            )
        try:
            offset = int(raw_offset)
        except ValueError as exc:
            raise HttpError("Upload-Offset invalide : %r" % raw_offset) from exc

        raw_length = response.headers.get("upload-length")
        length: int | None = None
        if raw_length:
            try:
                length = int(raw_length)
            except ValueError as exc:
                raise HttpError("Upload-Length invalide : %r" % raw_length) from exc

        metadata = decode_tus_metadata(response.headers.get("upload-metadata", ""))
        return offset, length, metadata, response.headers

    def patch(
        self,
        upload_url: str,
        offset: int,
        chunk_len: int,
        fileobj: Any,
        progress: Callable[[int], None] | None = None,
    ) -> int | None:
        """Envoie un bloc et retourne le nouvel offset annoncé, s'il existe."""
        fileobj.seek(offset)
        body = FileSlice(fileobj, chunk_len, callback=progress, base_offset=offset)
        headers = self._headers(
            {
                "Upload-Offset": str(offset),
                "Content-Type": "application/offset+octet-stream",
                "Content-Length": str(chunk_len),
            }
        )
        try:
            response = self.http.request(
                "PATCH",
                upload_url,
                headers=headers,
                body=body,
                timeout=self.timeout,
            )
        except (OSError, http.client.HTTPException) as exc:
            raise RetryableHttpError("PATCH TUS interrompu : %s" % exc) from exc

        if response.status in (403, 404, 410):
            raise UploadNotFoundError(
                "upload TUS introuvable (HTTP %d)" % response.status
            )
        if response.status == 401:
            raise AuthenticationError("PATCH TUS non autorisé (HTTP 401)")
        if response.status in (409, 423, 429) or response.status >= 500:
            raise RetryableHttpError(
                "PATCH TUS temporairement refusé (HTTP %d)" % response.status,
                response.status,
                response.body,
                response.headers,
            )
        if response.status not in (200, 204):
            raise HttpError(
                "PATCH TUS échoué (HTTP %d) : %s"
                % (response.status, response.body.decode("utf-8", "replace")),
                response.status,
                response.body,
                response.headers,
            )

        raw_offset = response.headers.get("upload-offset")
        if raw_offset is None:
            return None
        try:
            return int(raw_offset)
        except ValueError as exc:
            raise HttpError(
                "Upload-Offset de réponse invalide : %r" % raw_offset
            ) from exc


# ---------------------------------------------------------------------------
# Envoi avec reprise
# ---------------------------------------------------------------------------


class TusUploader:
    """Envoie un fichier complet par chunks, avec reprise et vérification."""

    def __init__(
        self,
        client: TusClient,
        max_attempts: int = MAX_UPLOAD_ATTEMPTS,
    ) -> None:
        self.client = client
        self.max_attempts = max_attempts

    def upload(
        self,
        upload_url: str,
        path,
        size: int,
        checksum: str = "",
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        """Envoie ``path`` jusqu'à la taille ``size`` annoncée au serveur."""
        offset, remote_length, remote_metadata, _ = self.client.head(upload_url)
        if remote_length is not None and remote_length != size:
            raise OdyseeUploaderError(
                "taille distante %d != taille locale %d" % (remote_length, size)
            )
        remote_checksum = str(remote_metadata.get("checksum_sha256", "")).lower()
        if remote_checksum and remote_checksum != checksum.lower():
            raise OdyseeUploaderError(
                "checksum distant %s != checksum local %s"
                % (remote_checksum, checksum.lower())
            )

        with path.open("rb") as handle:
            while offset < size:
                target = min(size, offset + chunk_size)
                attempt = 0
                while True:
                    try:
                        new_offset = self.client.patch(
                            upload_url,
                            offset,
                            target - offset,
                            handle,
                            progress=progress,
                        )
                        if new_offset is None:
                            new_offset, _, _, _ = self.client.head(upload_url)
                        if new_offset < offset:
                            raise RetryableHttpError(
                                "offset TUS en recul : %d -> %d" % (offset, new_offset)
                            )
                        if new_offset > size:
                            raise OdyseeUploaderError(
                                "offset TUS %d supérieur à la taille %d"
                                % (new_offset, size)
                            )
                        offset = new_offset
                        break
                    except RetryableHttpError as exc:
                        attempt += 1
                        if attempt >= self.max_attempts:
                            raise OdyseeUploaderError(
                                "échec après %d tentatives : %s"
                                % (self.max_attempts, exc)
                            ) from exc
                        delay = min(30.0, 2.0 * (2 ** (attempt - 1)))
                        info(
                            "\n  ! %s ; nouvelle tentative dans %.0fs (%d/%d)"
                            % (exc, delay, attempt, self.max_attempts)
                        )
                        time.sleep(delay)
                        # Le serveur a peut-être accepté tout ou partie du chunk.
                        offset, _, _, _ = self.client.head(upload_url)
                        if offset >= size:
                            break

        final_offset, final_length, final_metadata, _ = self.client.head(upload_url)
        if final_length is not None and final_length != size:
            raise OdyseeUploaderError(
                "vérification finale : taille distante %d != %d"
                % (final_length, size)
            )
        if final_offset != size:
            raise OdyseeUploaderError(
                "vérification finale : offset distant %d != %d" % (final_offset, size)
            )
        final_checksum = str(final_metadata.get("checksum_sha256", "")).lower()
        if final_checksum and final_checksum != checksum.lower():
            raise OdyseeUploaderError(
                "vérification finale : checksum distant %s != %s"
                % (final_checksum, checksum.lower())
            )


# ---------------------------------------------------------------------------
# URL
# ---------------------------------------------------------------------------


def normalize_tus_url(value: str) -> str:
    """Normalise l'URL de base TUS (chemin ``/uploads/`` terminé par ``/``)."""
    value = value.strip()
    parsed = urllib.parse.urlsplit(value)
    if not parsed.scheme:
        raise OdyseeUploaderError("URL TUS invalide : %s" % value)
    path = parsed.path or "/"
    if path == "/":
        path = "/uploads/"
    if not path.endswith("/"):
        path += "/"
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment)
    )


def normalize_receptacle_url(value: str) -> str:
    """Normalise l'URL Receptacle en ajoutant le suffixe ``/v1``."""
    value = value.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    if not parsed.scheme:
        raise OdyseeUploaderError("URL Receptacle invalide : %s" % value)
    if not parsed.path.endswith("/v1"):
        value += "/v1"
    return value


def remote_id_from_url(upload_url: str) -> str:
    """Extrait l'identifiant d'upload de la dernière composante de l'URL."""
    path = urllib.parse.urlsplit(upload_url).path.rstrip("/")
    remote_id = path.rsplit("/", 1)[-1]
    if not remote_id:
        raise OdyseeUploaderError(
            "impossible d'extraire le remote_id de %s" % upload_url
        )
    return urllib.parse.unquote(remote_id)


__all__ = [
    "FileSlice",
    "TusClient",
    "TusUploader",
    "decode_tus_metadata",
    "encode_tus_metadata",
    "normalize_receptacle_url",
    "normalize_tus_url",
    "remote_id_from_url",
]
