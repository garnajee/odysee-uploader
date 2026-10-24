"""Utilitaires communs aux API JSON d'Odysee."""

from __future__ import annotations

import json
from typing import Any

from .errors import OdyseeUploaderError
from .http import HttpResponse


def json_payload(response: HttpResponse, label: str) -> dict[str, Any]:
    """Décode une réponse JSON d'API ou produit une erreur contextualisée."""
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except Exception as exc:
        raise OdyseeUploaderError(
            "%s : réponse non JSON (HTTP %d) : %s"
            % (
                label,
                response.status,
                response.body.decode("utf-8", "replace")[:500],
            )
        ) from exc
    if not isinstance(payload, dict):
        raise OdyseeUploaderError("%s : réponse JSON inattendue" % label)
    return payload


def jsonrpc_error_message(payload: dict[str, Any]) -> str:
    """Extrait un message lisible d'une erreur JSON-RPC."""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error)
    if error:
        return str(error)
    return ""


__all__ = ["json_payload", "jsonrpc_error_message"]
