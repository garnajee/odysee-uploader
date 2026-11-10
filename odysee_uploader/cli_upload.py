"""CLI entry point for Odysee upload and publication."""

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
    """Build the parser for the upload/publish script."""
    parser = argparse.ArgumentParser(
        description=(
            "Publish a video to Odysee (default mode: email/password login, "
            "TUS upload, stream_create) or reproduce the OdyseeSync transport "
            "(--odysync)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  %(prog)s --list-channels\n"
            "  %(prog)s video.mp4 --metadata video.upload.json\n"
            "  %(prog)s video.mp4 --title 'My video' --description '...' \\\n"
            "      --tag demo --channel '@my-channel'\n"
            "  %(prog)s --odysync --video video.mp4 --video-id dQw4w9WgXcQ \\\n"
            "      --channel 'My channel'\n"
            "  %(prog)s --check-server\n"
            "\n"
            "Credentials are read from ODYSEE_EMAIL/ODYSEE_PASSWORD, a .env\n"
            "file, or the [user] section of config.toml.\n"
            "Prepare the video and its metadata with:\n"
            "  odysee_prepare_upload.py video.mkv --config config.toml\n"
        ),
    )
    parser.add_argument(
        "videos",
        nargs="*",
        metavar="FILE",
        help=(
            "video to publish (default mode) or media file(s) to package "
            "(--odysync, ignored when --zip is supplied)"
        ),
    )
    parser.add_argument(
        "--video",
        dest="video_option",
        action="append",
        metavar="FILE",
        help="video (repeatable in --odysync mode; only one in publish mode)",
    )
    parser.add_argument(
        "--metadata",
        metavar="JSON",
        help="metadata produced by odysee_prepare_upload.py",
    )
    parser.add_argument(
        "--config",
        metavar="TOML",
        help=(
            "config.toml to use (default: config.toml and config.toml.local "
            "from the current directory, then from the repository root)"
        ),
    )
    parser.add_argument(
        "--env-file",
        metavar="FILE",
        help=".env file to load (default: .env in the current directory)",
    )
    parser.add_argument(
        "--odysync",
        action="store_true",
        help=(
            "use the legacy OdyseeSync flow (ZIP + Receptacle); this mode "
            "does not publish a claim"
        ),
    )
    parser.add_argument("--zip", help="existing ZIP package (instead of --video, --odysync)")
    parser.add_argument("--output", help="path of the ZIP to create (--odysync)")
    parser.add_argument("--video-id", help="YouTube ID of the video (--odysync)")
    parser.add_argument(
        "--artifact-id",
        help="ZIP name / artifact_id (default: <video-id>.zip, --odysync)",
    )
    parser.add_argument(
        "--channel-id",
        help=(
            "publish mode: Odysee claim ID of the channel; "
            "--odysync mode: YouTube ID of the channel (e.g. UC...)"
        ),
    )
    parser.add_argument(
        "--odysee-channel-id",
        help="Odysee claim ID of the target channel (publish mode)",
    )
    parser.add_argument(
        "--channel-index",
        type=int,
        help="1-based index of the target channel, in creation order (publish mode)",
    )
    parser.add_argument(
        "--channel",
        help=(
            "publish mode: channel name, title, or claim ID; "
            "--odysync mode: name, claim_id, or youtube_id in the database"
        ),
    )
    parser.add_argument(
        "--access-token",
        help="OdyseeSync IAPI token (or ODYSEE_ACCESS_TOKEN, --odysync)",
    )
    parser.add_argument(
        "--auth-token",
        help="Odysee session token (or ODYSEE_AUTH_TOKEN, publish mode)",
    )
    parser.add_argument(
        "--token-file",
        help="session cache (default: ~/.config/odysee-tus-upload/auth.json)",
    )
    parser.add_argument(
        "--no-token-cache",
        action="store_true",
        help="do not read or write the session cache",
    )
    parser.add_argument("--db", help="path to odysync.sqlite (--odysync)")
    parser.add_argument(
        "--lbry-api",
        default=DEFAULT_LBRY_API,
        help="LBRY/Odysee web API (default: %(default)s)",
    )
    parser.add_argument(
        "--sdk-server",
        default=DEFAULT_SDK_SERVER,
        help="Odysee SDK proxy server (default: %(default)s)",
    )
    parser.add_argument(
        "--publish-api",
        default=DEFAULT_PUBLISH_API,
        help="publishing asynqueries API (default: %(default)s)",
    )
    parser.add_argument("--name", help="claim name (default: derived from the title)")
    parser.add_argument(
        "--legacy-claim-name",
        action="store_true",
        help=(
            "preserve the historical claim name from the file name "
            "(case, dots, and full length)"
        ),
    )
    parser.add_argument("--title", help="video title (default: file name)")
    parser.add_argument("--description", default=None, help="video description")
    parser.add_argument(
        "--tag",
        action="append",
        help="tag (repeatable or comma-separated)",
    )
    parser.add_argument(
        "--language",
        action="append",
        help="video language (repeatable, default: en)",
    )
    parser.add_argument(
        "--thumbnail-url",
        default="",
        help="URL of an already hosted thumbnail",
    )
    parser.add_argument(
        "--thumbnail-file",
        metavar="IMAGE",
        help="local thumbnail to upload to thumbs.odycdn.com",
    )
    parser.add_argument(
        "--bid",
        default=None,
        help="LBC deposit (default: %s)" % DEFAULT_BID,
    )
    parser.add_argument(
        "--license",
        default=None,
        help="license (default: %s)" % DEFAULT_LICENSE,
    )
    parser.add_argument(
        "--release-time",
        type=int,
        default=0,
        help="Unix publication timestamp (default: now)",
    )
    parser.add_argument(
        "--publish-timeout",
        type=float,
        default=DEFAULT_PUBLISH_TIMEOUT,
        help="max wait for stream_create in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--publish-interval",
        type=float,
        default=DEFAULT_PUBLISH_INTERVAL,
        help="publish polling interval (default: %(default)s)",
    )
    parser.add_argument(
        "--publish-chunk-size",
        type=int,
        default=DEFAULT_PUBLISH_CHUNK_SIZE // (1024 * 1024),
        help="TUS chunk size in MiB (default: %(default)s, like the frontend)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="show the publication plan without uploading",
    )
    parser.add_argument(
        "--skip-email-check",
        action="store_true",
        help="do not stop when has_verified_email=false",
    )
    parser.add_argument(
        "--tus-server", default=DEFAULT_TUS_SERVER, help="OdyseeSync TUS URL"
    )
    parser.add_argument("--receptacle-server", default=DEFAULT_RECEPTACLE_SERVER)
    parser.add_argument("--iapi-server", default=DEFAULT_IAPI_SERVER)
    parser.add_argument("--app-version", default=DEFAULT_APP_VERSION)
    parser.add_argument("--app-platform", default=go_platform())
    parser.add_argument("--user-agent", help="explicit User-Agent")
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE // (1024 * 1024),
        help="chunk size in MiB (default: %(default)s, like OdyseeSync)",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_HTTP_TIMEOUT)
    parser.add_argument("--upload-timeout", type=float, default=DEFAULT_UPLOAD_TIMEOUT)
    parser.add_argument(
        "--wait",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        help=(
            "wait for the Receptacle terminal status in seconds "
            "(--odysync, 0 = do not wait)"
        ),
    )
    parser.add_argument(
        "--wait-published",
        type=float,
        default=0.0,
        help="wait for the IAPI 'published' status in seconds (--odysync, 0 = no wait)",
    )
    parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    parser.add_argument(
        "--remote-id", help="existing TUS remote_id to resume (--odysync)"
    )
    parser.add_argument(
        "--state-file",
        help=(
            "restart state; publish mode persists upload/query/result evidence, "
            "odysync defaults to <zip>.upload.json"
        ),
    )
    parser.add_argument(
        "--resume-query-id",
        default="",
        help=(
            "publish mode: poll an existing stream_create query without "
            "uploading the video again"
        ),
    )
    parser.add_argument(
        "--force-new-upload",
        action="store_true",
        help=(
            "publish mode: ignore persisted publication state and explicitly "
            "create a new remote upload"
        ),
    )
    parser.add_argument(
        "--no-state", action="store_true", help="do not write a state file"
    )
    parser.add_argument(
        "--no-recreate",
        action="store_true",
        help="fail when the upload to resume no longer exists",
    )
    parser.add_argument(
        "--package-only",
        action="store_true",
        help="only build and validate the ZIP (--odysync)",
    )
    parser.add_argument(
        "--check-server",
        action="store_true",
        help="check the OPTIONS/capabilities of the OdyseeSync TUS server",
    )
    parser.add_argument(
        "--list-channels",
        action="store_true",
        help="list the channels of the Odysee account (or IAPI channels with --odysync)",
    )
    parser.add_argument("--json", action="store_true", help="JSON output on stdout")
    parser.add_argument("--verbose", action="store_true")
    return parser


