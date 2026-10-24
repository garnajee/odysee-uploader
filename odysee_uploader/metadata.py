"""Build metadata for an Odysee claim.

This module touches neither the network nor ffmpeg. It converts:

- a file name and a ``config.toml`` profile into a human-readable title;
- the profile description and the ``[common]`` template into a final description;
- configuration values into license, bid, tags, and claim name;
- the thumbnail path into an absolute, verified path.

The result is an :class:`UploadMetadata` object, serialized to JSON by
:mod:`odysee_uploader.preparation`.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .config import ProfileRegistry, RuntimeConfig
from .console import warn
from .constants import (
    DEFAULT_BID,
    DEFAULT_LICENSE,
    DEFAULT_VIDEO_LANGUAGE,
)
from .errors import ConfigurationError, MetadataError
from .util import utc_now_iso

# ---------------------------------------------------------------------------
# Title
# ---------------------------------------------------------------------------


class TitleFormatter:
    """Reproduce the title logic of the old ``odysee-uploader``.

    Three formats are recognized in addition to the CPVA case:

    - ``<identifier><title>.SxxExx.dd.mm.yyyy``;
    - ``<identifier>SxxExx.dd.mm.yyyy``;
    - any other name, cleaned up and formatted.
    """

    _CPVA_DATE = re.compile(r"(\d{2}[-.]\d{2}[-.]\d{4})")

    def __init__(self, default_channel: str = "") -> None:
        self.default_channel = default_channel

    def _channel_suffix(self, profile: dict[str, Any]) -> str:
        value = (
            profile.get("title_channel")
            or profile.get("channel")
            or self.default_channel
        )
        return str(value or "").strip()

    @staticmethod
    def _append_channel_suffix(title: str, suffix: str) -> str:
        return "%s | %s" % (title, suffix) if suffix else title

    def format(self, base_name: str, profile_key: str, profile: dict[str, Any]) -> str:
        pretty_name = str(profile.get("pretty_name") or profile_key.title() or "Video")
        channel_suffix = self._channel_suffix(profile)

        if profile_key.lower() == "cpva":
            match = self._CPVA_DATE.search(base_name)
            if match:
                date_str = re.sub(r"[-.]", "/", match.group(1))
                return self._append_channel_suffix(
                    "%s | %s" % (pretty_name, date_str), channel_suffix
                )

        identifier = str(profile.get("identifier") or "").strip()
        if not identifier:
            fallback = re.sub(r"[-._]+", " ", base_name).strip().title()
            return self._append_channel_suffix(fallback, channel_suffix)

        escaped = re.escape(identifier)
        pattern_with_title = re.compile(
            r"^"
            + escaped
            + r"(?P<title>.+?)\.(?P<season_episode>S\d+E\d+)\.(?P<date>\d{2}\.\d{2}\.\d{4})$",
            re.IGNORECASE,
        )
        match = pattern_with_title.match(base_name)
        if match:
            data = match.groupdict()
            episode_title = data["title"].replace(".", " ").title()
            season_episode = data["season_episode"].upper()
            formatted_date = data["date"].replace(".", "/")
            return self._append_channel_suffix(
                "%s %s %s | %s"
                % (pretty_name, episode_title, season_episode, formatted_date),
                channel_suffix,
            )

        pattern_without_title = re.compile(
            r"^"
            + escaped
            + r"(?P<season_episode>S\d+E\d+)\.(?P<date>\d{2}\.\d{2}\.\d{4})$",
            re.IGNORECASE,
        )
        match = pattern_without_title.match(base_name)
        if match:
            data = match.groupdict()
            season_episode = data["season_episode"].upper()
            formatted_date = data["date"].replace(".", "/")
            return self._append_channel_suffix(
                "%s %s | %s" % (pretty_name, season_episode, formatted_date),
                channel_suffix,
            )

        warn("unknown name format for %r, using the default title" % base_name)
        fallback = re.sub(r"[-._]+", " ", base_name).strip().title()
        return self._append_channel_suffix(fallback, channel_suffix)


# ---------------------------------------------------------------------------
# Description
# ---------------------------------------------------------------------------


class DescriptionRenderer:
    """Replace the ``{name}`` variables in a description template."""

    _TOKEN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

    def __init__(self, template: str, common: dict[str, Any] | None = None) -> None:
        self.template = template or "{content}"
        self.common = common or {}

    def render(self, content: str) -> str:
        mapping = {str(key): str(value) for key, value in self.common.items()}
        mapping["content"] = content
        missing: list[str] = []

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in mapping:
                return mapping[key]
            missing.append(key)
            return match.group(0)

        rendered = self._TOKEN.sub(replace, self.template)
        if missing:
            warn("variables missing from [common]: %s" % ", ".join(sorted(set(missing))))
        return rendered.strip()


# ---------------------------------------------------------------------------
# Claim names
# ---------------------------------------------------------------------------


class ClaimName:
    """Normalize and validate an Odysee claim name (1 to 40 characters)."""

    PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
    LEGACY_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")

    @classmethod
    def normalize(cls, value: str) -> str:
        """Turn free-form text into a stable claim slug."""
        text = unicodedata.normalize("NFKD", value or "")
        text = text.encode("ascii", "ignore").decode("ascii").lower()
        text = re.sub(r"[^a-z0-9]+", "-", text)
        text = re.sub(r"-{2,}", "-", text).strip("-")
        name = text[:40].strip("-") or "video"
        if text and len(text) > 40:
            warn("claim name truncated to 40 characters: %s" % name)
        return name

    @classmethod
    def validate(cls, name: str) -> str:
        if not cls.PATTERN.fullmatch(name or ""):
            raise MetadataError(
                "invalid claim name %r: use 1 to 40 lowercase characters "
                "(a-z, 0-9, hyphens), without a leading hyphen" % name
            )
        return name

    @classmethod
    def legacy(cls, value: str) -> str:
        """Preserve a historical file-name claim name verbatim.

        Older OdyseeSync/Playwright uploads used the source file name as the
        claim name, keeping its case, dots, and full length. Odysee accepted
        these names. This compatibility path preserves them for existing
        archives while falling back to :meth:`normalize` for values that
        contain characters outside the observed legacy set.
        """
        name = (value or "").strip()
        if cls.LEGACY_PATTERN.fullmatch(name):
            return name
        warn(
            "legacy claim name %r contains unsupported characters; "
            "falling back to a normalized name" % name
        )
        return cls.normalize(name)


# ---------------------------------------------------------------------------
# Licenses, bids, and tags
# ---------------------------------------------------------------------------


class LicenseMapper:
    """Convert common ``config.toml`` values into an Odysee license."""

    _MAPPING = {
        "creativecommons": "Creative Commons Attribution 4.0 International",
        "ccby": "Creative Commons Attribution 4.0 International",
        "ccby40": "Creative Commons Attribution 4.0 International",
        "creativecommonsattribution40": "Creative Commons Attribution 4.0 International",
        "creativecommonssharealike": "Creative Commons Attribution-ShareAlike 4.0 International",
        "ccbysa": "Creative Commons Attribution-ShareAlike 4.0 International",
        "creativecommonsnoderivatives": "Creative Commons Attribution-NoDerivatives 4.0 International",
        "creativecommonsnoncommercial": "Creative Commons Attribution-NonCommercial 4.0 International",
        "publicdomain": "Public Domain",
        "none": "None",
        "copyright": "Copyrighted",
        "copyrighted": "Copyrighted",
    }

    @classmethod
    def map(cls, value: Any) -> str:
        raw = str(value or "").strip()
        if not raw:
            return DEFAULT_LICENSE
        key = re.sub(r"[^a-z0-9]+", "", raw.lower())
        return cls._MAPPING.get(key, raw)


class BidNormalizer:
    """Validate a bid and format it with 8 decimal places."""

    @staticmethod
    def normalize(value: Any, label: str = "bid") -> str:
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise MetadataError("invalid %s: %r" % (label, value)) from exc
        if amount <= 0:
            raise MetadataError("the %s must be strictly positive" % label)
        try:
            return format(amount.quantize(Decimal("0.00000001")), "f")
        except InvalidOperation as exc:
            raise MetadataError("invalid %s: %r" % (label, value)) from exc


class TagList:
    """Parse and merge tags without duplicates, preserving order."""

    @staticmethod
    def parse(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            items = list(value)
        elif isinstance(value, str):
            items = [value]
        else:
            return []

        tags: list[str] = []
        for item in items:
            for tag in str(item).split(","):
                tag = tag.strip()
                if tag and tag not in tags:
                    tags.append(tag)
        return tags

    @classmethod
    def merge(cls, *values: Any) -> list[str]:
        merged: list[str] = []
        for value in values:
            for tag in cls.parse(value):
                if tag not in merged:
                    merged.append(tag)
        return merged


def metadata_languages(metadata: dict[str, Any]) -> list[str]:
    """Extract the language list from a preparation JSON file."""
    raw = metadata.get("languages")
    if isinstance(raw, list):
        languages = [str(item).strip() for item in raw if str(item).strip()]
        if languages:
            return languages
    language = str(metadata.get("language") or "").strip()
    return [language] if language else []


# ---------------------------------------------------------------------------
# Local thumbnail
# ---------------------------------------------------------------------------


class LocalThumbnailResolver:
    """Resolve a local thumbnail path from ``[files]``."""

    def __init__(
        self,
        files_config: dict[str, Any] | None = None,
        config_dir: Path | None = None,
    ) -> None:
        self.files_config = files_config or {}
        self.config_dir = config_dir

    def resolve(self, raw_value: Any) -> str:
        raw = str(raw_value or "").strip()
        if not raw:
            return ""

        path = Path(raw).expanduser()
        if path.is_absolute():
            candidates = [path]
        else:
            candidates = []
            if self.config_dir is not None:
                root_value = str(self.files_config.get("thumbnail_path") or "").strip()
                if root_value:
                    root = Path(root_value).expanduser()
                    if not root.is_absolute():
                        root = self.config_dir / root
                    candidates.append(root / raw)
                candidates.append(self.config_dir / raw)
            candidates.append(Path.cwd() / raw)

        for candidate in candidates:
            if candidate.is_file():
                return str(candidate.resolve())

        warn(
            "thumbnail not found: %s (tested paths: %s)"
            % (raw, ", ".join(str(item) for item in candidates))
        )
        return ""


# ---------------------------------------------------------------------------
# Preparation metadata
# ---------------------------------------------------------------------------


@dataclass
class MetadataOverrides:
    """Metadata overrides supplied on the command line."""

    profile: str | None = None
    require_profile: bool = False
    title: str | None = None
    name: str | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)
    channel: str | None = None
    thumbnail: str | None = None
    language: str | None = None
    license: str | None = None
    bid: str | None = None


@dataclass
class UploadMetadata:
    """Contents of the ``<video>.upload.json`` file."""

    schema: int
    generated_at: str
    source: str
    video: str
    profile: str
    title: str
    name: str
    description: str
    tags: list[str]
    channel: str
    channel_url: str
    language: str
    languages: list[str]
    license: str
    license_notice: str
    bid: str
    thumbnail_path: str
    thumbnail_url: str
    video_action: str
    container: str
    video_codec: str
    audio_codec: str
    pix_fmt: str
    width: int | None
    height: int | None
    duration: str
    config: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize in the stable order expected by publish mode."""
        return {
            "schema": self.schema,
            "generated_at": self.generated_at,
            "source": self.source,
            "video": self.video,
            "profile": self.profile,
            "title": self.title,
            "name": self.name,
            "description": self.description,
            "tags": list(self.tags),
            "channel": self.channel,
            "channel_url": self.channel_url,
            "language": self.language,
            "languages": list(self.languages),
            "license": self.license,
            "license_notice": self.license_notice,
            "bid": self.bid,
            "thumbnail_path": self.thumbnail_path,
            "thumbnail_url": self.thumbnail_url,
            "video_action": self.video_action,
            "container": self.container,
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
            "pix_fmt": self.pix_fmt,
            "width": self.width,
            "height": self.height,
            "duration": self.duration,
            "config": self.config,
        }


