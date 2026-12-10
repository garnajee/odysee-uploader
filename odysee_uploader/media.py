"""Inspect and convert videos with ffprobe/ffmpeg.

Preparation accepts MP4 with H.264 (8-bit) or H.265/HEVC (8/10-bit),
4:2:0 video and optional AAC audio. HEVC playback depends on the browser
and device. The module:

1. inspects streams with ``ffprobe``;
2. reuses an already compatible MP4;
3. remuxes with ``-c copy`` when the codecs are compatible;
4. transcodes to H.264/AAC otherwise;
5. always verifies the produced file.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .console import info
from .constants import (
    BROWSER_AUDIO_CODECS,
    BROWSER_HEVC_PIX_FMTS,
    BROWSER_PIX_FMTS,
    BROWSER_VIDEO_CODECS,
)
from .errors import MediaError

# ---------------------------------------------------------------------------
# Stream compatibility
# ---------------------------------------------------------------------------


def is_mp4_container(probe: dict[str, Any]) -> bool:
    """Return whether the detected container is MP4/MOV."""
    return "mp4" in str(probe.get("format_name") or "").lower()


def is_browser_compatible(probe: dict[str, Any], suffix: str) -> bool:
    """Check whether an MP4 meets the direct-upload codec policy."""
    video = probe.get("video") or {}
    audio = probe.get("audio")
    video_codec = str(video.get("codec_name") or "").lower()
    pix_fmt = str(video.get("pix_fmt") or "").lower()
    audio_codec = str((audio or {}).get("codec_name") or "").lower()

    if suffix.lower() != ".mp4" or not is_mp4_container(probe):
        return False
    if video_codec not in BROWSER_VIDEO_CODECS:
        return False
    allowed_pix_fmts = (
        BROWSER_HEVC_PIX_FMTS if video_codec == "hevc" else BROWSER_PIX_FMTS
    )
    if pix_fmt and pix_fmt not in allowed_pix_fmts:
        return False
    if audio is not None and audio_codec not in BROWSER_AUDIO_CODECS:
        return False
    return True


def can_remux(probe: dict[str, Any]) -> bool:
    """Return whether the streams can be copied into MP4 without re-encoding."""
    video = probe.get("video") or {}
    audio = probe.get("audio")
    video_codec = str(video.get("codec_name") or "").lower()
    pix_fmt = str(video.get("pix_fmt") or "").lower()
    audio_codec = str((audio or {}).get("codec_name") or "").lower()

    if video_codec not in BROWSER_VIDEO_CODECS:
        return False
    allowed_pix_fmts = (
        BROWSER_HEVC_PIX_FMTS if video_codec == "hevc" else BROWSER_PIX_FMTS
    )
    if pix_fmt and pix_fmt not in allowed_pix_fmts:
        return False
    if audio is not None and audio_codec not in BROWSER_AUDIO_CODECS:
        return False
    return True


def map_stream_args(probe: dict[str, Any]) -> list[str]:
    """Map only the first video stream and the first audio stream."""
    video = probe.get("video") or {}
    audio = probe.get("audio") or {}
    args: list[str] = []
    if video.get("index") is not None:
        args.extend(["-map", "0:%s" % video["index"]])
    if audio.get("index") is not None:
        args.extend(["-map", "0:%s" % audio["index"]])
    return args


def paths_equal(first: Path, second: Path) -> bool:
    """Compare two paths, including by inode when the files exist."""
    if first == second:
        return True
    try:
        return first.exists() and second.exists() and os.path.samefile(first, second)
    except OSError:
        return False


# ---------------------------------------------------------------------------
# External tools
# ---------------------------------------------------------------------------


class BinaryLocator:
    """Resolve an executable path and produce a helpful message."""

    @staticmethod
    def find(command: str, label: str | None = None) -> str:
        resolved = shutil.which(command)
        if not resolved:
            raise MediaError("%s not found: install ffmpeg" % (label or command))
        return resolved


class MediaProbe:
    """Minimal ffprobe client specialized in audio/video streams."""

    def __init__(self, ffprobe: str) -> None:
        self.ffprobe = ffprobe

    def _run(self, path: Path) -> dict[str, Any]:
        command = [
            self.ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            str(path),
        ]
        try:
            completed = subprocess.run(
                command,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise MediaError("ffprobe not found: install ffmpeg") from exc
        except subprocess.CalledProcessError as exc:
            message = exc.stderr.decode("utf-8", "replace").strip()
            raise MediaError("ffprobe failed on %s: %s" % (path, message)) from exc
        try:
            data = json.loads(completed.stdout.decode("utf-8", "replace"))
        except json.JSONDecodeError as exc:
            raise MediaError("unreadable ffprobe response for %s" % path) from exc
        return data if isinstance(data, dict) else {}

    def probe(self, path: Path) -> dict[str, Any]:
        """Return video/audio streams and container information."""
        data = self._run(path)
        streams = data.get("streams") if isinstance(data.get("streams"), list) else []

        video_streams = [
            item
            for item in streams
            if isinstance(item, dict) and item.get("codec_type") == "video"
        ]
        audio_streams = [
            item
            for item in streams
            if isinstance(item, dict) and item.get("codec_type") == "audio"
        ]

        # An album cover is an "attached_pic" video stream: it must never be
        # mistaken for the main video track.
        video = None
        for item in video_streams:
            disposition = (
                item.get("disposition")
                if isinstance(item.get("disposition"), dict)
                else {}
            )
            if disposition.get("attached_pic") != 1:
                video = item
                break
        if video is None and video_streams:
            video = video_streams[0]

        audio = audio_streams[0] if audio_streams else None
        format_data = data.get("format") if isinstance(data.get("format"), dict) else {}
        return {
            "video": video,
            "audio": audio,
            "format_name": str(format_data.get("format_name") or ""),
            "duration": str(format_data.get("duration") or ""),
            "size": int(format_data.get("size") or 0),
        }


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------


class Mp4Converter:
    """Prepare MP4 with accepted codecs by remuxing or transcoding."""

    def __init__(self, ffmpeg: str, probe: MediaProbe) -> None:
        self.ffmpeg = ffmpeg
        self.probe = probe

    def _base_command(self, source: Path, output: Path, probe: dict[str, Any]) -> list[str]:
        return [
            self.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-nostdin",
            "-i",
            str(source),
            *map_stream_args(probe),
        ]

    def _remux_command(self, source: Path, output: Path, probe: dict[str, Any]) -> list[str]:
        return [
            *self._base_command(source, output, probe),
            # The user-requested style: copy all streams.
            "-c",
            "copy",
            "-sn",
            "-dn",
            "-movflags",
            "+faststart",
            str(output),
        ]

    def _transcode_command(
        self, source: Path, output: Path, probe: dict[str, Any]
    ) -> list[str]:
        return [
            *self._base_command(source, output, probe),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-vf",
            "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-ac",
            "2",
            "-sn",
            "-dn",
            "-movflags",
            "+faststart",
            str(output),
        ]

    def convert(
        self,
        source: Path,
        output: Path,
        probe: dict[str, Any],
        allow_transcode: bool,
    ) -> str:
        """Run ffmpeg and return ``remux`` or ``transcode``."""
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(output.stem + ".part.mp4")

        if can_remux(probe):
            action = "remux"
            command = self._remux_command(source, temporary, probe)
            info("  MP4 remux (copying H.264 or H.265/HEVC + AAC streams): %s" % output)
        else:
            if not allow_transcode:
                raise MediaError(
                    "the video does not meet the MP4 H.264 or H.265/HEVC + AAC policy and "
                    "--no-transcode was requested: %s" % source
                )
            action = "transcode"
            command = self._transcode_command(source, temporary, probe)
            info("  H.264/AAC 8-bit transcoding: %s" % output)

        info("  ffmpeg: %s" % output.name)
        try:
            subprocess.run(command, check=True)
        except FileNotFoundError as exc:
            raise MediaError("ffmpeg not found: install ffmpeg") from exc
        except subprocess.CalledProcessError as exc:
            temporary.unlink(missing_ok=True)
            raise MediaError("ffmpeg failed (exit code %d)" % exc.returncode) from exc
        except KeyboardInterrupt:
            temporary.unlink(missing_ok=True)
            raise

        if not temporary.is_file() or temporary.stat().st_size <= 0:
            raise MediaError("ffmpeg produced no usable file")
        os.replace(str(temporary), str(output))
        return action


# ---------------------------------------------------------------------------
# Conversion orchestration
# ---------------------------------------------------------------------------


@dataclass
class MediaResult:
    """Result of media preparation."""

    path: Path
    action: str
    probe: dict[str, Any]


class MediaPreparer:
    """Decide between reuse, remux, transcoding, or simulation."""

    def __init__(self, probe: MediaProbe, converter: Mp4Converter) -> None:
        self.probe = probe
        self.converter = converter

    def prepare(
        self,
        source: Path,
        output: Path,
        force: bool = False,
        allow_transcode: bool = True,
        dry_run: bool = False,
    ) -> MediaResult:
        probe = self.probe.probe(source)
        if not probe.get("video"):
            raise MediaError("no video stream found in %s" % source)

        source_compatible = is_browser_compatible(probe, source.suffix)
        if source_compatible and paths_equal(source, output):
            info("  Video already compatible MP4 (H.264 or H.265/HEVC + AAC): %s" % source)
            return MediaResult(source, "none", probe)

        if paths_equal(source, output):
            output = source.with_name(source.stem + ".odysee.mp4")

        if output.exists() and not force:
            try:
                existing = self.probe.probe(output)
            except MediaError:
                existing = {}
            if existing and is_browser_compatible(existing, output.suffix):
                info("  Reusing existing conversion: %s" % output)
                return MediaResult(output, "existing", existing)

        if dry_run:
            action = "remux" if (source_compatible or can_remux(probe)) else "transcode"
            return MediaResult(output, action + " (simulation)", probe)

        action = self.converter.convert(
            source,
            output,
            probe,
            allow_transcode=allow_transcode,
        )
        converted = self.probe.probe(output)
        if not is_browser_compatible(converted, output.suffix):
            raise MediaError(
                "conversion did not produce a compatible H.264 or H.265/HEVC + AAC MP4: %s"
                % output
            )
        return MediaResult(output, action, converted)


__all__ = [
    "BinaryLocator",
    "MediaPreparer",
    "MediaProbe",
    "MediaResult",
    "Mp4Converter",
    "can_remux",
    "is_browser_compatible",
    "is_mp4_container",
    "map_stream_args",
    "paths_equal",
]
