"""Découverte, chargement et fusion de la configuration.

Ordre de recherche des fichiers TOML (sans ``--config``) :

1. ``config.toml`` puis ``config.toml.local`` du dossier courant ;
2. sinon, les mêmes fichiers à la racine du dépôt.

``config.toml.local`` est fusionné par-dessus ``config.toml``. Le fichier
``.env`` est chargé avant les TOML et ne remplace jamais une variable déjà
présente dans l'environnement.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .console import warn
from .constants import CONFIG_FILENAMES, DEFAULT_ENV_FILENAME
from .errors import ConfigurationError

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 avec tomli
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:  # pragma: no cover
        tomllib = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Fusion de dictionnaires
# ---------------------------------------------------------------------------


def deep_merge_dict(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Fusionne récursivement ``overlay`` dans ``base`` sans muter les entrées.

    Les tables TOML sont fusionnées ; toute autre valeur de ``overlay`` remplace
    celle de ``base``. Les listes sont remplacées, jamais concaténées, afin de
    garder un comportement prévisible pour ``tags`` ou ``excluded``.
    """
    merged = dict(base)
    for key, value in overlay.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deep_merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


# ---------------------------------------------------------------------------
# Fichiers TOML
# ---------------------------------------------------------------------------


class TomlFileLoader:
    """Charge des fichiers TOML et produit un dictionnaire fusionné."""

    def load(self, path: Path) -> dict[str, Any]:
        if tomllib is None:
            raise ConfigurationError(
                "la lecture de config.toml nécessite Python 3.11+ "
                "(ou le module tomli sur Python 3.10)"
            )
        try:
            with path.open("rb") as handle:
                data = tomllib.load(handle)
        except OSError as exc:
            raise ConfigurationError("lecture de %s impossible : %s" % (path, exc)) from exc
        except Exception as exc:
            raise ConfigurationError("config.toml invalide (%s) : %s" % (path, exc)) from exc
        if not isinstance(data, dict):
            raise ConfigurationError(
                "config.toml invalide (%s) : la racine doit être une table" % path
            )
        return data

    def load_many(self, paths: Iterable[Path]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for path in paths:
            merged = deep_merge_dict(merged, self.load(path))
        return merged


class ConfigFileLocator:
    """Découvre les fichiers TOML à charger, dans l'ordre de fusion."""

    def __init__(self, project_dir: Path | None = None) -> None:
        self.project_dir = (project_dir or project_directory()).resolve()

    def discover(self, explicit: str | None = None) -> list[Path]:
        if explicit:
            path = Path(explicit).expanduser().resolve()
            if not path.is_file():
                raise ConfigurationError("fichier de configuration introuvable : %s" % path)
            return [path]

        env_path = (os.environ.get("ODYSEE_CONFIG") or "").strip()
        if env_path:
            path = Path(env_path).expanduser().resolve()
            if not path.is_file():
                raise ConfigurationError(
                    "ODYSEE_CONFIG pointe vers un fichier introuvable : %s" % path
                )
            return [path]

        for directory in (Path.cwd().resolve(), self.project_dir):
            base = directory / CONFIG_FILENAMES[0]
            local = directory / CONFIG_FILENAMES[1]
            if base.is_file() or local.is_file():
                return [candidate for candidate in (base, local) if candidate.is_file()]
        return []


# ---------------------------------------------------------------------------
# Fichiers .env
# ---------------------------------------------------------------------------


def unquote_dotenv_value(value: str) -> str:
    """Retire les guillemets et interprète les échappements d'une valeur .env."""
    value = value.strip()
    if len(value) < 2 or value[0] not in ("'", '"') or value[-1] != value[0]:
        return value
    quote = value[0]
    inner = value[1:-1]
    if quote == "'":
        return inner
    replacements = {
        r"\n": "\n",
        r"\r": "\r",
        r"\t": "\t",
        r'\"': '"',
        r"\'": "'",
        r"\\": "\\",
    }
    for source, target in replacements.items():
        inner = inner.replace(source, target)
    return inner


class DotEnvLoader:
    """Charge un fichier ``.env`` simple, sans dépendance externe."""

    _KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

    def __init__(self, project_dir: Path | None = None) -> None:
        self.project_dir = (project_dir or project_directory()).resolve()

    def discover(self, explicit: str | None, config_files: Iterable[Path]) -> list[Path]:
        """Retourne les fichiers .env à charger, sans doublon."""
        if explicit:
            path = Path(explicit).expanduser().resolve()
            if not path.is_file():
                raise ConfigurationError("fichier .env introuvable : %s" % path)
            return [path]

        candidates = [Path.cwd() / DEFAULT_ENV_FILENAME, self.project_dir / DEFAULT_ENV_FILENAME]
        config_list = list(config_files)
        if config_list:
            candidates.append(config_list[0].parent / DEFAULT_ENV_FILENAME)

        files: list[Path] = []
        seen: set[Path] = set()
        for candidate in candidates:
            resolved = candidate.expanduser().resolve()
            if resolved.is_file() and resolved not in seen:
                seen.add(resolved)
                files.append(resolved)
        return files

    def load(self, path: Path, override: bool = False) -> dict[str, str]:
        """Charge les variables d'un fichier .env dans l'environnement."""
        loaded: dict[str, str] = {}
        if not path.is_file():
            return loaded
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            warn("lecture de %s impossible : %s" % (path, exc))
            return loaded

        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            key, separator, raw_value = line.partition("=")
            key = key.strip()
            if not separator or not self._KEY_PATTERN.fullmatch(key):
                continue
            value = unquote_dotenv_value(raw_value)
            if not raw_value.strip().startswith(("'", '"')):
                value = re.sub(r"\s+#.*$", "", value).strip()
            loaded[key] = value
            if override or key not in os.environ:
                os.environ[key] = value
        return loaded

    def load_many(self, paths: Iterable[Path]) -> dict[str, str]:
        loaded: dict[str, str] = {}
        for path in paths:
            loaded.update(self.load(path))
        return loaded


# ---------------------------------------------------------------------------
# Configuration d'exécution
# ---------------------------------------------------------------------------


@dataclass
class RuntimeConfig:
    """Configuration fusionnée et chemins associés.

    ``data`` contient le résultat de la fusion des TOML. ``config_files`` et
    ``env_files`` servent aux messages d'information et à la résolution des
    chemins relatifs (vignettes, etc.).
    """

    data: dict[str, Any] = field(default_factory=dict)
    config_files: list[Path] = field(default_factory=list)
    env_files: list[Path] = field(default_factory=list)
    project_dir: Path = field(default_factory=lambda: project_directory())

    @property
    def config_dir(self) -> Path | None:
        return self.config_files[0].parent if self.config_files else None

    def section(self, *keys: str) -> dict[str, Any]:
        """Retourne une table imbriquée, ou ``{}`` si elle n'existe pas."""
        value: Any = self.data
        for key in keys:
            if not isinstance(value, dict):
                return {}
            value = value.get(key)
        return value if isinstance(value, dict) else {}

    def value(self, section: str, key: str, default: Any = None) -> Any:
        """Retourne une valeur d'une section, ou ``default``."""
        data = self.section(section)
        value = data.get(key)
        return default if value is None else value

    @classmethod
    def load(
        cls,
        config_path: str | None = None,
        env_path: str | None = None,
        project_dir: Path | None = None,
    ) -> "RuntimeConfig":
        """Découvre, charge puis fusionne ``.env`` et les fichiers TOML."""
        root = (project_dir or project_directory()).resolve()
        locator = ConfigFileLocator(root)
        config_files = locator.discover(config_path)

        dotenv = DotEnvLoader(root)
        env_files = dotenv.discover(env_path, config_files)
        dotenv.load_many(env_files)

        data = TomlFileLoader().load_many(config_files)
        return cls(
            data=data,
            config_files=config_files,
            env_files=env_files,
            project_dir=root,
        )


def project_directory() -> Path:
    """Retourne la racine du dépôt (le parent du paquet)."""
    return Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Profils de préparation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileMatch:
    """Résultat de la recherche d'un profil pour un fichier vidéo."""

    key: str
    data: dict[str, Any]
    matched: bool

    @property
    def identifier(self) -> str:
        return str(self.data.get("identifier") or "")


class ProfileRegistry:
    """Résout le profil de configuration correspondant à un nom de fichier."""

    def __init__(self, profiles: dict[str, Any] | None = None) -> None:
        self._profiles: dict[str, Any] = profiles or {}

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "ProfileRegistry":
        profiles = config.get("profiles")
        return cls(profiles if isinstance(profiles, dict) else {})

    def __bool__(self) -> bool:
        return bool(self._profiles)

    @property
    def profiles(self) -> dict[str, Any]:
        return self._profiles

    def find(self, base_name: str, requested: str | None = None) -> ProfileMatch:
        """Trouve un profil explicite ou par préfixe d'identifiant.

        En cas de plusieurs préfixes compatibles, le plus long gagne : un profil
        ``le.maillon.faible.`` est ainsi préféré à un profil ``le.``.
        """
        if requested:
            for key, value in self._profiles.items():
                if str(key).lower() != requested.lower():
                    continue
                if not isinstance(value, dict):
                    raise ConfigurationError(
                        "profil %r invalide dans config.toml" % requested
                    )
                return ProfileMatch(str(key), value, True)
            available = ", ".join(sorted(str(key) for key in self._profiles)) or "(aucun)"
            raise ConfigurationError(
                "profil %r introuvable. Profils disponibles : %s"
                % (requested, available)
            )

        lower_name = base_name.lower()
        matches: list[tuple[int, str, dict[str, Any]]] = []
        for key, value in self._profiles.items():
            if not isinstance(value, dict):
                continue
            identifier = str(value.get("identifier") or "").strip().lower()
            if identifier and lower_name.startswith(identifier):
                matches.append((len(identifier), str(key), value))

        if not matches:
            return ProfileMatch("", {}, False)

        matches.sort(key=lambda item: item[0], reverse=True)
        if len(matches) > 1:
            warn(
                "plusieurs profils correspondent à %s : %s ; profil retenu : %s"
                % (
                    base_name,
                    ", ".join(item[1] for item in matches),
                    matches[0][1],
                )
            )
        return ProfileMatch(matches[0][1], matches[0][2], True)

    def available_identifiers(self) -> str:
        """Liste lisible des identifiants, pour les messages d'erreur."""
        identifiers = [
            str(item.get("identifier") or key)
            for key, item in self._profiles.items()
            if isinstance(item, dict)
        ]
        return ", ".join(identifiers) or "(aucun)"


__all__ = [
    "ConfigFileLocator",
    "DotEnvLoader",
    "ProfileMatch",
    "ProfileRegistry",
    "RuntimeConfig",
    "TomlFileLoader",
    "deep_merge_dict",
    "project_directory",
    "unquote_dotenv_value",
]
