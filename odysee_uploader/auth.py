"""Odysee web authentication and session cache.

The password is never written to disk. The cache contains only:

- the email;
- the session token;
- the ``authenticated`` state;
- the user identifier and the update timestamp.

Login strategy:

1. explicit token supplied: it is verified;
2. cached token for that email: it is verified;
3. otherwise: create an anonymous user (``/user/new``), sign in
   (``/user/signin``), then verify (``/user/me``).
"""

from __future__ import annotations

import json
import os
import platform
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .api import json_payload
from .constants import (
    AUTH_CACHE_DIRECTORY,
    DEFAULT_HTTP_TIMEOUT,
    DEFAULT_LBRY_API,
)
from .errors import AuthenticationError, HttpError, OdyseeUploaderError
from .http import HttpClient
from .util import rfc3339_now


class LbryWebApi:
    """LBRY/Odysee web API client (URL-encoded form)."""

    def __init__(
        self,
        base_url: str = DEFAULT_LBRY_API,
        http_client: HttpClient | None = None,
        user_agent: str = "",
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http_client or HttpClient(timeout=timeout)
        self.user_agent = user_agent
        self.timeout = timeout

    def call(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        auth_token: str = "",
    ) -> Any:
        url = self.base_url + "/" + endpoint.lstrip("/")
        form: dict[str, Any] = dict(params or {})
        if auth_token:
            form["auth_token"] = auth_token
        body = urllib.parse.urlencode(form).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "Connection": "close",
        }
        if self.user_agent:
            headers["User-Agent"] = self.user_agent

        response = self.http.request(
            "POST", url, headers=headers, body=body, timeout=self.timeout
        )
        payload = json_payload(response, "LBRY API %s" % endpoint)

        if response.status in (401, 403):
            raise AuthenticationError(
                "LBRY API %s: %s"
                % (endpoint, payload.get("error") or "authentication denied")
            )
        if payload.get("success") is False:
            error = str(payload.get("error") or "unknown error")
            lowered = error.lower()
            if (
                response.status == 409
                or "password" in lowered
                or "authentication" in lowered
                or "email" in lowered
            ):
                raise AuthenticationError(error)
            raise OdyseeUploaderError("LBRY API %s: %s" % (endpoint, error))
        if response.status >= 400:
            raise HttpError(
                "LBRY API %s returned HTTP %d: %s"
                % (
                    endpoint,
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                ),
                response.status,
                response.body,
                response.headers,
            )
        return payload.get("data")


