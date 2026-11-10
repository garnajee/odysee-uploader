"""Minimal implementation of the TUS protocol.

Compatible with the Odysee ``uploads-v4`` service and with Receptacle:

- ``OPTIONS`` to discover capabilities;
- ``POST`` to create an upload;
- ``PATCH`` to send chunks;
- ``HEAD`` to resume and verify an upload.

Resume always starts at the offset returned by the server, never at a local
estimate.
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
# TUS metadata
# ---------------------------------------------------------------------------


def _b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def encode_tus_metadata(metadata: dict[str, str]) -> str:
    """Encode ``Upload-Metadata`` as ``key base64(value),...``."""
    return ",".join("%s %s" % (key, _b64(value)) for key, value in metadata.items())


def decode_tus_metadata(value: str) -> dict[str, str]:
    """Decode the ``Upload-Metadata`` header from a TUS response."""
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
# Bounded request body
# ---------------------------------------------------------------------------


class FileSlice:
    """Bounded view over a file, with a progress callback.

    The body sent to ``http.client`` never reads beyond the chunk size, even if
    the connection asks for more data.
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
                "premature end of file: %d bytes still expected" % self.remaining
            )
        self.remaining -= len(data)
        self.sent += len(data)
        if self.callback is not None:
            self.callback(self.base_offset + self.sent)
        return data


# ---------------------------------------------------------------------------
# TUS client
# ---------------------------------------------------------------------------


