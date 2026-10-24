"""Point d'entrée CLI de l'upload et de la publication Odysee."""

from __future__ import annotations

import argparse
import http.client
import json
import sys
from pathlib import Path
from typing import Sequence

from .auth import AuthTokenCache, LbryWebApi, OdyseeAuthenticator
from .channels import ChannelDirectory, SdkChannelApi
from .config import RuntimeConfig
from .console import info
from .constants import (
    DEFAULT_APP_VERSION,
    DEFAULT_BID,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_HTTP_TIMEOUT,
    DEFAULT_IAPI_SERVER,
    DEFAULT_LBRY_API,
    DEFAULT_LICENSE,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_PUBLISH_API,
    DEFAULT_PUBLISH_CHUNK_SIZE,
    DEFAULT_PUBLISH_INTERVAL,
    DEFAULT_PUBLISH_TIMEOUT,
    DEFAULT_RECEPTACLE_SERVER,
    DEFAULT_SDK_SERVER,
    DEFAULT_TUS_SERVER,
    DEFAULT_UPLOAD_TIMEOUT,
    DEFAULT_WAIT_SECONDS,
    SCRIPT_USER_AGENT,
)
from .credentials import CredentialResolver
from .errors import AuthenticationError, OdyseeUploaderError
from .http import HttpClient
from .odysync import OdysyncOptions, OdyseeSyncService
from .publishing import (
    PublishApi,
    PublishMetadataLoader,
    PublishOptions,
    VideoPublisher,
)
from .thumbnail_upload import ThumbnailUploader
from .util import format_bytes, go_platform


