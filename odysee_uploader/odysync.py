"""Transport historique OdyseeSync (ZIP + Receptacle + IAPI).

Ce mode ne publie **pas** de claim Odysee : il reproduit le transport utilisé
par le client OdyseeSync. Le serveur Receptacle se charge ensuite de la
publication côté backend.

Pipeline :

1. fabrication d'un ZIP avec manifeste (taille + SHA-256 par fichier) ;
2. création d'un upload TUS sur Receptacle ;
3. envoi par blocs (25 Mio par défaut) avec reprise ;
4. vérification HEAD (taille, offset, checksum) ;
5. attente optionnelle des statuts Receptacle et IAPI.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sqlite3
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from .api import json_payload
from .config import RuntimeConfig
from .console import info, warn
from .constants import (
    DEFAULT_HTTP_TIMEOUT,
    DEFAULT_IAPI_SERVER,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_RECEPTACLE_SERVER,
    DEFAULT_TUS_SERVER,
    DEFAULT_UPLOAD_TIMEOUT,
    DEFAULT_WAIT_SECONDS,
    MANIFEST_NAME,
    MANIFEST_VERSION,
)
from .errors import (
    AuthenticationError,
    HttpError,
    OdyseeUploaderError,
    PackageError,
    UploadNotFoundError,
)
from .http import HttpClient
from .progress import ProgressPrinter
from .tus import TusClient, TusUploader
from .util import (
    build_access_token,
    format_bytes,
    go_platform,
    make_user_agent,
    read_json,
    rfc3339_now,
    sha256_file,
    write_json_atomic,
)


# ---------------------------------------------------------------------------
# Base locale OdyseeSync
# ---------------------------------------------------------------------------


class OdysyncDatabase:
    """Lecture seule de la base ``odysync.sqlite`` du client de bureau."""

    @staticmethod
    def default_path() -> Path:
        system = platform.system().lower()
        if system == "darwin":
            return (
                Path.home()
                / "Library"
                / "Application Support"
                / "Odysync"
                / "odysync.sqlite"
            )
        if system == "windows":
            appdata = os.environ.get("APPDATA") or str(
                Path.home() / "AppData" / "Roaming"
            )
            return Path(appdata) / "Odysync" / "odysync.sqlite"
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(base) / "Odysync" / "odysync.sqlite"

    def __init__(self, path: Path) -> None:
        self.path = path

    def load_channel(self, channel_query: str | None = None) -> dict[str, Any]:
        """Charge les chaînes puis sélectionne celle demandée."""
        if not self.path.exists():
            raise OdyseeUploaderError("base OdySync introuvable : %s" % self.path)

        uri = "file:%s?mode=ro" % urllib.parse.quote(str(self.path))
        try:
            conn = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as exc:
            raise OdyseeUploaderError(
                "ouverture SQLite impossible : %s" % exc
            ) from exc
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT id, title, claim_id, youtube_id, access_token FROM channels"
            ).fetchall()
        except sqlite3.Error as exc:
            raise OdyseeUploaderError(
                "lecture de la table channels impossible : %s" % exc
            ) from exc
        finally:
            conn.close()

        channels = [dict(row) for row in rows]
        if not channels:
            raise OdyseeUploaderError("aucune chaîne dans %s" % self.path)

        if channel_query:
            needle = channel_query.strip().lower()
            matches = []
            for channel in channels:
                values = [
                    str(channel.get("id", "")),
                    str(channel.get("title", "")),
                    str(channel.get("claim_id", "")),
                    str(channel.get("youtube_id", "")),
                ]
                if any(value.lower() == needle for value in values):
                    matches.append(channel)
            if not matches:
                matches = [
                    channel
                    for channel in channels
                    if needle in str(channel.get("title", "")).lower()
                ]
            if not matches:
                listing = ", ".join(
                    "%s (%s)" % (channel.get("title"), channel.get("youtube_id"))
                    for channel in channels
                )
                raise OdyseeUploaderError(
                    "chaîne %r introuvable. Chaînes disponibles : %s"
                    % (channel_query, listing)
                )
            if len(matches) > 1:
                listing = ", ".join(
                    "%s (%s)" % (channel.get("title"), channel.get("youtube_id"))
                    for channel in matches
                )
                raise OdyseeUploaderError(
                    "plusieurs chaînes correspondent à %r : %s"
                    % (channel_query, listing)
                )
            return matches[0]

        if len(channels) > 1:
            listing = ", ".join(
                "%s (%s)" % (channel.get("title"), channel.get("youtube_id"))
                for channel in channels
            )
            raise OdyseeUploaderError(
                "plusieurs chaînes dans la base ; utilisez --channel. "
                "Disponibles : %s" % listing
            )
        return channels[0]


# ---------------------------------------------------------------------------
# Manifeste et paquet ZIP
# ---------------------------------------------------------------------------


def _yaml_scalar(value: str) -> str:
    # Une chaîne JSON entre guillemets doubles est aussi une chaîne YAML valide.
    return json.dumps(value, ensure_ascii=False)


def _parse_yaml_scalar(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if value.startswith('"') and value.endswith('"'):
        try:
            return json.loads(value)
        except Exception:
            return value[1:-1]
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    return value


@dataclass
class PackageManifest:
    """Manifeste ``manifest.yml`` d'un paquet OdyseeSync."""

    version: str
    app_version: str
    created_at: str
    files: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def build(cls, files: Sequence[Path], app_version: str) -> "PackageManifest":
        entries: list[dict[str, Any]] = []
        for path in files:
            if not path.is_file():
                raise PackageError("fichier introuvable ou non régulier : %s" % path)
            entries.append(
                {
                    "path": path.name,
                    "size": path.stat().st_size,
                    "checksum": sha256_file(path),
                }
            )
        return cls(
            version=MANIFEST_VERSION,
            app_version=app_version,
            created_at=rfc3339_now(),
            files=entries,
        )

    def to_yaml(self) -> str:
        lines: list[str] = ["version: %s" % _yaml_scalar(str(self.version))]
        if self.app_version:
            lines.append("appVersion: %s" % _yaml_scalar(str(self.app_version)))
        lines.append("createdAt: %s" % self.created_at)
        lines.append("files:")
        for entry in self.files:
            lines.append("    - path: %s" % _yaml_scalar(str(entry["path"])))
            lines.append("      size: %d" % int(entry["size"]))
            lines.append("      checksum: %s" % _yaml_scalar(str(entry["checksum"])))
        return "\n".join(lines) + "\n"

    @staticmethod
    def parse_entries(text: str) -> list[dict[str, Any]]:
        """Parseur limité au sous-ensemble YAML du manifeste OdyseeSync."""
        entries: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("- path:"):
                if current is not None:
                    entries.append(current)
                current = {"path": _parse_yaml_scalar(line.split(":", 1)[1])}
            elif current is not None and line.startswith("path:"):
                current["path"] = _parse_yaml_scalar(line.split(":", 1)[1])
            elif current is not None and line.startswith("size:"):
                raw_size = line.split(":", 1)[1].strip()
                try:
                    current["size"] = int(raw_size)
                except ValueError:
                    current["size"] = None
            elif current is not None and line.startswith("checksum:"):
                current["checksum"] = _parse_yaml_scalar(line.split(":", 1)[1])
        if current is not None:
            entries.append(current)
        return entries


