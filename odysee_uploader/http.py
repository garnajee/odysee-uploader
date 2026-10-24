"""Client HTTP minimal basé sur la bibliothèque standard.

Aucune dépendance externe n'est nécessaire. Le client gère les redirections
uniquement pour les corps rejouables (``None`` ou ``bytes``) : un fichier déjà
partiellement consommé ne doit jamais être renvoyé vers une autre URL.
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
    """Réponse HTTP normalisée."""

    status: int
    headers: dict[str, str]
    body: bytes
    url: str


class HttpClient:
    """Petit client HTTP sans session persistante ni cookies."""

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
            raise OdyseeUploaderError("URL non HTTP(S) : %s" % url)
        host = parsed.hostname
        if not host:
            raise OdyseeUploaderError("URL sans hôte : %s" % url)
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
        """Exécute une requête et retourne la réponse complète.

        ``body`` peut être ``None``, ``bytes`` ou un objet fichier exposant
        ``read()`` avec une longueur déclarée par ``Content-Length``.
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

        raise HttpError("trop de redirections HTTP", status=None)


__all__ = ["HttpClient", "HttpResponse"]
