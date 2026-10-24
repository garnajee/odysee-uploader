"""Publish a real video claim on Odysee.

The flow mirrors the Odysee frontend:

1. ``POST /api/v1/asynqueries/uploads/`` to obtain a TUS token;
2. create a TUS upload and send the MP4 in chunks;
3. ``stream_create`` through the asynqueries API;
4. poll the query until the final ``claim_id``.

The module converts no video and guesses no metadata: it consumes the JSON
produced by :mod:`odysee_uploader.preparation`.
"""

from __future__ import annotations

import json
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .api import json_payload, jsonrpc_error_message
from .channels import Channel
from .console import info, warn
from .constants import (
    DEFAULT_BID,
    DEFAULT_HTTP_TIMEOUT,
    DEFAULT_PUBLISH_API,
    DEFAULT_PUBLISH_CHUNK_SIZE,
    DEFAULT_PUBLISH_INTERVAL,
    DEFAULT_PUBLISH_TIMEOUT,
    DEFAULT_UPLOAD_TIMEOUT,
)
from .errors import (
    AuthenticationError,
    HttpError,
    OdyseeUploaderError,
)
from .http import HttpClient
from .metadata import (
    BidNormalizer,
    ClaimName,
    LicenseMapper,
    TagList,
    metadata_languages,
)
from .progress import ProgressPrinter
from .thumbnail_upload import ThumbnailUploader
from .tus import TusClient, TusUploader
from .util import format_bytes, guess_mime_type


# ---------------------------------------------------------------------------
# Preparation metadata
# ---------------------------------------------------------------------------