class MediaPackage:
    """Fabrique et valide les ZIP OdyseeSync."""

    @staticmethod
    def _zip_info(name: str, size: int) -> zipfile.ZipInfo:
        now = time.localtime()[:6]
        if now[0] < 1980:
            now = (1980, 1, 1, 0, 0, 0)
        info = zipfile.ZipInfo(filename=name, date_time=now)
        info.compress_type = zipfile.ZIP_STORED  # méthode 0, comme zipPacker.pack
        info.create_system = 3  # Unix
        info.external_attr = (0o100644 & 0xFFFF) << 16  # fichier régulier 0644
        info.file_size = size
        return info

    @classmethod
    def create(
        cls,
        files: Sequence[Path],
        zip_path: Path,
        app_version: str,
    ) -> PackageManifest:
        manifest = PackageManifest.build(files, app_version)
        yaml_bytes = manifest.to_yaml().encode("utf-8")
        zip_path.parent.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(
            str(zip_path), "w", compression=zipfile.ZIP_STORED, allowZip64=True
        ) as archive:
            for path in files:
                info = cls._zip_info(path.name, path.stat().st_size)
                with path.open("rb") as source, archive.open(info, "w") as destination:
                    shutil.copyfileobj(source, destination, length=1024 * 1024)
            manifest_info = cls._zip_info(MANIFEST_NAME, len(yaml_bytes))
            archive.writestr(manifest_info, yaml_bytes)
        return manifest

    @staticmethod
    def validate(zip_path: Path) -> dict[str, Any]:
        if not zip_path.is_file():
            raise PackageError("paquet introuvable : %s" % zip_path)
        try:
            with zipfile.ZipFile(str(zip_path), "r") as archive:
                names = archive.namelist()
                if MANIFEST_NAME not in names:
                    raise PackageError(
                        "manifeste %s absent du ZIP %s" % (MANIFEST_NAME, zip_path)
                    )
                manifest_text = archive.read(MANIFEST_NAME).decode("utf-8", "replace")
                entries = PackageManifest.parse_entries(manifest_text)
                if not entries:
                    raise PackageError("manifeste sans entrée 'files'")

                for entry in entries:
                    name = entry.get("path")
                    if not name:
                        raise PackageError("entrée de manifeste sans chemin")
                    try:
                        info = archive.getinfo(name)
                    except KeyError as exc:
                        raise PackageError(
                            "entrée %r déclarée dans le manifeste mais absente du ZIP"
                            % name
                        ) from exc

                    digest = hashlib.sha256()
                    with archive.open(info, "r") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            digest.update(chunk)
                    actual_checksum = digest.hexdigest()
                    expected_checksum = str(entry.get("checksum") or "").lower()
                    if expected_checksum and actual_checksum != expected_checksum:
                        raise PackageError(
                            "checksum invalide pour %s : attendu %s, obtenu %s"
                            % (name, expected_checksum, actual_checksum)
                        )
                    expected_size = entry.get("size")
                    if expected_size is not None and int(expected_size) != info.file_size:
                        raise PackageError(
                            "taille invalide pour %s : attendu %s, obtenu %s"
                            % (name, expected_size, info.file_size)
                        )
                return {
                    "manifest": manifest_text,
                    "entries": entries,
                    "names": names,
                }
        except zipfile.BadZipFile as exc:
            raise PackageError("ZIP invalide : %s" % exc) from exc


