"""Minimal HTTP client based on the standard library.

No external dependency is required. The client follows redirects only for
replayable bodies (``None`` or ``bytes``): a file that has already been
partially consumed must never be resent to another URL.
"""

from __future__ import annotations

import http.client
import ssl
import urllib.parse
from dataclasses import dataclass
from typing import Any

from .constants import DEFAULT_HTTP_TIMEOUT, MAX_REDIRECTS
from .errors import HttpError, OdyseeUploaderError


@dataclass
class HttpResponse:
    """Normalized HTTP response."""

    status: int
    headers: dict[str, str]
    body: bytes
    url: str


class HttpClient:
    """Small HTTP client without persistent sessions or cookies."""

    def __init__(
        self,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
        max_redirects: int = MAX_REDIRECTS,
    ) -> None:
        self.timeout = timeout
        self.max_redirects = max_redirects

    @staticmethod
    def _header_dict(headers: Any) -> dict[str, str]:
        result: dict[str, str] = {}
        if headers is None:
            return result
        for key, value in headers.items():
            result[key.lower()] = value
        return result

    @staticmethod
    def _connection_for(
        url: str, timeout: float
    ) -> tuple[http.client.HTTPConnection, str]:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            raise OdyseeUploaderError("non-HTTP(S) URL: %s" % url)
        host = parsed.hostname
        if not host:
            raise OdyseeUploaderError("URL without host: %s" % url)
        port = parsed.port
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        if parsed.scheme == "https":
            context = ssl.create_default_context()
            conn = http.client.HTTPSConnection(
                host, port=port or 443, timeout=timeout, context=context
            )
        else:
            conn = http.client.HTTPConnection(host, port=port or 80, timeout=timeout)
        return conn, path

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: Any = None,
        timeout: float | None = None,
        follow_redirects: bool = True,
    ) -> HttpResponse:
        """Execute a request and return the complete response.

        ``body`` can be ``None``, ``bytes``, or a file-like object exposing
        ``read()`` with a length declared by ``Content-Length``.
        """
        effective_timeout = self.timeout if timeout is None else timeout
        current_url = url
        current_method = method
        current_body = body
        current_headers = dict(headers or {})

        for redirect_count in range(self.max_redirects + 1):
            conn, path = self._connection_for(current_url, effective_timeout)
            try:
                conn.request(
                    current_method,
                    path,
                    body=current_body,
                    headers=current_headers,
                )
                response = conn.getresponse()
                data = response.read()
                response_headers = self._header_dict(response.headers)
                status = response.getcode()
                location = response_headers.get("location")
            finally:
                conn.close()

            replayed_body = current_body is None or isinstance(
                current_body, (bytes, bytearray)
            )
            if (
                follow_redirects
                and status in (301, 302, 303, 307, 308)
                and location
                and redirect_count < self.max_redirects
                and replayed_body
            ):
                if status == 303 or (
                    status in (301, 302) and current_method not in ("GET", "HEAD")
                ):
                    current_method = "GET"
                    current_body = None
                    current_headers.pop("Content-Length", None)
                    current_headers.pop("content-length", None)
                current_url = urllib.parse.urljoin(current_url, location)
                continue

            return HttpResponse(
                status=status,
                headers=response_headers,
                body=data,
                url=current_url,
            )

        raise HttpError("too many HTTP redirects", status=None)


__all__ = ["HttpClient", "HttpResponse"]