def build_parser() -> argparse.ArgumentParser:
    """Construit le parseur du script d'upload/publication."""
    parser = argparse.ArgumentParser(
        description=(
            "Publie une vidéo sur Odysee (mode par défaut : login email/mot de "
            "passe, upload TUS, stream_create) ou reproduit le transport "
            "OdyseeSync (--odysync)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exemples :\n"
            "  %(prog)s --list-channels\n"
            "  %(prog)s video.mp4 --metadata video.upload.json\n"
            "  %(prog)s video.mp4 --title 'Ma vidéo' --description '...' \\\n"
            "      --tag demo --channel '@ma-chaine'\n"
            "  %(prog)s --odysync --video video.mp4 --video-id dQw4w9WgXcQ \\\n"
            "      --channel 'Ma chaîne'\n"
            "  %(prog)s --check-server\n"
            "\n"
            "Les identifiants sont lus depuis ODYSEE_EMAIL/ODYSEE_PASSWORD,\n"
            "un fichier .env ou la section [user] de config.toml.\n"
            "Préparez la vidéo et les métadonnées avec :\n"
            "  odysee_prepare_upload.py video.mkv --config config.toml\n"
        ),
    )
    parser.add_argument(
        "videos",
        nargs="*",
        metavar="FICHIER",
        help=(
            "vidéo à publier (mode par défaut) ou fichier(s) média à empaqueter "
            "(--odysync, ignoré si --zip est fourni)"
        ),
    )
    parser.add_argument(
        "--video",
        dest="video_option",
        action="append",
        metavar="FICHIER",
        help="vidéo (répétable en mode --odysync ; une seule en mode publication)",
    )
    parser.add_argument(
        "--metadata",
        metavar="JSON",
        help="métadonnées produites par odysee_prepare_upload.py",
    )
    parser.add_argument(
        "--config",
        metavar="TOML",
        help=(
            "config.toml à utiliser (défaut : config.toml et config.toml.local "
            "du dossier courant, puis de la racine du dépôt)"
        ),
    )
    parser.add_argument(
        "--env-file",
        metavar="FICHIER",
        help="fichier .env à charger (défaut : .env du dossier courant)",
    )
    parser.add_argument(
        "--odysync",
        action="store_true",
        help=(
            "utiliser l'ancien flux OdyseeSync (ZIP + Receptacle) ; ce mode ne "
            "publie pas de claim"
        ),
    )
    parser.add_argument("--zip", help="paquet ZIP existant (au lieu de --video, --odysync)")
    parser.add_argument("--output", help="chemin du ZIP à créer (--odysync)")
    parser.add_argument("--video-id", help="ID YouTube de la vidéo (--odysync)")
    parser.add_argument(
        "--artifact-id",
        help="nom du ZIP / artifact_id (défaut: <video-id>.zip, --odysync)",
    )
    parser.add_argument(
        "--channel-id",
        help=(
            "mode publication : claim ID Odysee de la chaîne ; "
            "mode --odysync : ID YouTube de la chaîne (ex. UC...)"
        ),
    )
    parser.add_argument(
        "--odysee-channel-id",
        help="claim ID Odysee de la chaîne cible (mode publication)",
    )
    parser.add_argument(
        "--channel-index",
        type=int,
        help="index 1-based de la chaîne cible, dans l'ordre de création (mode publication)",
    )
    parser.add_argument(
        "--channel",
        help=(
            "mode publication : nom, titre ou claim ID de la chaîne ; "
            "mode --odysync : nom, claim_id ou youtube_id dans la DB"
        ),
    )
    parser.add_argument(
        "--access-token",
        help="token IAPI OdyseeSync (ou variable ODYSEE_ACCESS_TOKEN, --odysync)",
    )
    parser.add_argument(
        "--auth-token",
        help="token de session Odysee (ou variable ODYSEE_AUTH_TOKEN, mode publication)",
    )
    parser.add_argument(
        "--token-file",
        help="cache de session (défaut: ~/.config/odysee-tus-upload/auth.json)",
    )
    parser.add_argument(
        "--no-token-cache",
        action="store_true",
        help="ne pas lire ni écrire le cache de session",
    )
    parser.add_argument("--db", help="chemin de odysync.sqlite (--odysync)")
    parser.add_argument(
        "--lbry-api",
        default=DEFAULT_LBRY_API,
        help="API web LBRY/Odysee (défaut: %(default)s)",
    )
    parser.add_argument(
        "--sdk-server",
        default=DEFAULT_SDK_SERVER,
        help="serveur du proxy SDK Odysee (défaut: %(default)s)",
    )
    parser.add_argument(
        "--publish-api",
        default=DEFAULT_PUBLISH_API,
        help="API asynqueries de publication (défaut: %(default)s)",
    )
    parser.add_argument("--name", help="nom du claim (défaut: dérivé du titre)")
    parser.add_argument("--title", help="titre de la vidéo (défaut: nom du fichier)")
    parser.add_argument("--description", default=None, help="description de la vidéo")
    parser.add_argument(
        "--tag",
        action="append",
        help="tag (répétable ou séparé par des virgules)",
    )
    parser.add_argument(
        "--language",
        action="append",
        help="langue de la vidéo (répétable, défaut: en)",
    )
    parser.add_argument(
        "--thumbnail-url",
        default="",
        help="URL de vignette déjà hébergée",
    )
    parser.add_argument(
        "--thumbnail-file",
        metavar="IMAGE",
        help="vignette locale à envoyer sur thumbs.odycdn.com",
    )
    parser.add_argument(
        "--bid",
        default=None,
        help="dépôt en LBC (défaut: %s)" % DEFAULT_BID,
    )
    parser.add_argument(
        "--license",
        default=None,
        help="licence (défaut: %s)" % DEFAULT_LICENSE,
    )
    parser.add_argument(
        "--release-time",
        type=int,
        default=0,
        help="timestamp Unix de publication (défaut: maintenant)",
    )
    parser.add_argument(
        "--publish-timeout",
        type=float,
        default=DEFAULT_PUBLISH_TIMEOUT,
        help="attente max de stream_create en secondes (défaut: %(default)s)",
    )
    parser.add_argument(
        "--publish-interval",
        type=float,
        default=DEFAULT_PUBLISH_INTERVAL,
        help="intervalle de polling de publication (défaut: %(default)s)",
    )
    parser.add_argument(
        "--publish-chunk-size",
        type=int,
        default=DEFAULT_PUBLISH_CHUNK_SIZE // (1024 * 1024),
        help="taille des chunks TUS en Mio (défaut: %(default)s, comme le frontend)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="afficher le plan de publication sans uploader",
    )
    parser.add_argument(
        "--skip-email-check",
        action="store_true",
        help="ne pas bloquer si has_verified_email=false",
    )
    parser.add_argument(
        "--tus-server", default=DEFAULT_TUS_SERVER, help="URL TUS OdyseeSync"
    )
    parser.add_argument("--receptacle-server", default=DEFAULT_RECEPTACLE_SERVER)
    parser.add_argument("--iapi-server", default=DEFAULT_IAPI_SERVER)
    parser.add_argument("--app-version", default=DEFAULT_APP_VERSION)
    parser.add_argument("--app-platform", default=go_platform())
    parser.add_argument("--user-agent", help="User-Agent explicite")
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE // (1024 * 1024),
        help="taille des chunks en Mio (défaut: %(default)s, comme OdyseeSync)",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_HTTP_TIMEOUT)
    parser.add_argument("--upload-timeout", type=float, default=DEFAULT_UPLOAD_TIMEOUT)
    parser.add_argument(
        "--wait",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        help=(
            "attente du statut terminal Receptacle en secondes "
            "(--odysync, 0 = aucune)"
        ),
    )
    parser.add_argument(
        "--wait-published",
        type=float,
        default=0.0,
        help="attente du statut IAPI 'published' en secondes (--odysync, 0 = aucune)",
    )
    parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    parser.add_argument(
        "--remote-id", help="remote_id TUS existant pour reprendre (--odysync)"
    )
    parser.add_argument(
        "--state-file", help="fichier d'état (défaut: <zip>.upload.json)"
    )
    parser.add_argument(
        "--no-state", action="store_true", help="ne pas écrire de fichier d'état"
    )
    parser.add_argument(
        "--no-recreate",
        action="store_true",
        help="échouer si l'upload à reprendre n'existe plus",
    )
    parser.add_argument(
        "--package-only",
        action="store_true",
        help="fabriquer et valider le ZIP seulement (--odysync)",
    )
    parser.add_argument(
        "--check-server",
        action="store_true",
        help="vérifier OPTIONS/capabilities du serveur TUS OdyseeSync",
    )
    parser.add_argument(
        "--list-channels",
        action="store_true",
        help="lister les chaînes du compte Odysee (ou les chaînes IAPI avec --odysync)",
    )
    parser.add_argument("--json", action="store_true", help="sortie JSON sur stdout")
    parser.add_argument("--verbose", action="store_true")
    return parser