# ---------------------------------------------------------------------------
# État de reprise
# ---------------------------------------------------------------------------


class UploadStateStore:
    """Persiste l'URL TUS et les checksums pour reprendre un envoi."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> dict[str, Any]:
        return read_json(self.path)

    def write(self, state: dict[str, Any]) -> None:
        write_json_atomic(self.path, state)

    @staticmethod
    def matches(
        state: dict[str, Any],
        size: int,
        checksum: str,
        channel_id: str,
        video_id: str,
        artifact_id: str,
    ) -> bool:
        if not state:
            return False
        return (
            int(state.get("size") or -1) == size
            and str(state.get("checksum_sha256") or "").lower() == checksum.lower()
            and str(state.get("channel_id") or "") == channel_id
            and str(state.get("video_id") or "") == video_id
            and str(state.get("artifact_id") or "") == artifact_id
        )


# ---------------------------------------------------------------------------
# Clients Receptacle et IAPI
# ---------------------------------------------------------------------------


class ReceptacleClient:
    """Liste et suit les uploads du service Receptacle."""

    def __init__(
        self,
        server: str = DEFAULT_RECEPTACLE_SERVER,
        http_client: HttpClient | None = None,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        self.server = server
        self.http = http_client or HttpClient(timeout=timeout)
        self.timeout = timeout

    def list_uploads(
        self,
        token: str,
        channel_id: str,
        user_agent: str,
    ) -> list[dict[str, Any]]:
        base = self._base_url()
        if channel_id:
            url = "%s/uploads/%s/" % (
                base,
                urllib.parse.quote(channel_id, safe=""),
            )
        else:
            url = "%s/uploads/" % base
        headers = {
            "Authorization": "Bearer " + token,
            "User-Agent": user_agent,
            "Accept": "application/json",
            "Connection": "close",
        }
        response = self.http.request("GET", url, headers=headers, timeout=self.timeout)
        if response.status == 401:
            raise AuthenticationError(
                "Receptacle a refusé le token (401) : %s"
                % response.body.decode("utf-8", "replace")
            )
        if response.status != 200:
            raise HttpError(
                "liste des uploads Receptacle échouée (HTTP %d) : %s"
                % (response.status, response.body.decode("utf-8", "replace")),
                response.status,
                response.body,
                response.headers,
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except Exception as exc:
            raise OdyseeUploaderError(
                "réponse Receptacle non JSON : %s" % exc
            ) from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if data is None:
            return []
        if not isinstance(data, list):
            raise OdyseeUploaderError(
                "champ 'data' Receptacle inattendu : %r" % type(data)
            )
        return [item for item in data if isinstance(item, dict)]

    def _base_url(self) -> str:
        value = self.server.strip().rstrip("/")
        parsed = urllib.parse.urlsplit(value)
        if not parsed.scheme:
            raise OdyseeUploaderError("URL Receptacle invalide : %s" % value)
        if not parsed.path.endswith("/v1"):
            value += "/v1"
        return value

    def wait_for_status(
        self,
        token: str,
        channel_id: str,
        user_agent: str,
        video_id: str,
        size: int,
        checksum: str,
        timeout: float,
        interval: float,
    ) -> dict[str, Any] | None:
        deadline = time.time() + timeout
        last_status: str | None = None
        while time.time() < deadline:
            uploads = self.list_uploads(token, channel_id, user_agent)
            candidates = []
            for upload in uploads:
                if str(upload.get("video_id", "")) != video_id:
                    continue
                try:
                    upload_size = int(upload.get("size") or 0)
                except (TypeError, ValueError):
                    upload_size = 0
                if upload_size and upload_size != size:
                    continue
                upload_checksum = str(upload.get("checksum_sha256") or "").lower()
                if upload_checksum and checksum and upload_checksum != checksum.lower():
                    continue
                candidates.append(upload)

            if candidates:
                upload = candidates[-1]
                status = str(upload.get("status") or "")
                if status != last_status:
                    info(
                        "  Receptacle : video_id=%s status=%s id=%s"
                        % (video_id, status or "?", upload.get("id"))
                    )
                    last_status = status
                if status in ("processed", "synchronized"):
                    return upload
                if status in ("failed", "error", "cancelled"):
                    raise OdyseeUploaderError(
                        "upload Receptacle en échec : %s" % status
                    )
            time.sleep(interval)
        return None


class IapiClient:
    """Client de l'API IAPI utilisée par OdyseeSync."""

    def __init__(
        self,
        server: str = DEFAULT_IAPI_SERVER,
        http_client: HttpClient | None = None,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        self.server = server.rstrip("/")
        self.http = http_client or HttpClient(timeout=timeout)
        self.timeout = timeout

    def _request(
        self,
        token: str,
        endpoint: str,
        params: dict[str, Any] | None = None,
        user_agent: str = "",
    ) -> Any:
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint
        form: dict[str, Any] = {"access_token": token}
        if params:
            form.update(params)
        encoded = urllib.parse.urlencode(
            {key: value for key, value in form.items() if value is not None}
        ).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
            "Connection": "close",
        }
        if user_agent:
            headers["User-Agent"] = user_agent

        response = self.http.request(
            "POST",
            self.server + endpoint,
            headers=headers,
            body=encoded,
            timeout=self.timeout,
        )
        if response.status in (401, 403):
            raise AuthenticationError(
                "IAPI a refusé le token (HTTP %d) : %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                )
            )
        if response.status >= 400:
            raise HttpError(
                "IAPI a renvoyé une erreur (HTTP %d) : %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                ),
                response.status,
                response.body,
                response.headers,
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except Exception as exc:
            raise OdyseeUploaderError(
                "réponse IAPI non JSON (HTTP %d) : %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                )
            ) from exc
        if not isinstance(payload, dict):
            raise OdyseeUploaderError("réponse IAPI inattendue : %r" % payload)
        if not payload.get("success"):
            raise OdyseeUploaderError(
                "IAPI a renvoyé success=false : %s"
                % (payload.get("error") or "erreur inconnue")
            )
        return payload.get("data")

    def list_channels(self, token: str, user_agent: str = "") -> list[dict[str, Any]]:
        data = self._request(token, "/odysync/channels", user_agent=user_agent)
        if data is None:
            return []
        if not isinstance(data, list):
            raise OdyseeUploaderError("réponse /odysync/channels inattendue")
        return [item for item in data if isinstance(item, dict)]

    def synced_videos(
        self,
        token: str,
        channel_youtube_id: str,
        user_agent: str = "",
    ) -> list[dict[str, Any]]:
        data = self._request(
            token,
            "/odysync/synced_videos",
            {"channel_youtube_id": channel_youtube_id, "limit": 14999},
            user_agent=user_agent,
        )
        if data is None:
            return []
        if not isinstance(data, list):
            raise OdyseeUploaderError("réponse /odysync/synced_videos inattendue")
        return [item for item in data if isinstance(item, dict)]

    def wait_for_published(
        self,
        token: str,
        channel_id: str,
        video_id: str,
        user_agent: str,
        timeout: float,
        interval: float,
    ) -> dict[str, Any] | None:
        deadline = time.time() + timeout
        last_status: str | None = None
        while time.time() < deadline:
            items = self.synced_videos(token, channel_id, user_agent)
            for item in items:
                if str(item.get("video_id", "")) != video_id:
                    continue
                status = str(item.get("status") or "")
                if status != last_status:
                    info("  IAPI : video_id=%s status=%s" % (video_id, status or "?"))
                    last_status = status
                if status == "published":
                    return item
                if status in ("failed", "error", "rejected"):
                    raise OdyseeUploaderError(
                        "publication IAPI en échec : %s" % status
                    )
            time.sleep(interval)
        return None


# ---------------------------------------------------------------------------
# Identifiants et options
# ---------------------------------------------------------------------------


@dataclass
class OdysyncCredentials:
    """Identifiants résolus pour le transport OdyseeSync."""

    access_token: str
    channel_id: str
    db_channel: dict[str, Any] | None = None


class OdysyncCredentialResolver:
    """Résout le token IAPI et l'ID de chaîne YouTube."""

    def __init__(
        self,
        config: RuntimeConfig | None,
        options: "OdysyncOptions",
    ) -> None:
        self.config = config or RuntimeConfig()
        self.options = options

    def resolve(self) -> OdysyncCredentials:
        odysync_config = self.config.section("odysync")
        access_token = (
            self.options.access_token
            or os.environ.get("ODYSEE_ACCESS_TOKEN")
            or str(odysync_config.get("access_token") or "")
        )
        channel_id = self.options.channel_id or ""
        db_channel: dict[str, Any] | None = None

        need_db = bool(
            self.options.channel
            or self.options.db
            or not access_token
            or not channel_id
        )
        if need_db:
            db_path = (
                Path(self.options.db).expanduser()
                if self.options.db
                else OdysyncDatabase.default_path()
            )
            if db_path.exists():
                db_channel = OdysyncDatabase(db_path).load_channel(self.options.channel)
                if not access_token:
                    access_token = str(db_channel.get("access_token") or "")
                if not channel_id:
                    channel_id = str(db_channel.get("youtube_id") or "")
            elif self.options.db or self.options.channel:
                raise OdyseeUploaderError("base OdySync introuvable : %s" % db_path)

        if not access_token:
            raise OdyseeUploaderError(
                "token Odysee manquant : utilisez --access-token, "
                "ODYSEE_ACCESS_TOKEN ou --db/--channel"
            )
        return OdysyncCredentials(
            access_token=access_token,
            channel_id=channel_id,
            db_channel=db_channel,
        )


@dataclass
class OdysyncOptions:
    """Options du mode ``--odysync``."""

    videos: list[Path] = field(default_factory=list)
    zip: Path | None = None
    output: Path | None = None
    video_id: str = ""
    artifact_id: str | None = None
    channel_id: str = ""
    channel: str | None = None
    access_token: str = ""
    db: Path | None = None
    tus_server: str = DEFAULT_TUS_SERVER
    receptacle_server: str = DEFAULT_RECEPTACLE_SERVER
    iapi_server: str = DEFAULT_IAPI_SERVER
    app_version: str = "unknown"
    app_platform: str = field(default_factory=go_platform)
    user_agent: str = ""
    chunk_size_mb: int = 25
    timeout: float = DEFAULT_HTTP_TIMEOUT
    upload_timeout: float = DEFAULT_UPLOAD_TIMEOUT
    wait: float = DEFAULT_WAIT_SECONDS
    wait_published: float = 0.0
    poll_interval: float = DEFAULT_POLL_INTERVAL
    remote_id: str | None = None
    state_file: Path | None = None
    no_state: bool = False
    no_recreate: bool = False
    package_only: bool = False


# ---------------------------------------------------------------------------
# Service OdyseeSync
# ---------------------------------------------------------------------------


class OdyseeSyncService:
    """Orchestre les actions ``--check-server``, ``--package-only`` et upload."""

    def __init__(
        self,
        options: OdysyncOptions,
        config: RuntimeConfig | None = None,
        http_client: HttpClient | None = None,
    ) -> None:
        self.options = options
        self.config = config or RuntimeConfig()
        self.http = http_client or HttpClient(timeout=options.timeout)
        self.user_agent = options.user_agent or make_user_agent(
            options.app_version, options.app_platform
        )

    # -- actions simples ----------------------------------------------------

    def check_server(self) -> dict[str, Any]:
        client = TusClient(
            self.options.tus_server,
            token="",
            user_agent=self.user_agent,
            timeout=self.options.timeout,
            http_client=self.http,
        )
        extensions, max_size = client.check_server()
        return {
            "tus_server": client.base_url,
            "extensions": extensions,
            "max_size": max_size,
            "max_size_human": format_bytes(max_size) if max_size else None,
        }

    def package_only(self) -> dict[str, Any]:
        if not self.options.video_id and not self.options.zip:
            raise OdyseeUploaderError(
                "--video-id est obligatoire pour nommer le paquet"
            )
        zip_path, artifact_id, size, checksum = self._prepare_package()
        return {
            "zip": str(zip_path),
            "size": size,
            "checksum_sha256": checksum,
            "artifact_id": artifact_id,
            "video_id": self.options.video_id,
        }

    def list_channels(self) -> list[dict[str, Any]]:
        credentials = OdysyncCredentialResolver(self.config, self.options).resolve()
        return IapiClient(
            self.options.iapi_server,
            http_client=self.http,
            timeout=self.options.timeout,
        ).list_channels(credentials.access_token, self.user_agent)

    # -- paquet -------------------------------------------------------------

    def _prepare_package(self) -> tuple[Path, str, int, str]:
        options = self.options
        if options.zip:
            zip_path = options.zip.expanduser().resolve()
            if not zip_path.is_file():
                raise OdyseeUploaderError("ZIP introuvable : %s" % zip_path)
            artifact_id = options.artifact_id or zip_path.name
        else:
            if not options.videos:
                raise OdyseeUploaderError(
                    "aucun fichier média : utilisez --video ou --zip"
                )
            files = [path.expanduser().resolve() for path in options.videos]
            for path in files:
                if not path.is_file():
                    raise OdyseeUploaderError("fichier média introuvable : %s" % path)

            artifact_id = options.artifact_id or ("%s.zip" % options.video_id)
            zip_path = (
                options.output.expanduser().resolve()
                if options.output
                else Path.cwd() / artifact_id
            )
            if options.package_only or not zip_path.exists():
                MediaPackage.create(files, zip_path, options.app_version)
            else:
                # Un ZIP existant du même nom n'est réutilisé que s'il est valide.
                try:
                    MediaPackage.validate(zip_path)
                except PackageError:
                    MediaPackage.create(files, zip_path, options.app_version)

        MediaPackage.validate(zip_path)
        size = zip_path.stat().st_size
        checksum = sha256_file(zip_path)
        artifact_id = options.artifact_id or zip_path.name
        return zip_path, artifact_id, size, checksum

    # -- upload -------------------------------------------------------------

    def run(self) -> dict[str, Any]:
        options = self.options
        credentials = OdysyncCredentialResolver(self.config, options).resolve()
        access_token = credentials.access_token
        channel_id = credentials.channel_id

        if not channel_id:
            raise OdyseeUploaderError(
                "channel ID YouTube manquant : utilisez --channel-id ou "
                "--channel/--db"
            )
        if not options.video_id:
            raise OdyseeUploaderError("--video-id est obligatoire pour un upload")

        app_platform = options.app_platform.strip() or go_platform()
        user_agent = options.user_agent or make_user_agent(
            options.app_version, app_platform
        )
        zip_path, artifact_id, size, checksum = self._prepare_package()

        token = build_access_token(access_token, channel_id)
        client = TusClient(
            options.tus_server,
            token=token,
            user_agent=user_agent,
            timeout=options.upload_timeout,
            http_client=self.http,
        )
        _, max_size = client.check_server()
        if max_size is not None and size > max_size:
            raise OdyseeUploaderError(
                "paquet de %s supérieur à la limite TUS de %s"
                % (format_bytes(size), format_bytes(max_size))
            )

        metadata = {
            "channel_id": channel_id,
            "video_id": options.video_id,
            "artifact_id": artifact_id,
            "checksum_sha256": checksum,
            "app_version": options.app_version,
            "app_platform": app_platform,
        }

        state_path = (
            options.state_file.expanduser().resolve()
            if options.state_file
            else zip_path.with_suffix(zip_path.suffix + ".upload.json")
        )
        store = UploadStateStore(state_path)
        state = {} if options.no_state else store.read()
        remote_id = options.remote_id or (
            str(state.get("remote_id") or "")
            if UploadStateStore.matches(
                state, size, checksum, channel_id, options.video_id, artifact_id
            )
            else ""
        )
        upload_url = ""

        if remote_id:
            if state and str(state.get("remote_id") or "") == remote_id:
                candidate_url = str(state.get("upload_url") or "")
            else:
                candidate_url = ""
            if (
                candidate_url
                and urllib.parse.urlsplit(candidate_url).netloc
                == urllib.parse.urlsplit(client.base_url).netloc
            ):
                upload_url = candidate_url
            else:
                upload_url = urllib.parse.urljoin(client.base_url, remote_id)

            try:
                offset, remote_length, remote_metadata, _ = client.head(upload_url)
                if remote_length is not None and remote_length != size:
                    raise UploadNotFoundError(
                        "taille distante %d != %d" % (remote_length, size)
                    )
                remote_checksum = str(
                    remote_metadata.get("checksum_sha256", "")
                ).lower()
                if remote_checksum and remote_checksum != checksum.lower():
                    raise UploadNotFoundError(
                        "checksum distant %s != %s"
                        % (remote_checksum, checksum.lower())
                    )
                info(
                    "  Reprise de l'upload %s à l'offset %d/%d"
                    % (remote_id, offset, size)
                )
            except UploadNotFoundError as exc:
                if options.no_recreate:
                    raise OdyseeUploaderError(
                        "upload à reprendre introuvable : %s" % exc
                    ) from exc
                warn(
                    "upload %s introuvable (%s), création d'un nouvel upload"
                    % (remote_id, exc)
                )
                remote_id = ""
                upload_url = ""

        if not remote_id:
            upload_url = client.create(size, metadata)
            remote_id = remote_id_from_url(upload_url)
            info("  Upload créé : %s" % upload_url)

        if not options.no_state:
            store.write(
                {
                    "remote_id": remote_id,
                    "upload_url": upload_url,
                    "size": size,
                    "checksum_sha256": checksum,
                    "channel_id": channel_id,
                    "video_id": options.video_id,
                    "artifact_id": artifact_id,
                    "app_version": options.app_version,
                    "app_platform": app_platform,
                    "updated_at": rfc3339_now(),
                }
            )

        printer = ProgressPrinter(size)
        try:
            TusUploader(client).upload(
                upload_url,
                zip_path,
                size,
                checksum,
                max(1, options.chunk_size_mb) * 1024 * 1024,
                progress=printer,
            )
        finally:
            printer.close()

        receptacle_upload: dict[str, Any] | None = None
        if options.wait > 0:
            info(
                "  Attente du statut terminal Receptacle (max %.0fs)..."
                % options.wait
            )
            receptacle_upload = ReceptacleClient(
                options.receptacle_server,
                http_client=self.http,
                timeout=options.timeout,
            ).wait_for_status(
                token,
                channel_id,
                user_agent,
                options.video_id,
                size,
                checksum,
                options.wait,
                options.poll_interval,
            )
            if receptacle_upload is None:
                warn("statut terminal non observé avant le timeout")

        iapi_item: dict[str, Any] | None = None
        if options.wait_published > 0:
            info(
                "  Attente du statut IAPI 'published' (max %.0fs)..."
                % options.wait_published
            )
            iapi_item = IapiClient(
                options.iapi_server,
                http_client=self.http,
                timeout=options.timeout,
            ).wait_for_published(
                access_token,
                channel_id,
                options.video_id,
                user_agent,
                options.wait_published,
                options.poll_interval,
            )
            if iapi_item is None:
                warn("statut 'published' non observé avant le timeout")

        if not options.no_state:
            state.update(
                {
                    "remote_id": remote_id,
                    "upload_url": upload_url,
                    "size": size,
                    "checksum_sha256": checksum,
                    "channel_id": channel_id,
                    "video_id": options.video_id,
                    "artifact_id": artifact_id,
                    "app_version": options.app_version,
                    "app_platform": app_platform,
                    "receptacle_status": (
                        receptacle_upload.get("status") if receptacle_upload else None
                    ),
                    "iapi_status": iapi_item.get("status") if iapi_item else None,
                    "updated_at": rfc3339_now(),
                }
            )
            store.write(state)

        return {
            "zip": str(zip_path),
            "size": size,
            "checksum_sha256": checksum,
            "artifact_id": artifact_id,
            "channel_id": channel_id,
            "video_id": options.video_id,
            "remote_id": remote_id,
            "upload_url": upload_url,
            "receptacle_status": (
                receptacle_upload.get("status") if receptacle_upload else None
            ),
            "iapi_status": iapi_item.get("status") if iapi_item else None,
            "published": bool(iapi_item and iapi_item.get("status") == "published"),
            "note": (
                "remote_id est l'ID d'upload TUS, pas un claim ID Odysee. "
                "La publication du claim est faite côté serveur "
                "OdySync/Receptacle."
            ),
        }


__all__ = [
    "IapiClient",
    "MediaPackage",
    "OdysyncCredentialResolver",
    "OdysyncCredentials",
    "OdysyncDatabase",
    "OdysyncOptions",
    "OdyseeSyncService",
    "PackageManifest",
    "ReceptacleClient",
    "UploadStateStore",
]