class UploadMetadataBuilder:
    """Assemble metadata from the source file and the profile."""

    def __init__(
        self,
        config: RuntimeConfig,
        overrides: MetadataOverrides | None = None,
    ) -> None:
        self.config = config
        self.overrides = overrides or MetadataOverrides()

    def build(
        self,
        source: Path,
        video: Path,
        action: str,
        probe: dict[str, Any],
    ) -> UploadMetadata:
        upload_config = self.config.section("upload")
        files_config = self.config.section("files")
        common_config = self.config.section("common")
        overrides = self.overrides

        registry = ProfileRegistry.from_config(self.config.data)
        match = registry.find(source.stem, overrides.profile)
        if not match.matched:
            if overrides.require_profile:
                raise ConfigurationError(
                    "no profile matches %r. Available identifiers: %s"
                    % (source.name, registry.available_identifiers())
                )
            warn("no profile for %r: generic preparation" % source.name)

        profile_key = match.key
        profile = match.data
        default_channel = str(
            profile.get("channel") or upload_config.get("channel") or ""
        ).strip()

        title = (overrides.title or "").strip()
        if not title:
            title = TitleFormatter(default_channel).format(
                source.stem, profile_key, profile
            )

        claim_name = (overrides.name or "").strip() or ClaimName.normalize(source.stem)
        ClaimName.validate(claim_name)

        raw_content = str(profile.get("description") or "").strip()
        description_template = str(
            common_config.get("description_template") or "{content}"
        )
        description = (
            overrides.description if overrides.description is not None else ""
        ).strip()
        if not description:
            description = DescriptionRenderer(
                description_template, common_config
            ).render(raw_content)

        tags = TagList.merge(
            TagList.parse(profile.get("tags")),
            TagList.parse(overrides.tags),
        )
        if not tags:
            tags = TagList.parse(upload_config.get("tags"))

        channel = (overrides.channel or default_channel).strip()
        channel_url = str(profile.get("channel_url") or "").strip()
        if (
            not channel_url
            and channel
            and channel == str(upload_config.get("channel") or "").strip()
        ):
            channel_url = str(upload_config.get("channel_url") or "").strip()

        language = self._resolve_language(upload_config)
        license_value = self._resolve_license(upload_config)
        license_notice = str(upload_config.get("license_notice") or "").strip()
        bid = self._resolve_bid(upload_config)

        if upload_config.get("price"):
            warn(
                "price=true is not supported by the current publish mode; "
                "the claim will be published without a paywall"
            )

        thumbnail_value = (
            overrides.thumbnail
            if overrides.thumbnail is not None
            else profile.get("thumbnail_path")
        )
        resolver = LocalThumbnailResolver(files_config, self.config.config_dir)
        thumbnail_path = resolver.resolve(thumbnail_value)

        video_stream = probe.get("video") or {}
        audio_stream = probe.get("audio") or {}
        config_path = str(self.config.config_files[0]) if self.config.config_files else ""

        return UploadMetadata(
            schema=1,
            generated_at=utc_now_iso(),
            source=str(source),
            video=str(video),
            profile=profile_key,
            title=title,
            name=claim_name,
            description=description,
            tags=tags,
            channel=channel,
            channel_url=channel_url,
            language=language,
            languages=[language] if language else [],
            license=license_value,
            license_notice=license_notice,
            bid=bid,
            thumbnail_path=thumbnail_path,
            thumbnail_url="",
            video_action=action,
            container="mp4",
            video_codec=str(video_stream.get("codec_name") or ""),
            audio_codec=str(audio_stream.get("codec_name") or ""),
            pix_fmt=str(video_stream.get("pix_fmt") or ""),
            width=video_stream.get("width"),
            height=video_stream.get("height"),
            duration=str(probe.get("duration") or ""),
            config=config_path,
        )

    def _resolve_language(self, upload_config: dict[str, Any]) -> str:
        if self.overrides.language:
            return self.overrides.language.strip()
        raw = upload_config.get("language")
        if isinstance(raw, list):
            for item in raw:
                value = str(item).strip()
                if value:
                    return value
            return DEFAULT_VIDEO_LANGUAGE
        return str(raw or DEFAULT_VIDEO_LANGUAGE).strip() or DEFAULT_VIDEO_LANGUAGE

    def _resolve_license(self, upload_config: dict[str, Any]) -> str:
        if self.overrides.license:
            return LicenseMapper.map(self.overrides.license)
        return LicenseMapper.map(upload_config.get("license_type"))

    def _resolve_bid(self, upload_config: dict[str, Any]) -> str:
        if self.overrides.bid is not None:
            return BidNormalizer.normalize(self.overrides.bid)
        return BidNormalizer.normalize(upload_config.get("deposit", DEFAULT_BID))


__all__ = [
    "BidNormalizer",
    "ClaimName",
    "DescriptionRenderer",
    "LicenseMapper",
    "LocalThumbnailResolver",
    "MetadataOverrides",
    "TagList",
    "TitleFormatter",
    "UploadMetadata",
    "UploadMetadataBuilder",
    "metadata_languages",
]
