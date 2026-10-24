"""Configuration discovery, loading, and merging.

TOML file search order (without ``--config``):

1. ``config.toml`` then ``config.toml.local`` in the current directory;
2. otherwise, the same files at the repository root.

``config.toml.local`` is merged over ``config.toml``. The ``.env`` file is
loaded before the TOML files and never overwrites a variable that is already
present in the environment.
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
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 with tomli
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:  # pragma: no cover
        tomllib = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Dictionary merging
# ---------------------------------------------------------------------------


def deep_merge_dict(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge ``overlay`` into ``base`` without mutating entries.

    TOML tables are merged; any other value in ``overlay`` replaces the value in
    ``base``. Lists are replaced, never concatenated, to keep predictable
    behavior for ``tags`` or ``excluded``.
    """
    merged = dict(base)
    for key, value in overlay.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deep_merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


# ---------------------------------------------------------------------------
# TOML files
# ---------------------------------------------------------------------------


class TomlFileLoader:
    """Load TOML files and produce a merged dictionary."""

    def load(self, path: Path) -> dict[str, Any]:
        if tomllib is None:
            raise ConfigurationError(
                "reading config.toml requires Python 3.11+ "
                "(or the tomli module on Python 3.10)"
            )
        try:
            with path.open("rb") as handle:
                data = tomllib.load(handle)
        except OSError as exc:
            raise ConfigurationError("cannot read %s: %s" % (path, exc)) from exc
        except Exception as exc:
            raise ConfigurationError("invalid config.toml (%s): %s" % (path, exc)) from exc
        if not isinstance(data, dict):
            raise ConfigurationError(
                "invalid config.toml (%s): the root must be a table" % path
            )
        return data

    def load_many(self, paths: Iterable[Path]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for path in paths:
            merged = deep_merge_dict(merged, self.load(path))
        return merged


class ConfigFileLocator:
    """Discover the TOML files to load, in merge order."""

    def __init__(self, project_dir: Path | None = None) -> None:
        self.project_dir = (project_dir or project_directory()).resolve()

    def discover(self, explicit: str | None = None) -> list[Path]:
        if explicit:
            path = Path(explicit).expanduser().resolve()
            if not path.is_file():
                raise ConfigurationError("configuration file not found: %s" % path)
            return [path]

        env_path = (os.environ.get("ODYSEE_CONFIG") or "").strip()
        if env_path:
            path = Path(env_path).expanduser().resolve()
            if not path.is_file():
                raise ConfigurationError(
                    "ODYSEE_CONFIG points to a missing file: %s" % path
                )
            return [path]

        for directory in (Path.cwd().resolve(), self.project_dir):
            base = directory / CONFIG_FILENAMES[0]
            local = directory / CONFIG_FILENAMES[1]
            if base.is_file() or local.is_file():
                return [candidate for candidate in (base, local) if candidate.is_file()]
        return []


# ---------------------------------------------------------------------------
# .env files
# ---------------------------------------------------------------------------


def unquote_dotenv_value(value: str) -> str:
    """Strip quotes and interpret escapes in a .env value."""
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
    """Load a simple ``.env`` file without external dependencies."""

    _KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

    def __init__(self, project_dir: Path | None = None) -> None:
        self.project_dir = (project_dir or project_directory()).resolve()

    def discover(self, explicit: str | None, config_files: Iterable[Path]) -> list[Path]:
        """Return the .env files to load, without duplicates."""
        if explicit:
            path = Path(explicit).expanduser().resolve()
            if not path.is_file():
                raise ConfigurationError(".env file not found: %s" % path)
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
        """Load variables from a .env file into the environment."""
        loaded: dict[str, str] = {}
        if not path.is_file():
            return loaded
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            warn("cannot read %s: %s" % (path, exc))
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
# Runtime configuration
# ---------------------------------------------------------------------------


@dataclass
class RuntimeConfig:
    """Merged configuration and associated paths.

    ``data`` contains the result of merging the TOML files. ``config_files``
    and ``env_files`` are used for informational messages and for resolving
    relative paths (thumbnails, etc.).
    """

    data: dict[str, Any] = field(default_factory=dict)
    config_files: list[Path] = field(default_factory=list)
    env_files: list[Path] = field(default_factory=list)
    project_dir: Path = field(default_factory=lambda: project_directory())

    @property
    def config_dir(self) -> Path | None:
        return self.config_files[0].parent if self.config_files else None

    def section(self, *keys: str) -> dict[str, Any]:
        """Return a nested table, or ``{}`` if it does not exist."""
        value: Any = self.data
        for key in keys:
            if not isinstance(value, dict):
                return {}
            value = value.get(key)
        return value if isinstance(value, dict) else {}

    def value(self, section: str, key: str, default: Any = None) -> Any:
        """Return a value from a section, or ``default``."""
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
        """Discover, load, then merge ``.env`` and the TOML files."""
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
    """Return the repository root (the parent of the package)."""
    return Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Preparation profiles
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileMatch:
    """Result of looking up a profile for a video file."""

    key: str
    data: dict[str, Any]
    matched: bool

    @property
    def identifier(self) -> str:
        return str(self.data.get("identifier") or "")


class ProfileRegistry:
    """Resolve the configuration profile matching a file name."""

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
        """Find an explicit profile or one matching an identifier prefix.

        When several prefixes match, the longest one wins: a profile named
        ``le.maillon.faible.`` is preferred over a profile named ``le.``.
        """
        if requested:
            for key, value in self._profiles.items():
                if str(key).lower() != requested.lower():
                    continue
                if not isinstance(value, dict):
                    raise ConfigurationError(
                        "invalid profile %r in config.toml" % requested
                    )
                return ProfileMatch(str(key), value, True)
            available = ", ".join(sorted(str(key) for key in self._profiles)) or "(none)"
            raise ConfigurationError(
                "profile %r not found. Available profiles: %s"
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
                "several profiles match %s: %s; selected profile: %s"
                % (
                    base_name,
                    ", ".join(item[1] for item in matches),
                    matches[0][1],
                )
            )
        return ProfileMatch(matches[0][1], matches[0][2], True)

    def available_identifiers(self) -> str:
        """Readable list of identifiers, for error messages."""
        identifiers = [
            str(item.get("identifier") or key)
            for key, item in self._profiles.items()
            if isinstance(item, dict)
        ]
        return ", ".join(identifiers) or "(none)"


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
