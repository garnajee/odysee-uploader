"""Résolution des identifiants du mode publication.

Priorité, du plus fort au plus faible :

1. variables d'environnement (``ODYSEE_*`` puis alias ``LBRY_*``) ;
2. fichier ``.env`` (chargé dans l'environnement par :mod:`odysee_uploader.config`) ;
3. section ``[user]`` de la configuration TOML.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .config import RuntimeConfig


@dataclass(frozen=True)
class Credentials:
    """Identifiants nécessaires à l'ouverture d'une session Odysee."""

    email: str = ""
    password: str = ""
    auth_token: str = ""

    @property
    def has_password(self) -> bool:
        return bool(self.email and self.password)

    @property
    def has_token(self) -> bool:
        return bool(self.auth_token)


class CredentialResolver:
    """Applique la priorité environnement > .env > ``[user]``."""

    def __init__(self, config: RuntimeConfig | None = None) -> None:
        self.config = config or RuntimeConfig()

    def resolve(self, auth_token_override: str = "") -> Credentials:
        user_config = self.config.section("user")

        email = (
            os.environ.get("ODYSEE_EMAIL")
            or os.environ.get("LBRY_EMAIL")
            or str(user_config.get("email") or "")
        ).strip()
        password = (
            os.environ.get("ODYSEE_PASSWORD")
            or os.environ.get("LBRY_PASSWORD")
            or str(user_config.get("password") or "")
        )
        auth_token = (
            auth_token_override
            or os.environ.get("ODYSEE_AUTH_TOKEN")
            or os.environ.get("LBRY_AUTH_TOKEN")
            or str(user_config.get("auth_token") or "")
        ).strip()

        return Credentials(email=email, password=password, auth_token=auth_token)


__all__ = ["CredentialResolver", "Credentials"]