# ---------------------------------------------------------------------------
# Publish mode
# ---------------------------------------------------------------------------


def run_publish_mode(args: argparse.Namespace, runtime: RuntimeConfig) -> int:
    """Default mode: email/password login and claim publication."""
    if args.zip:
        raise OdyseeUploaderError(
            "--zip requires --odysync (publish mode sends a raw video)"
        )
    if args.resume_query_id and args.force_new_upload:
        raise OdyseeUploaderError(
            "--resume-query-id and --force-new-upload are mutually exclusive"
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
                "no video: pass a path as an argument, use --video, "
                "or use --metadata"
            )
        if len(raw_files) > 1:
            raise OdyseeUploaderError(
                "publish mode accepts only one video at a time "
                "(use --odysync to package several files)"
            )
        path = Path(raw_files[0]).expanduser().resolve()
        if not path.is_file():
            raise OdyseeUploaderError("video not found: %s" % path)
        if path.suffix.lower() != ".mp4":
            raise OdyseeUploaderError(
                "the video must be in .mp4 format (received file: %s). "
                "Use odysee_prepare_upload.py to convert it."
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
        "Odysee account: %s (id=%s%s)"
        % (
            display_email,
            user.get("id", "?"),
            ", cached session" if session.cached else "",
        )
    )

    if user.get("has_verified_email") is False and not args.skip_email_check:
        raise AuthenticationError(
            "the Odysee account email is not verified: publishing and channel "
            "listing require a verified email. Verify the email on odysee.com, "
            "then try again."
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
            print("Account channels (oldest first):")
            for index, channel in enumerate(directory.ordered(), 1):
                marker = "  <- main" if index == 1 else ""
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
        raise OdyseeUploaderError("video not found")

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
        legacy_claim_name=args.legacy_claim_name,
        timeout=args.timeout,
        upload_timeout=args.upload_timeout,
        publish_timeout=args.publish_timeout,
        publish_interval=args.publish_interval,
        publish_chunk_size_mb=args.publish_chunk_size,
        state_file=(
            Path(args.state_file).expanduser().resolve()
            if args.state_file
            else None
        ),
        resume_query_id=args.resume_query_id,
        force_new_upload=args.force_new_upload,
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
        print("Simulation complete: no upload was performed.")
        print("  Video      : %s" % result["video"])
        print(
            "  Channel    : %s | %s | claim=%s"
            % (
                result["channel"]["name"],
                result["channel"]["title"] or "(untitled)",
                result["channel"]["claim_id"],
            )
        )
        print("  Claim      : %s" % result["claim_name"])
        print("  Title      : %s" % result["title"])
        return 0

    print("Publication complete.")
    print("  Video      : %s" % result["video"])
    print(
        "  Channel    : %s | %s | claim=%s"
        % (
            result["channel"]["name"],
            result["channel"]["title"] or "(untitled)",
            result["channel"]["claim_id"],
        )
    )
    print("  Claim      : %s" % result["claim_name"])
    print("  Title      : %s" % result["title"])
    print("  Claim ID   : %s" % (result.get("claim_id") or "not returned"))
    print("  LBRY URL   : %s" % (result.get("permanent_url") or "not returned"))
    print("  Web URL    : %s" % (result.get("web_url") or "not returned"))
    print("  query_id   : %s" % result.get("query_id", "?"))
    print("  TUS upload : %s" % result.get("upload_url", "?"))
    print()
    print(
        "Claim propagation may take a few minutes. "
        "Check the web URL before considering the publication visible."
    )
    return 0


# ---------------------------------------------------------------------------
# OdyseeSync mode
# ---------------------------------------------------------------------------


def run_odysync_mode(
    args: argparse.Namespace,
    runtime: RuntimeConfig,
) -> int:
    """Historical mode: ZIP, Receptacle, IAPI."""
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
            print("TUS server : %s" % result["tus_server"])
            print("Extensions : %s" % ", ".join(result["extensions"]))
            print("Max size   : %s" % (result["max_size_human"] or "unknown"))
        return 0

    if args.package_only:
        result = service.package_only()
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print("Package  : %s" % result["zip"])
            print(
                "Size     : %s (%d bytes)"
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
    print("TUS upload complete.")
    print("  Package     : %s" % result["zip"])
    print(
        "  Size        : %s (%d bytes)"
        % (format_bytes(result["size"]), result["size"])
    )
    print("  SHA-256     : %s" % result["checksum_sha256"])
    print("  remote_id   : %s" % result["remote_id"])
    print("  TUS URL     : %s" % result["upload_url"])
    print(
        "  Receptacle  : %s"
        % (result.get("receptacle_status") or "not checked")
    )
    print("  IAPI        : %s" % (result.get("iapi_status") or "not checked"))
    print()
    print(
        "Reminder: this script does not create a claim. remote_id is not "
        "a claim ID; publication is performed by the OdySync backend."
    )
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(
    argv: Sequence[str] | None = None,
    project_dir: Path | None = None,
) -> int:
    """Run the requested mode and return a Unix exit code."""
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
        print("Authentication error: %s" % exc, file=sys.stderr)
        return 2
    except OdyseeUploaderError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    except (OSError, http.client.HTTPException) as exc:
        print("Network error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


__all__ = ["build_parser", "main", "run_odysync_mode", "run_publish_mode"]
