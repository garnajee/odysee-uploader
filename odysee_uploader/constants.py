"""Constantes partagées par les modules d'upload Odysee.

Les valeurs observées dans le client OdyseeSync et dans le frontend Odysee sont
regroupées ici afin d'éviter les « nombres magiques » dispersés.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Valeurs métier
# ---------------------------------------------------------------------------

DEFAULT_BID = "0.01000000"
DEFAULT_LICENSE = "None"
DEFAULT_CHANNEL = ""

VIDEO_EXTENSIONS: tuple[str, ...] = (
    ".mkv",
    ".mp4",
    ".mov",
    ".avi",
    ".webm",
    ".m4v",
    ".ts",
    ".flv",
)

# Codecs et formats pixel acceptés par les navigateurs pour une lecture directe.
BROWSER_VIDEO_CODECS = frozenset({"h264"})
BROWSER_AUDIO_CODECS = frozenset({"aac"})
BROWSER_PIX_FMTS = frozenset({"yuv420p", "yuvj420p"})

DEFAULT_VIDEO_LANGUAGE = "en"

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

CONFIG_FILENAMES: tuple[str, ...] = ("config.toml", "config.toml.local")
DEFAULT_ENV_FILENAME = ".env"

# ---------------------------------------------------------------------------
# Endpoints Odysee
# ---------------------------------------------------------------------------

DEFAULT_LBRY_API = "https://api.lbry.com"
DEFAULT_SDK_SERVER = "https://api.na-backend.odysee.com"
DEFAULT_PUBLISH_API = "https://api.na-backend.odysee.com/api/v1/asynqueries"
DEFAULT_THUMBNAIL_UPLOAD = "https://thumbs.odycdn.com/upload"
MAX_THUMBNAIL_SIZE = 5 * 1024 * 1024

# Endpoints du transport historique OdyseeSync.
DEFAULT_TUS_SERVER = "https://receptacle.cluster-alpha.odysee.tv/uploads/"
DEFAULT_RECEPTACLE_SERVER = "https://receptacle.cluster-alpha.odysee.tv"
DEFAULT_IAPI_SERVER = "https://api.odysee.com"

# ---------------------------------------------------------------------------
# Réglages réseau et protocoles
# ---------------------------------------------------------------------------

DEFAULT_APP_VERSION = "unknown"
DEFAULT_CHUNK_SIZE = 25 * 1024 * 1024  # 25 Mio, valeur du binaire OdyseeSync.
DEFAULT_PUBLISH_CHUNK_SIZE = 50 * 1024 * 1024  # 50 Mio, valeur du frontend.
DEFAULT_HTTP_TIMEOUT = 60.0
DEFAULT_UPLOAD_TIMEOUT = 60.0
DEFAULT_WAIT_SECONDS = 300.0
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_PUBLISH_TIMEOUT = 1800.0
DEFAULT_PUBLISH_INTERVAL = 5.0

TUS_VERSION = "1.0.0"
MAX_UPLOAD_ATTEMPTS = 10
MAX_CREATE_ATTEMPTS = 4
MAX_REDIRECTS = 5

MANIFEST_NAME = "manifest.yml"
MANIFEST_VERSION = "1.0"

SCRIPT_USER_AGENT = "odysee-tus-upload/2.0"

# Le nom du dossier de cache est conservé pour réutiliser les sessions déjà
# créées par la version précédente du script.
AUTH_CACHE_DIRECTORY = "odysee-tus-upload"

__all__ = [
    "AUTH_CACHE_DIRECTORY",
    "BROWSER_AUDIO_CODECS",
    "BROWSER_PIX_FMTS",
    "BROWSER_VIDEO_CODECS",
    "CONFIG_FILENAMES",
    "DEFAULT_APP_VERSION",
    "DEFAULT_BID",
    "DEFAULT_CHANNEL",
    "DEFAULT_CHUNK_SIZE",
    "DEFAULT_ENV_FILENAME",
    "DEFAULT_HTTP_TIMEOUT",
    "DEFAULT_IAPI_SERVER",
    "DEFAULT_LBRY_API",
    "DEFAULT_LICENSE",
    "DEFAULT_POLL_INTERVAL",
    "DEFAULT_PUBLISH_API",
    "DEFAULT_PUBLISH_CHUNK_SIZE",
    "DEFAULT_PUBLISH_INTERVAL",
    "DEFAULT_PUBLISH_TIMEOUT",
    "DEFAULT_RECEPTACLE_SERVER",
    "DEFAULT_SDK_SERVER",
    "DEFAULT_THUMBNAIL_UPLOAD",
    "DEFAULT_TUS_SERVER",
    "DEFAULT_UPLOAD_TIMEOUT",
    "DEFAULT_VIDEO_LANGUAGE",
    "DEFAULT_WAIT_SECONDS",
    "MANIFEST_NAME",
    "MANIFEST_VERSION",
    "MAX_CREATE_ATTEMPTS",
    "MAX_REDIRECTS",
    "MAX_THUMBNAIL_SIZE",
    "MAX_UPLOAD_ATTEMPTS",
    "SCRIPT_USER_AGENT",
    "TUS_VERSION",
    "VIDEO_EXTENSIONS",
]
