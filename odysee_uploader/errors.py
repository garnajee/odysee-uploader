"""Hiérarchie d'erreurs de l'application.

Toutes les erreurs « métier » héritent de :class:`OdyseeUploaderError`, ce qui
permet aux points d'entrée de distinguer les erreurs prévues des bugs réels.
Les erreurs d'authentification ont leur propre classe afin de retourner un code
de sortie distinct (2).
"""

from __future__ import annotations


class OdyseeUploaderError(Exception):
    """Erreur applicative attendue."""


class ConfigurationError(OdyseeUploaderError):
    """Configuration absente, illisible ou invalide."""


class PreparationError(OdyseeUploaderError):
    """Erreur pendant la préparation d'une vidéo."""


class MediaError(PreparationError):
    """Erreur ffprobe/ffmpeg ou média incompatible."""


class MetadataError(PreparationError):
    """Erreur de construction des métadonnées de claim."""


class PackageError(OdyseeUploaderError):
    """Paquet OdyseeSync invalide ou impossible à fabriquer."""


class AuthenticationError(OdyseeUploaderError):
    """Token absent, invalide ou refusé."""


class UploadNotFoundError(OdyseeUploaderError):
    """L'upload TUS n'existe plus côté serveur (403/404/410)."""


class HttpError(OdyseeUploaderError):
    """Réponse HTTP non attendue."""

    def __init__(
        self,
        message: str,
        status: int | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.body = body
        self.headers = headers or {}

    def body_text(self, limit: int = 1000) -> str:
        """Retourne le corps de réponse en texte, tronqué pour les logs."""
        try:
            return self.body.decode("utf-8", "replace")[:limit]
        except Exception:
            return repr(self.body[:limit])


class RetryableHttpError(HttpError):
    """Erreur temporaire : 409, 423, 429, 5xx, coupure réseau."""


__all__ = [
    "AuthenticationError",
    "ConfigurationError",
    "HttpError",
    "MediaError",
    "MetadataError",
    "OdyseeUploaderError",
    "PackageError",
    "PreparationError",
    "RetryableHttpError",
    "UploadNotFoundError",
]