# ---------------------------------------------------------------------------
# Mode publication
# ---------------------------------------------------------------------------


def run_publish_mode(args: argparse.Namespace, runtime: RuntimeConfig) -> int:
    """Mode par défaut : login email/mot de passe et publication d'un claim."""
    if args.zip:
        raise OdyseeUploaderError(
            "--zip nécessite --odysync (le mode publication envoie une vidéo brute)"
        )

    metadata = (
        PublishMetadataLoader.load(args.metadata) if args.metadata else {}
    )
    upload_config = runtime.section("upload")

    raw_files = list(args.video_option or []) + list(args.videos or [])
    path: Path | None = None
    if not args.list_channels:
        if not raw_files and metadata.get("video"):
            raw_files = [str(metadata["video"])]
        if not raw_files:
            raise OdyseeUploaderError(
                "aucune vidéo : passez un chemin en argument, utilisez --video "
                "ou --metadata"
            )
        if len(raw_files) > 1:
            raise OdyseeUploaderError(
                "le mode publication accepte une seule vidéo à la fois "
                "(utilisez --odysync pour empaqueter plusieurs fichiers)"
            )
        path = Path(raw_files[0]).expanduser().resolve()
        if not path.is_file():
            raise OdyseeUploaderError("vidéo introuvable : %s" % path)
        if path.suffix.lower() != ".mp4":
            raise OdyseeUploaderError(
                "la vidéo doit être au format .mp4 (fichier reçu : %s). "
                "Utilisez odysee_prepare_upload.py pour la convertir."
                % path.name
            )

    credentials = CredentialResolver(runtime).resolve(args.auth_token)
    user_agent = args.user_agent or SCRIPT_USER_AGENT

    if args.no_token_cache:
        cache_path = None
    elif args.token_file:
        cache_path = Path(args.token_file).expanduser().resolve()
    else:
        cache_path = AuthTokenCache.default_path()

    http_client = HttpClient(timeout=args.timeout)
    api = LbryWebApi(
        args.lbry_api,
        http_client=http_client,
        user_agent=user_agent,
        timeout=args.timeout,
    )
    authenticator = OdyseeAuthenticator(
        api,
        AuthTokenCache(cache_path),
        timeout=args.timeout,
        user_agent=user_agent,
    )
    session = authenticator.login(
        credentials.email,
        credentials.password,
        auth_token=credentials.auth_token,
        use_cache=not args.no_token_cache,
    )
    token = session.auth_token
    user = session.user

    display_email = str(
        user.get("primary_email")
        or user.get("latest_claimed_email")
        or credentials.email
        or "?"
    )
    info(
        "Compte Odysee : %s (id=%s%s)"
        % (
            display_email,
            user.get("id", "?"),
            ", session en cache" if session.cached else "",
        )
    )

    if user.get("has_verified_email") is False and not args.skip_email_check:
        raise AuthenticationError(
            "l'email du compte Odysee n'est pas vérifié : la publication et le "
            "listing des chaînes nécessitent un email vérifié. Vérifiez l'email "
            "sur odysee.com, puis réessayez."
        )

    channels = SdkChannelApi(
        args.sdk_server,
        http_client=http_client,
        user_agent=user_agent,
        timeout=args.timeout,
    ).list_channels(token)
    directory = ChannelDirectory(channels)

    if args.list_channels:
        if args.json:
            print(json.dumps(directory.raw_list(), indent=2, ensure_ascii=False))
        else:
            print("Chaînes du compte (de la plus ancienne à la plus récente) :")
            for index, channel in enumerate(directory.ordered(), 1):
                marker = "  <- principale" if index == 1 else ""
                print("  %d. %s%s" % (index, channel.line(), marker))
        return 0

    channel_query = (
        args.channel
        or str(metadata.get("channel") or "")
        or str(upload_config.get("channel") or "")
    )
    channel = directory.select(
        query=channel_query,
        claim_id=args.odysee_channel_id or args.channel_id,
        index=args.channel_index,
    )

    if path is None:
        raise OdyseeUploaderError("vidéo introuvable")

    publish_api = PublishApi(
        args.publish_api,
        http_client=http_client,
        user_agent=user_agent,
        timeout=args.timeout,
    )
    thumbnail_uploader = ThumbnailUploader(
        http_client=http_client,
        timeout=args.timeout,
        user_agent=user_agent,
    )
    publisher = VideoPublisher(
        publish_api,
        http_client,
        thumbnail_uploader,
        user_agent,
    )
    options = PublishOptions(
        name=args.name,
        title=args.title,
        description=args.description,
        tags=args.tag,
        languages=args.language,
        bid=args.bid,
        license=args.license,
        release_time=args.release_time,
        thumbnail_url=args.thumbnail_url,
        thumbnail_file=args.thumbnail_file,
        dry_run=args.dry_run,
        timeout=args.timeout,
        upload_timeout=args.upload_timeout,
        publish_timeout=args.publish_timeout,
        publish_interval=args.publish_interval,
        publish_chunk_size_mb=args.publish_chunk_size,
    )
    result = publisher.publish(
        path,
        channel,
        token,
        metadata,
        options,
        upload_config,
    )

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    print()
    if result.get("dry_run"):
        print("Simulation terminée : aucun upload n'a été effectué.")
        print("  Vidéo      : %s" % result["video"])
        print(
            "  Chaîne     : %s | %s | claim=%s"
            % (
                result["channel"]["name"],
                result["channel"]["title"] or "(sans titre)",
                result["channel"]["claim_id"],
            )
        )
        print("  Claim      : %s" % result["claim_name"])
        print("  Titre      : %s" % result["title"])
        return 0

    print("Publication terminée.")
    print("  Vidéo      : %s" % result["video"])
    print(
        "  Chaîne     : %s | %s | claim=%s"
        % (
            result["channel"]["name"],
            result["channel"]["title"] or "(sans titre)",
            result["channel"]["claim_id"],
        )
    )
    print("  Claim      : %s" % result["claim_name"])
    print("  Titre      : %s" % result["title"])
    print("  Claim ID   : %s" % (result.get("claim_id") or "non renvoyé"))
    print("  URL LBRY   : %s" % (result.get("permanent_url") or "non renvoyée"))
    print("  URL web    : %s" % (result.get("web_url") or "non renvoyée"))
    print("  query_id   : %s" % result.get("query_id", "?"))
    print("  Upload TUS : %s" % result.get("upload_url", "?"))
    print()
    print(
        "La propagation du claim peut prendre quelques minutes. "
        "Vérifiez l'URL web avant de considérer la publication comme visible."
    )
    return 0