class PublishMetadataLoader:
    """Load the JSON produced by ``odysee_prepare_upload.py``."""

    @staticmethod
    def load(path_value: str) -> dict[str, Any]:
        path = Path(path_value).expanduser().resolve()
        if not path.is_file():
            raise OdyseeUploaderError("metadata file not found: %s" % path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise OdyseeUploaderError(
                "cannot read %s: %s" % (path, exc)
            ) from exc
        except json.JSONDecodeError as exc:
            raise OdyseeUploaderError(
                "invalid metadata JSON (%s): %s" % (path, exc)
            ) from exc
        if not isinstance(data, dict):
            raise OdyseeUploaderError(
                "invalid metadata: the JSON root must be an object"
            )

        # Relative paths are resolved against the JSON file.
        for key in ("video", "source", "thumbnail_path"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                candidate = Path(value).expanduser()
                if not candidate.is_absolute():
                    candidate = path.parent / candidate
                data[key] = str(candidate.resolve())
        data["_metadata_file"] = str(path)
        return data


# ---------------------------------------------------------------------------
# asynqueries API
# ---------------------------------------------------------------------------


class PublishApi:
    """Client for the Odysee ``uploads`` and ``stream_create`` endpoints."""

    def __init__(
        self,
        publish_api: str = DEFAULT_PUBLISH_API,
        http_client: HttpClient | None = None,
        user_agent: str = "",
        timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> None:
        self.publish_api = publish_api.rstrip("/")
        self.http = http_client or HttpClient(timeout=timeout)
        self.user_agent = user_agent
        self.timeout = timeout

    def _headers(self, auth_token: str, content_type: str = "application/json") -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": content_type,
            "X-Lbry-Auth-Token": auth_token,
            "Connection": "close",
        }
        if self.user_agent:
            headers["User-Agent"] = self.user_agent
        return headers

    def request_upload_token(self, auth_token: str) -> dict[str, str]:
        """Obtain a dedicated upload token and TUS URL."""
        url = self.publish_api + "/uploads/"
        headers = self._headers(auth_token)
        headers["Content-Length"] = "0"

        response = self.http.request(
            "POST", url, headers=headers, body=b"", timeout=self.timeout
        )
        if response.status in (401, 403):
            raise AuthenticationError(
                "upload token creation denied (HTTP %d): %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                )
            )

        payload = json_payload(response, "asynqueries/uploads")
        status = str(payload.get("status") or "")
        if status == "auth_error":
            raise AuthenticationError(
                "upload token creation denied: %s"
                % (payload.get("error") or "authentication denied")
            )
        if response.status not in (200, 201):
            raise HttpError(
                "upload token creation failed (HTTP %d): %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                ),
                response.status,
                response.body,
                response.headers,
            )
        if status != "upload_token_created":
            raise OdyseeUploaderError(
                "unexpected upload token response: %s"
                % (payload.get("error") or status or payload)
            )

        data = payload.get("payload")
        if not isinstance(data, dict):
            raise OdyseeUploaderError("missing upload token payload")
        token = str(data.get("token") or "")
        location = str(data.get("location") or "")
        if not token or not location:
            raise OdyseeUploaderError("missing upload token or location")
        return {"token": token, "location": location}

    def create_query(self, auth_token: str, params: dict[str, Any]) -> str:
        """Start ``stream_create`` and return the tracking ``query_id``."""
        url = self.publish_api + "/"
        request_body = {
            "jsonrpc": "2.0",
            "method": "stream_create",
            "params": params,
            "id": int(time.time() * 1000),
        }
        body = json.dumps(request_body).encode("utf-8")
        headers = self._headers(auth_token)

        response = self.http.request(
            "POST", url, headers=headers, body=body, timeout=self.timeout
        )
        if response.status in (401, 403):
            raise AuthenticationError(
                "publish creation denied (HTTP %d): %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                )
            )

        payload = json_payload(response, "asynqueries")
        if payload.get("status") == "auth_error":
            raise AuthenticationError(
                "publish creation denied: %s"
                % (payload.get("error") or "authentication denied")
            )
        if response.status not in (200, 201):
            raise HttpError(
                "publish creation failed (HTTP %d): %s"
                % (
                    response.status,
                    response.body.decode("utf-8", "replace")[:500],
                ),
                response.status,
                response.body,
                response.headers,
            )
        if str(payload.get("status") or "") != "query_created":
            raise OdyseeUploaderError(
                "unexpected publish creation response: %s"
                % (payload.get("error") or payload.get("status") or payload)
            )

        data = payload.get("payload")
        if not isinstance(data, dict):
            raise OdyseeUploaderError("missing publish creation payload")
        query_id = str(data.get("query_id") or "")
        if not query_id:
            raise OdyseeUploaderError("missing query_id in publish response")
        return query_id

    def get_query(
        self, auth_token: str, query_id: str, timeout: float | None = None
    ) -> tuple[str, Any]:
        """Return a normalized status and the associated data."""
        url = self.publish_api + "/" + urllib.parse.quote(query_id, safe="")
        headers = {
            "Accept": "application/json",
            "X-Lbry-Auth-Token": auth_token,
            "Connection": "close",
        }
        if self.user_agent:
            headers["User-Agent"] = self.user_agent

        response = self.http.request(
            "GET", url, headers=headers, timeout=self.timeout if timeout is None else timeout
        )
        if response.status in (202, 204):
            return "pending", None
        if response.status in (401, 403):
            raise AuthenticationError(
                "publish tracking denied (HTTP %d)" % response.status
            )
        if response.status == 404:
            return "not_found", None
        if response.status == 409:
            try:
                payload = json_payload(response, "asynqueries/%s" % query_id)
            except OdyseeUploaderError:
                payload = {}
            return "failed", jsonrpc_error_message(payload) or response.body.decode(
                "utf-8", "replace"
            )[:500]
        if response.status == 429 or response.status >= 500:
            return "retry", "HTTP %d" % response.status
        if response.status != 200:
            return "error", "HTTP %d: %s" % (
                response.status,
                response.body.decode("utf-8", "replace")[:500],
            )

        payload = json_payload(response, "asynqueries/%s" % query_id)
        if payload.get("error"):
            return "failed", jsonrpc_error_message(payload)
        return "success", payload.get("result")

    def poll(
        self,
        auth_token: str,
        query_id: str,
        timeout: float = DEFAULT_PUBLISH_TIMEOUT,
        interval: float = DEFAULT_PUBLISH_INTERVAL,
        http_timeout: float = DEFAULT_HTTP_TIMEOUT,
    ) -> Any:
        """Wait for the terminal ``stream_create`` result."""
        deadline = time.time() + timeout
        last_status = ""
        while True:
            status, data = self.get_query(auth_token, query_id, timeout=http_timeout)
            if status == "success":
                return data
            if status in ("failed", "error"):
                raise OdyseeUploaderError("publish failed: %s" % data)
            if status != last_status:
                info("  Publish: %s" % status)
                last_status = status
            if time.time() >= deadline:
                raise OdyseeUploaderError(
                    "publish timeout (%.0fs), query_id=%s"
                    % (timeout, query_id)
                )
            time.sleep(max(0.5, interval))


# ---------------------------------------------------------------------------
# Result extraction
# ---------------------------------------------------------------------------


def lbry_url_to_web_url(value: str) -> str:
    """Convert an ``lbry://`` URL into an Odysee web URL."""
    if not value:
        return ""
    if value.startswith("lbry://"):
        return "https://odysee.com/" + value[len("lbry://"):].replace("#", ":")
    if value.startswith("http://") or value.startswith("https://"):
        return value
    return ""


class PublishOutputExtractor:
    """Normalize the various response shapes returned by ``stream_create``."""

    @staticmethod
    def extract(
        result: Any,
        params: dict[str, Any],
        channel: Channel | None = None,
    ) -> dict[str, Any]:
        output: dict[str, Any] = {}
        if isinstance(result, dict):
            outputs = result.get("outputs")
            if isinstance(outputs, list) and outputs and isinstance(outputs[0], dict):
                output = outputs[0]
            elif result.get("claim_id") or result.get("permanent_url"):
                output = result
        elif isinstance(result, list) and result and isinstance(result[0], dict):
            output = result[0]

        claim_id = str(output.get("claim_id") or output.get("claimId") or "")
        name = str(output.get("name") or params.get("name") or "")
        permanent_url = str(
            output.get("permanent_url") or output.get("permanentUrl") or ""
        )
        value = output.get("value") if isinstance(output.get("value"), dict) else {}
        title = str(value.get("title") or params.get("title") or "")
        txid = str(output.get("txid") or "")

        # The SDK does not always return permanent_url, and sometimes returns
        # it without the signing channel. Prefer the canonical channel URL
        # whenever the selected channel is known.
        if claim_id and name:
            if channel is not None and channel.name and channel.claim_id:
                channel_prefix = "lbry://%s#%s/" % (
                    channel.name,
                    channel.claim_id,
                )
                if not permanent_url.startswith(channel_prefix):
                    permanent_url = "%s%s#%s" % (
                        channel_prefix,
                        name,
                        claim_id,
                    )
            elif not permanent_url:
                permanent_url = "lbry://%s#%s" % (name, claim_id)

        return {
            "claim_id": claim_id,
            "name": name,
            "title": title,
            "permanent_url": permanent_url,
            "web_url": lbry_url_to_web_url(permanent_url),
            "txid": txid,
        }


# ---------------------------------------------------------------------------
# Publishing
# ---------------------------------------------------------------------------


@dataclass
class PublishOptions:
    """Overrides and settings for publish mode."""

    name: str | None = None
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    languages: list[str] | None = None
    bid: str | None = None
    license: str | None = None
    release_time: int = 0
    thumbnail_url: str = ""
    thumbnail_file: str | None = None
    dry_run: bool = False
    legacy_claim_name: bool = False
    timeout: float = DEFAULT_HTTP_TIMEOUT
    upload_timeout: float = DEFAULT_UPLOAD_TIMEOUT
    publish_timeout: float = DEFAULT_PUBLISH_TIMEOUT
    publish_interval: float = DEFAULT_PUBLISH_INTERVAL
    publish_chunk_size_mb: int = DEFAULT_PUBLISH_CHUNK_SIZE // (1024 * 1024)


class VideoPublisher:
    """Upload an MP4 and publish the corresponding claim."""

    def __init__(
        self,
        api: PublishApi,
        http_client: HttpClient,
        thumbnail_uploader: ThumbnailUploader,
        user_agent: str,
    ) -> None:
        self.api = api
        self.http = http_client
        self.thumbnail_uploader = thumbnail_uploader
        self.user_agent = user_agent

    def publish(
        self,
        path: Path,
        channel: Channel,
        auth_token: str,
        metadata: dict[str, Any] | None,
        options: PublishOptions,
        upload_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        metadata = metadata or {}
        upload_config = upload_config or {}

        if path.suffix.lower() != ".mp4":
            raise OdyseeUploaderError(
                "the video must be in .mp4 format (received: %s). "
                "Use odysee_prepare_upload.py to convert it." % path.name
            )
        size = path.stat().st_size
        if size <= 0:
            raise OdyseeUploaderError("empty video file: %s" % path)

        title = (options.title or metadata.get("title") or "").strip() or path.stem
        if options.legacy_claim_name:
            # Historical OdyseeSync-compatible behavior: the source file name
            # is the claim name, preserving case, dots, and length.
            name = ClaimName.legacy(options.name or path.stem)
        else:
            name = (
                (options.name or metadata.get("name") or "").strip()
                or ClaimName.normalize(title)
            )
            ClaimName.validate(name)

        if options.description is not None:
            description = options.description
        else:
            description = str(metadata.get("description") or "")

        tags = self._resolve_tags(metadata, options, upload_config)
        languages = self._resolve_languages(metadata, options, upload_config)
        bid = self._resolve_bid(metadata, options, upload_config)
        license_value = self._resolve_license(metadata, options, upload_config)

        release_time = int(options.release_time or time.time())
        channel_id = channel.claim_id
        if not channel_id:
            raise OdyseeUploaderError("the selected channel has no claim_id")

        thumbnail_url = (
            options.thumbnail_url or metadata.get("thumbnail_url") or ""
        ).strip()
        thumbnail_path = (
            options.thumbnail_file or metadata.get("thumbnail_path") or ""
        ).strip()
        if thumbnail_path:
            thumbnail_path = str(Path(thumbnail_path).expanduser().resolve())

        info("  Video      : %s" % path)
        info("  Size       : %s (%d bytes)" % (format_bytes(size), size))
        info(
            "  Channel    : %s | %s | claim=%s"
            % (channel.name, channel.title or "(untitled)", channel_id)
        )
        info("  Claim      : %s" % name)
        info("  Title      : %s" % title)
        if thumbnail_path and not thumbnail_url:
            info("  Thumbnail  : %s (to upload)" % thumbnail_path)
        elif thumbnail_url:
            info("  Thumbnail  : %s" % thumbnail_url)

        base_result: dict[str, Any] = {
            "video": str(path),
            "source": str(metadata.get("source") or ""),
            "size": size,
            "channel": {
                "name": channel.name,
                "title": channel.title,
                "claim_id": channel_id,
            },
            "claim_name": name,
            "title": title,
            "description": description,
            "tags": tags,
            "languages": languages,
            "bid": bid,
            "license": license_value,
            "thumbnail_url": thumbnail_url,
            "thumbnail_path": thumbnail_path,
            "profile": str(metadata.get("profile") or ""),
            "metadata_file": str(metadata.get("_metadata_file") or ""),
        }

        if options.dry_run:
            base_result["dry_run"] = True
            return base_result

        if thumbnail_path and not thumbnail_url:
            thumbnail_url = self.thumbnail_uploader.upload(Path(thumbnail_path))
            base_result["thumbnail_url"] = thumbnail_url
            info("  Thumbnail  : %s" % thumbnail_url)

        token_info = self.api.request_upload_token(auth_token)
        upload_token = token_info["token"]
        location = token_info["location"]
        info("  TUS upload : %s" % location)

        client = TusClient(
            location,
            token=upload_token,
            user_agent=self.user_agent,
            timeout=options.upload_timeout,
            http_client=self.http,
        )
        _, max_size = client.check_server()
        if max_size is not None and size > max_size:
            raise OdyseeUploaderError(
                "video size %s exceeds the TUS limit of %s"
                % (format_bytes(size), format_bytes(max_size))
            )

        tus_metadata = {
            "filename": path.name,
            "filetype": guess_mime_type(path),
        }
        upload_url = client.create(size, tus_metadata)
        info("  Upload created: %s" % upload_url)

        printer = ProgressPrinter(size, "upload")
        try:
            chunk_size = max(1, options.publish_chunk_size_mb) * 1024 * 1024
            if chunk_size < 5 * 1024 * 1024:
                warn(
                    "TUS chunks < 5 MiB: Odysee S3 storage may reject "
                    "intermediate parts that are too small"
                )
            TusUploader(client).upload(
                upload_url,
                path,
                size,
                "",
                chunk_size,
                progress=printer,
            )
        finally:
            printer.close()

        params: dict[str, Any] = {
            "name": name,
            "title": title,
            "description": description,
            "locations": [],
            "bid": bid,
            "languages": languages,
            "tags": tags,
            "release_time": release_time,
            "blocking": True,
            "preview": False,
            "license": license_value,
            "channel_id": channel_id,
            "allow_duplicate_name": True,
            "file_path": upload_url.rstrip("/"),
        }
        if thumbnail_url:
            params["thumbnail_url"] = thumbnail_url

        query_id = self.api.create_query(auth_token, params)
        info("  Publish started: query_id=%s" % query_id)
        result = self.api.poll(
            auth_token,
            query_id,
            timeout=options.publish_timeout,
            interval=options.publish_interval,
            http_timeout=options.timeout,
        )

        output = PublishOutputExtractor.extract(result, params, channel)
        final_result = dict(base_result)
        final_result.update(output)
        final_result.update(
            {
                "channel": {
                    "name": channel.name,
                    "title": channel.title,
                    "claim_id": channel_id,
                },
                "claim_name": name,
                "title": title,
                "query_id": query_id,
                "upload_url": upload_url,
                "file_path": upload_url.rstrip("/"),
                "raw_result": result,
            }
        )
        return final_result

    # -- value resolution ---------------------------------------------------

    @staticmethod
    def _resolve_tags(
        metadata: dict[str, Any],
        options: PublishOptions,
        upload_config: dict[str, Any],
    ) -> list[str]:
        if options.tags is not None:
            return TagList.parse(options.tags)
        if metadata.get("tags") is not None:
            return TagList.parse(metadata.get("tags"))
        return TagList.parse(upload_config.get("tags"))

    @staticmethod
    def _resolve_languages(
        metadata: dict[str, Any],
        options: PublishOptions,
        upload_config: dict[str, Any],
    ) -> list[str]:
        if options.languages:
            languages = [
                str(item).strip() for item in options.languages if str(item).strip()
            ]
        else:
            languages = metadata_languages(metadata)
            if not languages:
                configured = upload_config.get("language")
                if isinstance(configured, list):
                    languages = [
                        str(item).strip()
                        for item in configured
                        if str(item).strip()
                    ]
                elif configured:
                    languages = [str(configured).strip()]
        return languages or ["en"]

    @staticmethod
    def _resolve_bid(
        metadata: dict[str, Any],
        options: PublishOptions,
        upload_config: dict[str, Any],
    ) -> str:
        if options.bid is not None:
            raw_bid = options.bid
        elif metadata.get("bid") is not None:
            raw_bid = metadata.get("bid")
        else:
            raw_bid = upload_config.get("deposit", DEFAULT_BID)
        return BidNormalizer.normalize(str(raw_bid), "bid")

    @staticmethod
    def _resolve_license(
        metadata: dict[str, Any],
        options: PublishOptions,
        upload_config: dict[str, Any],
    ) -> str:
        if options.license is not None:
            return options.license
        if metadata.get("license"):
            return str(metadata.get("license"))
        return LicenseMapper.map(upload_config.get("license_type"))


__all__ = [
    "PublishApi",
    "PublishMetadataLoader",
    "PublishOptions",
    "PublishOutputExtractor",
    "VideoPublisher",
    "lbry_url_to_web_url",
]
