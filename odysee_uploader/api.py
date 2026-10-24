"""Utilities shared by Odysee JSON APIs."""

from __future__ import annotations

import json
from typing import Any

from .errors import OdyseeUploaderError
from .http import HttpResponse


def json_payload(response: HttpResponse, label: str) -> dict[str, Any]:
    """Decode a JSON API response or raise a contextualized error."""
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except Exception as exc:
        raise OdyseeUploaderError(
            "%s: non-JSON response (HTTP %d): %s"
            % (
                label,
                response.status,
                response.body.decode("utf-8", "replace")[:500],
            )
        ) from exc
    if not isinstance(payload, dict):
        raise OdyseeUploaderError("%s: unexpected JSON response" % label)
    return payload


def jsonrpc_error_message(payload: dict[str, Any]) -> str:
    """Extract a readable message from a JSON-RPC error."""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error)
    if error:
        return str(error)
    return ""


__all__ = ["json_payload", "jsonrpc_error_message"]