class TusClient:
    """Stateless TUS client configured for a given server."""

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
        """Query ``OPTIONS`` and cache the capabilities."""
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
                "TUS OPTIONS failed (HTTP %d)" % response.status,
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
        """Create an upload and return its absolute URL."""
        extensions, _ = self.check_server()
        if extensions and "creation" not in extensions:
            raise OdyseeUploaderError(
                "the TUS server does not advertise the 'creation' extension"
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
                            "TUS creation response without a Location header",
                            response.status,
                            response.body,
                            response.headers,
                        )
                    return urllib.parse.urljoin(self.base_url, location)
                if response.status in (401, 403):
                    raise AuthenticationError(
                        "TUS creation denied (HTTP %d): %s"
                        % (
                            response.status,
                            response.body.decode("utf-8", "replace"),
                        )
                    )
                if response.status in (409, 423, 429) or response.status >= 500:
                    last_error = RetryableHttpError(
                        "TUS creation temporarily refused (HTTP %d)"
                        % response.status,
                        response.status,
                        response.body,
                        response.headers,
                    )
                else:
                    raise HttpError(
                        "TUS creation failed (HTTP %d): %s"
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

        raise OdyseeUploaderError("TUS creation failed: %s" % last_error)

    def head(
        self, upload_url: str
    ) -> tuple[int, int | None, dict[str, str], dict[str, str]]:
        """Return the offset, length, metadata, and headers of an upload."""
        response = self.http.request(
            "HEAD",
            upload_url,
            headers=self._headers(),
            timeout=self.timeout,
        )
        if response.status in (403, 404, 410):
            raise UploadNotFoundError(
                "TUS upload not found (HTTP %d)" % response.status
            )
        if response.status not in (200, 204):
            raise HttpError(
                "TUS HEAD failed (HTTP %d): %s"
                % (response.status, response.body.decode("utf-8", "replace")),
                response.status,
                response.body,
                response.headers,
            )

        raw_offset = response.headers.get("upload-offset")
        if raw_offset is None:
            raise HttpError(
                "TUS HEAD response without Upload-Offset",
                response.status,
                response.body,
                response.headers,
            )
        try:
            offset = int(raw_offset)
        except ValueError as exc:
            raise HttpError("invalid Upload-Offset: %r" % raw_offset) from exc

        raw_length = response.headers.get("upload-length")
        length: int | None = None
        if raw_length:
            try:
                length = int(raw_length)
            except ValueError as exc:
                raise HttpError("invalid Upload-Length: %r" % raw_length) from exc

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
        """Send a chunk and return the new offset announced, if any."""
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
            raise RetryableHttpError("TUS PATCH interrupted: %s" % exc) from exc

        if response.status in (403, 404, 410):
            raise UploadNotFoundError(
                "TUS upload not found (HTTP %d)" % response.status
            )
        if response.status == 401:
            raise AuthenticationError("TUS PATCH unauthorized (HTTP 401)")
        if response.status in (409, 423, 429) or response.status >= 500:
            raise RetryableHttpError(
                "TUS PATCH temporarily refused (HTTP %d)" % response.status,
                response.status,
                response.body,
                response.headers,
            )
        if response.status not in (200, 204):
            raise HttpError(
                "TUS PATCH failed (HTTP %d): %s"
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
                "invalid Upload-Offset in response: %r" % raw_offset
            ) from exc


# ---------------------------------------------------------------------------
# Upload with resume
# ---------------------------------------------------------------------------


class TusUploader:
    """Upload a complete file in chunks, with resume and verification."""

    def __init__(
        self,
        client: TusClient,
        max_attempts: int = MAX_UPLOAD_ATTEMPTS,
        availability_delays: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 15.0),
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.max_attempts = max_attempts
        self.availability_delays = availability_delays
        self.sleep = sleep

    def upload(
        self,
        upload_url: str,
        path,
        size: int,
        checksum: str = "",
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        """Send ``path`` up to the ``size`` announced to the server."""
        offset, remote_length, remote_metadata, _ = self._initial_head(upload_url)
        if remote_length is not None and remote_length != size:
            raise OdyseeUploaderError(
                "remote size %d != local size %d" % (remote_length, size)
            )
        remote_checksum = str(remote_metadata.get("checksum_sha256", "")).lower()
        if remote_checksum and remote_checksum != checksum.lower():
            raise OdyseeUploaderError(
                "remote checksum %s != local checksum %s"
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
                                "TUS offset moved backwards: %d -> %d" % (offset, new_offset)
                            )
                        if new_offset > size:
                            raise OdyseeUploaderError(
                                "TUS offset %d is greater than size %d"
                                % (new_offset, size)
                            )
                        offset = new_offset
                        break
                    except RetryableHttpError as exc:
                        attempt += 1
                        if attempt >= self.max_attempts:
                            raise OdyseeUploaderError(
                                "failed after %d attempts: %s"
                                % (self.max_attempts, exc)
                            ) from exc
                        delay = min(30.0, 2.0 * (2 ** (attempt - 1)))
                        info(
                            "\n  ! %s; retrying in %.0fs (%d/%d)"
                            % (exc, delay, attempt, self.max_attempts)
                        )
                        self.sleep(delay)
                        # The server may have accepted all or part of the chunk.
                        offset, _, _, _ = self.client.head(upload_url)
                        info(
                            "  Resuming TUS upload at server offset %d/%d"
                            % (offset, size)
                        )
                        if offset >= size:
                            break

        final_offset, final_length, final_metadata, _ = self.client.head(upload_url)
        if final_length is not None and final_length != size:
            raise OdyseeUploaderError(
                "final verification: remote size %d != %d"
                % (final_length, size)
            )
        if final_offset != size:
            raise OdyseeUploaderError(
                "final verification: remote offset %d != %d" % (final_offset, size)
            )
        final_checksum = str(final_metadata.get("checksum_sha256", "")).lower()
        if final_checksum and final_checksum != checksum.lower():
            raise OdyseeUploaderError(
                "final verification: remote checksum %s != %s"
                % (final_checksum, checksum.lower())
            )

    def _initial_head(
        self, upload_url: str
    ) -> tuple[int, int | None, dict[str, str], dict[str, str]]:
        """Wait briefly for a newly-created upload to become queryable."""
        for attempt in range(len(self.availability_delays) + 1):
            try:
                return self.client.head(upload_url)
            except UploadNotFoundError:
                if attempt >= len(self.availability_delays):
                    raise
                delay = self.availability_delays[attempt]
                info(
                    "  TUS upload is not queryable yet; retrying HEAD in %.0fs "
                    "(%d/%d)"
                    % (delay, attempt + 1, len(self.availability_delays))
                )
                self.sleep(delay)
        raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------


def normalize_tus_url(value: str) -> str:
    """Normalize the TUS base URL (``/uploads/`` path ending with ``/``)."""
    value = value.strip()
    parsed = urllib.parse.urlsplit(value)
    if not parsed.scheme:
        raise OdyseeUploaderError("invalid TUS URL: %s" % value)
    path = parsed.path or "/"
    if path == "/":
        path = "/uploads/"
    if not path.endswith("/"):
        path += "/"
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment)
    )


def normalize_receptacle_url(value: str) -> str:
    """Normalize the Receptacle URL by appending the ``/v1`` suffix."""
    value = value.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    if not parsed.scheme:
        raise OdyseeUploaderError("invalid Receptacle URL: %s" % value)
    if not parsed.path.endswith("/v1"):
        value += "/v1"
    return value


def remote_id_from_url(upload_url: str) -> str:
    """Extract the upload identifier from the last URL path component."""
    path = urllib.parse.urlsplit(upload_url).path.rstrip("/")
    remote_id = path.rsplit("/", 1)[-1]
    if not remote_id:
        raise OdyseeUploaderError(
            "cannot extract remote_id from %s" % upload_url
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