def extract_auth_token(data: Any) -> str:
    """Look for a token in the various Odysee response shapes."""
    if isinstance(data, str):
        return data.strip()
    if not isinstance(data, dict):
        return ""
    for key in ("auth_token", "authToken", "access_token", "token"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in ("user", "session"):
        token = extract_auth_token(data.get(key))
        if token:
            return token
    return ""


def user_is_authenticated(user: Any) -> bool:
    """Distinguish a signed-in account from an anonymous user."""
    if not isinstance(user, dict) or user.get("id") is None:
        return False
    return bool(
        user.get("primary_email")
        or user.get("latest_claimed_email")
        or user.get("password_set") is True
        or user.get("is_odysee_user") is True
    )


class AuthTokenCache:
    """JSON session cache protected by system permissions."""

    def __init__(self, path: Path | None) -> None:
        self.path = path.expanduser().resolve() if path is not None else None

    @classmethod
    def default_path(cls) -> Path:
        system = platform.system().lower()
        if system == "windows":
            base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
            return Path(base) / AUTH_CACHE_DIRECTORY / "auth.json"
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(base) / AUTH_CACHE_DIRECTORY / "auth.json"

    def read(self) -> dict[str, Any]:
        if self.path is None or not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def write(self, data: dict[str, Any]) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(str(self.path.parent), 0o700)
            except OSError:
                pass
            temporary = self.path.with_suffix(self.path.suffix + ".tmp")
            fd = os.open(
                str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
            os.replace(str(temporary), str(self.path))
            try:
                os.chmod(str(self.path), 0o600)
            except OSError:
                pass
        except OSError as exc:
            print(
                "  ! cannot write session cache %s: %s"
                % (self.path, exc),
                file=sys.stderr,
            )


@dataclass(frozen=True)
class AuthSession:
    """Validated Odysee session."""

    auth_token: str
    user: dict[str, Any]
    cached: bool = False


class OdyseeAuthenticator:
    """Obtain and validate an Odysee session token."""

    def __init__(
        self,
        api: LbryWebApi,
        cache: AuthTokenCache | None = None,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
        user_agent: str = "",
    ) -> None:
        self.api = api
        self.cache = cache or AuthTokenCache(None)
        self.timeout = timeout
        self.user_agent = user_agent

    # -- individual calls ---------------------------------------------------

    def create_anonymous_user(self) -> str:
        data = self.api.call("user/new", {})
        token = extract_auth_token(data)
        if not token:
            raise AuthenticationError(
                "the Odysee API did not return a token for the anonymous user"
            )
        return token

    def signin_user(self, auth_token: str, email: str, password: str) -> str:
        data = self.api.call(
            "user/signin",
            {"email": email, "password": password},
            auth_token=auth_token,
        )
        return extract_auth_token(data) or auth_token

    def fetch_current_user(self, auth_token: str) -> dict[str, Any]:
        data = self.api.call("user/me", {}, auth_token=auth_token)
        if not isinstance(data, dict):
            raise OdyseeUploaderError("unexpected /user/me response")
        return data

    # -- login --------------------------------------------------------------

    def login(
        self,
        email: str,
        password: str,
        auth_token: str = "",
        use_cache: bool = True,
    ) -> AuthSession:
        email = (email or "").strip()
        password = password or ""
        token = (auth_token or "").strip()

        # 1. Explicit token.
        if token:
            user = self.fetch_current_user(token)
            if not user_is_authenticated(user):
                raise AuthenticationError(
                    "the supplied token belongs to an anonymous or signed-out user"
                )
            return AuthSession(auth_token=token, user=user, cached=False)

        # 2. Local cache for this email.
        if use_cache:
            cached = self.cache.read()
            if cached and str(cached.get("email") or "").lower() == email.lower():
                cached_token = str(cached.get("auth_token") or "").strip()
                if cached_token and cached.get("authenticated") is True:
                    try:
                        user = self.fetch_current_user(cached_token)
                    except AuthenticationError:
                        pass
                    else:
                        if user_is_authenticated(user):
                            return AuthSession(
                                auth_token=cached_token,
                                user=user,
                                cached=True,
                            )
                # Also reuse an anonymous token: this avoids creating a new
                # user on every login attempt.
                token = cached_token

        if not email or not password:
            raise AuthenticationError(
                "missing Odysee credentials: set ODYSEE_EMAIL and "
                "ODYSEE_PASSWORD in the environment, a .env file, or the "
                "[user] section of config.toml (or provide --auth-token)"
            )

        # 3. Create an anonymous user when needed.
        if not token:
            token = self.create_anonymous_user()
            if use_cache:
                self._write_anonymous_cache(email, token)

        # 4. Sign in. A stale anonymous token may be rejected (401): recreate
        # it once.
        try:
            token = self.signin_user(token, email, password)
        except AuthenticationError as exc:
            if "authentication required" in str(exc).lower():
                token = self.create_anonymous_user()
                if use_cache:
                    self._write_anonymous_cache(email, token)
                token = self.signin_user(token, email, password)
            else:
                if use_cache:
                    self._write_anonymous_cache(email, token)
                raise

        user = self.fetch_current_user(token)
        if not user_is_authenticated(user):
            raise AuthenticationError(
                "Odysee login denied: user is not authenticated"
            )

        if use_cache:
            self.cache.write(
                {
                    "email": email,
                    "auth_token": token,
                    "authenticated": True,
                    "user_id": user.get("id"),
                    "updated_at": rfc3339_now(),
                }
            )
        return AuthSession(auth_token=token, user=user, cached=False)

    def _write_anonymous_cache(self, email: str, token: str) -> None:
        self.cache.write(
            {
                "email": email,
                "auth_token": token,
                "authenticated": False,
                "updated_at": rfc3339_now(),
            }
        )


__all__ = [
    "AuthSession",
    "AuthTokenCache",
    "LbryWebApi",
    "OdyseeAuthenticator",
    "extract_auth_token",
    "user_is_authenticated",
]
