"""List and select channels from an Odysee account.

Odysee does not expose a "main channel" concept. The convention used here is
the one from the Odysee interface: the oldest channel (lowest timestamp or
block height) is considered the main channel.
"""

from __future__ import annotations

import json
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Iterable

from .api import json_payload
from .constants import DEFAULT_HTTP_TIMEOUT, DEFAULT_SDK_SERVER
from .errors import AuthenticationError, HttpError, OdyseeUploaderError
from .http import HttpClient


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Channel:
    """Immutable view of a channel claim."""

    claim_id: str
    name: str
    title: str
    height: int | None
    timestamp: int | None
    raw: dict[str, Any]

    @classmethod
    def from_claim(cls, item: dict[str, Any]) -> "Channel":
        value = item.get("value") if isinstance(item.get("value"), dict) else {}
        name = str(item.get("name") or "")
        timestamp = _as_int(item.get("timestamp"))
        if timestamp is None:
            timestamp = _as_int(item.get("creation_timestamp"))
        return cls(
            claim_id=str(item.get("claim_id") or ""),
            name=name or "@?",
            title=str(value.get("title") or ""),
            height=_as_int(item.get("height")),
            timestamp=timestamp,
            raw=item,
        )

    def sort_key(self) -> tuple[int, int, str]:
        """Sort by age, then block height, then name."""
        height = self.height or 0
        return (
            0 if self.timestamp is not None else 1,
            self.timestamp if self.timestamp is not None else height,
            self.name.lower(),
        )

    def line(self) -> str:
        return "%s | %s | claim=%s | height=%s" % (
            self.name,
            self.title or "(untitled)",
            self.claim_id or "?",
            self.height or "?",
        )

    def matches_name(self) -> str:
        return self.name.lstrip("@").lower()


class SdkChannelApi:
    """Client for the Odysee SDK JSON-RPC proxy."""

    def __init__(
        self,
        server: str = DEFAULT_SDK_SERVER,
        http_client: HttpClient | None = None,
        user_agent: str = "",
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        self.server = server.rstrip("/")
        self.http = http_client or HttpClient(timeout=timeout)
        self.user_agent = user_agent
        self.timeout = timeout

    def call(
        self,
        method: str,
        params: dict[str, Any] | None,
        auth_token: str,
    ) -> Any:
        url = "%s/api/v1/proxy?m=%s" % (
            self.server,
            urllib.parse.quote(method, safe=""),
        )
        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params or {},
            "id": int(time.time() * 1000),
        }
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Lbry-Auth-Token": auth_token,
            "Connection": "close",
        }
        if self.user_agent:
            headers["User-Agent"] = self.user_agent

        response = self.http.request(
            "POST", url, headers=headers, body=body, timeout=self.timeout
        )
        if response.status in (401, 403):
            raise AuthenticationError("SDK proxy %s: HTTP %d" % (method, response.status))

        data = json_payload(response, "SDK proxy %s" % method)
        if isinstance(data.get("error"), dict):
            error = data["error"]
            message = str(error.get("message") or error)
            if error.get("code") == -32080 or response.status in (401, 403):
                raise AuthenticationError(
                    "SDK proxy %s: %s (check that the account email is verified)"
                    % (method, message)
                )
            raise OdyseeUploaderError("SDK proxy %s: %s" % (method, message))
        if response.status >= 400:
            raise HttpError(
                "SDK proxy %s returned HTTP %d" % (method, response.status),
                response.status,
                response.body,
                response.headers,
            )
        return data.get("result")

    def list_channels(self, auth_token: str) -> list[Channel]:
        result = self.call(
            "channel_list",
            {"page": 1, "page_size": 99999, "resolve": True},
            auth_token,
        )
        if isinstance(result, dict) and isinstance(result.get("items"), list):
            items = result["items"]
        elif isinstance(result, list):
            items = result
        elif isinstance(result, dict) and isinstance(result.get("claims"), list):
            items = result["claims"]
        else:
            raise OdyseeUploaderError("unexpected channel_list response")

        channels: list[Channel] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            claim_id = str(item.get("claim_id") or "")
            if not claim_id:
                continue
            name = str(item.get("name") or "")
            value = item.get("value") if isinstance(item.get("value"), dict) else {}
            is_channel = (
                name.startswith("@")
                or item.get("value_type") == "channel"
                or value.get("type") == "channel"
            )
            if is_channel:
                channels.append(Channel.from_claim(item))

        if not channels:
            raise OdyseeUploaderError(
                "no channel found on this Odysee account "
                "(the account must have a channel and a verified email)"
            )
        return channels


class ChannelDirectory:
    """Sort and select a channel according to CLI criteria."""

    def __init__(self, channels: Iterable[Channel]) -> None:
        self._channels = list(channels)

    def ordered(self) -> list[Channel]:
        return sorted(self._channels, key=lambda channel: channel.sort_key())

    def raw_list(self) -> list[dict[str, Any]]:
        return [channel.raw for channel in self.ordered()]

    def select(
        self,
        query: str | None = None,
        claim_id: str | None = None,
        index: int | None = None,
    ) -> Channel:
        ordered = self.ordered()

        if index is not None:
            if index < 1 or index > len(ordered):
                raise OdyseeUploaderError(
                    "channel index %d out of range (1..%d)" % (index, len(ordered))
                )
            return ordered[index - 1]

        if claim_id:
            needle = claim_id.strip().lower()
            matches = [
                channel
                for channel in ordered
                if channel.claim_id.lower() == needle
            ]
            if not matches:
                matches = [
                    channel
                    for channel in ordered
                    if channel.claim_id.lower().startswith(needle)
                ]
            if len(matches) == 1:
                return matches[0]
            if not matches:
                raise OdyseeUploaderError(
                    "channel %r not found. Available channels:\n  %s"
                    % (claim_id, "\n  ".join(channel.line() for channel in ordered))
                )
            raise OdyseeUploaderError(
                "several channels match %r: %s"
                % (claim_id, ", ".join(channel.name for channel in matches))
            )

        if query:
            needle = query.strip()
            normalized = needle.lstrip("@").lower()

            exact = [
                channel
                for channel in ordered
                if normalized
                in (channel.matches_name(), channel.title.lower(), channel.claim_id.lower())
                or needle.lower()
                in (channel.matches_name(), channel.title.lower(), channel.claim_id.lower())
            ]
            if len(exact) == 1:
                return exact[0]
            if len(exact) > 1:
                raise OdyseeUploaderError(
                    "several channels match %r: %s"
                    % (query, ", ".join(channel.name for channel in exact))
                )

            partial = [
                channel
                for channel in ordered
                if normalized in channel.matches_name()
                or normalized in channel.title.lower()
            ]
            if len(partial) == 1:
                return partial[0]
            if len(partial) > 1:
                raise OdyseeUploaderError(
                    "several channels contain %r: %s"
                    % (query, ", ".join(channel.name for channel in partial))
                )
            raise OdyseeUploaderError(
                "channel %r not found. Available channels:\n  %s"
                % (query, "\n  ".join(channel.line() for channel in ordered))
            )

        # Default: the oldest channel, considered the main channel.
        return ordered[0]


__all__ = ["Channel", "ChannelDirectory", "SdkChannelApi"]
