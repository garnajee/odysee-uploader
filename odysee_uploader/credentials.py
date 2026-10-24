"""Credential resolution for publish mode.

Priority, strongest first:

1. environment variables (``ODYSEE_*`` then the ``LBRY_*`` aliases);
2. ``.env`` file (loaded into the environment by :mod:`odysee_uploader.config`);
3. ``[user]`` section of the TOML configuration.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .config import RuntimeConfig


@dataclass(frozen=True)
class Credentials:
    """Credentials required to open an Odysee session."""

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
    """Apply the environment > .env > ``[user]`` priority."""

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