# ---------------------------------------------------------------------------
# Mode OdyseeSync
# ---------------------------------------------------------------------------


def run_odysync_mode(
    args: argparse.Namespace,
    runtime: RuntimeConfig,
) -> int:
    """Mode historique : ZIP, Receptacle, IAPI."""
    videos = [Path(item) for item in (list(args.video_option or []) + list(args.videos or []))]
    options = OdysyncOptions(
        videos=videos,
        zip=Path(args.zip) if args.zip else None,
        output=Path(args.output) if args.output else None,
        video_id=(args.video_id or "").strip(),
        artifact_id=args.artifact_id,
        channel_id=args.channel_id or "",
        channel=args.channel,
        access_token=args.access_token or "",
        db=Path(args.db) if args.db else None,
        tus_server=args.tus_server,
        receptacle_server=args.receptacle_server,
        iapi_server=args.iapi_server,
        app_version=args.app_version,
        app_platform=args.app_platform,
        user_agent=args.user_agent or "",
        chunk_size_mb=args.chunk_size,
        timeout=args.timeout,
        upload_timeout=args.upload_timeout,
        wait=args.wait,
        wait_published=args.wait_published,
        poll_interval=args.poll_interval,
        remote_id=args.remote_id,
        state_file=Path(args.state_file) if args.state_file else None,
        no_state=args.no_state,
        no_recreate=args.no_recreate,
        package_only=args.package_only,
    )
    service = OdyseeSyncService(
        options,
        config=runtime,
        http_client=HttpClient(timeout=args.timeout),
    )

    if args.check_server:
        result = service.check_server()
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print("Serveur TUS : %s" % result["tus_server"])
            print("Extensions  : %s" % ", ".join(result["extensions"]))
            print("Taille max  : %s" % (result["max_size_human"] or "inconnue"))
        return 0

    if args.package_only:
        result = service.package_only()
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print("Paquet   : %s" % result["zip"])
            print(
                "Taille   : %s (%d octets)"
                % (format_bytes(result["size"]), result["size"])
            )
            print("SHA-256  : %s" % result["checksum_sha256"])
            print("Artifact : %s" % result["artifact_id"])
        return 0

    if args.list_channels:
        channels = service.list_channels()
        if args.json:
            print(json.dumps(channels, indent=2, ensure_ascii=False))
        else:
            for channel in channels:
                print(
                    "%s | %s | claim=%s | youtube=%s"
                    % (
                        channel.get("channel_name", "?"),
                        channel.get("desired_channel_name", ""),
                        channel.get("channel_claim_id", ""),
                        channel.get("channel_id", ""),
                    )
                )
        return 0

    result = service.run()
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    print()
    print("Upload TUS terminé.")
    print("  Paquet      : %s" % result["zip"])
    print(
        "  Taille      : %s (%d octets)"
        % (format_bytes(result["size"]), result["size"])
    )
    print("  SHA-256     : %s" % result["checksum_sha256"])
    print("  remote_id   : %s" % result["remote_id"])
    print("  URL TUS     : %s" % result["upload_url"])
    print(
        "  Receptacle  : %s"
        % (result.get("receptacle_status") or "non vérifié")
    )
    print("  IAPI        : %s" % (result.get("iapi_status") or "non vérifié"))
    print()
    print(
        "Rappel : ce script ne crée pas de claim. Le remote_id n'est pas "
        "un claim ID ; la publication est réalisée par le backend OdySync."
    )
    return 0


# ---------------------------------------------------------------------------
# Entrée
# ---------------------------------------------------------------------------


def main(
    argv: Sequence[str] | None = None,
    project_dir: Path | None = None,
) -> int:
    """Exécute le mode demandé et retourne un code de sortie Unix."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        runtime = RuntimeConfig()
        if not args.check_server and not args.package_only:
            runtime = RuntimeConfig.load(
                config_path=args.config,
                env_path=args.env_file,
                project_dir=project_dir,
            )

        if not args.odysync and not args.package_only and not args.check_server:
            return run_publish_mode(args, runtime)
        return run_odysync_mode(args, runtime)

    except AuthenticationError as exc:
        print("Erreur d'authentification : %s" % exc, file=sys.stderr)
        return 2
    except OdyseeUploaderError as exc:
        print("Erreur : %s" % exc, file=sys.stderr)
        return 1
    except (OSError, http.client.HTTPException) as exc:
        print("Erreur réseau : %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrompu.", file=sys.stderr)
        return 130


__all__ = ["build_parser", "main", "run_odysync_mode", "run_publish_mode"]
