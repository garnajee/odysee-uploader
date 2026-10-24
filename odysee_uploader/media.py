"""Inspection et conversion des vidéos avec ffprobe/ffmpeg.

La règle métier est simple : Odysee ne doit recevoir qu'un MP4 lisible par les
navigateurs (H.264 + AAC + ``yuv420p``). Le module :

1. inspecte les flux avec ``ffprobe`` ;
2. réutilise un MP4 déjà compatible ;
3. remuxe avec ``-c copy`` quand les codecs sont compatibles ;
4. transcode en H.264/AAC dans les autres cas ;
5. vérifie systématiquement le fichier produit.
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
    BROWSER_PIX_FMTS,
    BROWSER_VIDEO_CODECS,
)
from .errors import MediaError

# ---------------------------------------------------------------------------
# Compatibilité des flux
# ---------------------------------------------------------------------------


def is_mp4_container(probe: dict[str, Any]) -> bool:
    """Indique si le conteneur détecté est MP4/MOV."""
    return "mp4" in str(probe.get("format_name") or "").lower()


def is_browser_compatible(probe: dict[str, Any], suffix: str) -> bool:
    """Vérifie qu'un fichier est directement lisible dans un navigateur."""
    video = probe.get("video") or {}
    audio = probe.get("audio")
    video_codec = str(video.get("codec_name") or "").lower()
    pix_fmt = str(video.get("pix_fmt") or "").lower()
    audio_codec = str((audio or {}).get("codec_name") or "").lower()

    if suffix.lower() != ".mp4" or not is_mp4_container(probe):
        return False
    if video_codec not in BROWSER_VIDEO_CODECS:
        return False
    if pix_fmt and pix_fmt not in BROWSER_PIX_FMTS:
        return False
    if audio is not None and audio_codec not in BROWSER_AUDIO_CODECS:
        return False
    return True


def can_remux(probe: dict[str, Any]) -> bool:
    """Indique si les flux peuvent être copiés dans un MP4 sans réencodage."""
    video = probe.get("video") or {}
    audio = probe.get("audio")
    video_codec = str(video.get("codec_name") or "").lower()
    pix_fmt = str(video.get("pix_fmt") or "").lower()
    audio_codec = str((audio or {}).get("codec_name") or "").lower()

    if video_codec not in BROWSER_VIDEO_CODECS:
        return False
    if pix_fmt and pix_fmt not in BROWSER_PIX_FMTS:
        return False
    if audio is not None and audio_codec not in BROWSER_AUDIO_CODECS:
        return False
    return True


def map_stream_args(probe: dict[str, Any]) -> list[str]:
    """Mappe uniquement la première piste vidéo et la première piste audio."""
    video = probe.get("video") or {}
    audio = probe.get("audio") or {}
    args: list[str] = []
    if video.get("index") is not None:
        args.extend(["-map", "0:%s" % video["index"]])
    if audio.get("index") is not None:
        args.extend(["-map", "0:%s" % audio["index"]])
    return args


def paths_equal(first: Path, second: Path) -> bool:
    """Compare deux chemins, y compris via inode lorsque les fichiers existent."""
    if first == second:
        return True
    try:
        return first.exists() and second.exists() and os.path.samefile(first, second)
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Outils externes
# ---------------------------------------------------------------------------


class BinaryLocator:
    """Résout le chemin d'un exécutable et produit un message utile."""

    @staticmethod
    def find(command: str, label: str | None = None) -> str:
        resolved = shutil.which(command)
        if not resolved:
            raise MediaError("%s introuvable : installez ffmpeg" % (label or command))
        return resolved


class MediaProbe:
    """Client ffprobe minimal, spécialisé dans les flux audio/vidéo."""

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
            raise MediaError("ffprobe introuvable : installez ffmpeg") from exc
        except subprocess.CalledProcessError as exc:
            message = exc.stderr.decode("utf-8", "replace").strip()
            raise MediaError("ffprobe a échoué sur %s : %s" % (path, message)) from exc
        try:
            data = json.loads(completed.stdout.decode("utf-8", "replace"))
        except json.JSONDecodeError as exc:
            raise MediaError("réponse ffprobe illisible pour %s" % path) from exc
        return data if isinstance(data, dict) else {}

    def probe(self, path: Path) -> dict[str, Any]:
        """Retourne les flux vidéo/audio et les informations de conteneur."""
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

        # Une pochette d'album est un flux vidéo « attached_pic » : elle ne doit
        # jamais être prise pour la piste vidéo principale.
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
    """Convertit une source en MP4 navigateur, par remux ou transcodage."""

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
            # Le style demandé par l'utilisateur : copie intégrale des flux.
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
        """Exécute ffmpeg et retourne ``remux`` ou ``transcode``."""
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(output.stem + ".part.mp4")

        if can_remux(probe):
            action = "remux"
            command = self._remux_command(source, temporary, probe)
            info("  Remux MP4 (copie des flux H.264/AAC) : %s" % output)
        else:
            if not allow_transcode:
                raise MediaError(
                    "la vidéo n'est pas en H.264/AAC compatible navigateurs et "
                    "--no-transcode a été demandé : %s" % source
                )
            action = "transcode"
            command = self._transcode_command(source, temporary, probe)
            info("  Transcodage H.264/AAC 8 bits : %s" % output)

        info("  ffmpeg : %s" % output.name)
        try:
            subprocess.run(command, check=True)
        except FileNotFoundError as exc:
            raise MediaError("ffmpeg introuvable : installez ffmpeg") from exc
        except subprocess.CalledProcessError as exc:
            temporary.unlink(missing_ok=True)
            raise MediaError("ffmpeg a échoué (code %d)" % exc.returncode) from exc
        except KeyboardInterrupt:
            temporary.unlink(missing_ok=True)
            raise

        if not temporary.is_file() or temporary.stat().st_size <= 0:
            raise MediaError("ffmpeg n'a produit aucun fichier exploitable")
        os.replace(str(temporary), str(output))
        return action


# ---------------------------------------------------------------------------
# Orchestration de la conversion
# ---------------------------------------------------------------------------


@dataclass
class MediaResult:
    """Résultat d'une préparation média."""

    path: Path
    action: str
    probe: dict[str, Any]


class MediaPreparer:
    """Décide entre réutilisation, remux, transcodage ou simulation."""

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
            raise MediaError("aucun flux vidéo trouvé dans %s" % source)

        source_compatible = is_browser_compatible(probe, source.suffix)
        if source_compatible and paths_equal(source, output):
            info("  Vidéo déjà compatible MP4/H.264/AAC : %s" % source)
            return MediaResult(source, "none", probe)

        if paths_equal(source, output):
            output = source.with_name(source.stem + ".odysee.mp4")

        if output.exists() and not force:
            try:
                existing = self.probe.probe(output)
            except MediaError:
                existing = {}
            if existing and is_browser_compatible(existing, output.suffix):
                info("  Conversion existante réutilisée : %s" % output)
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
                "la conversion n'a pas produit un MP4 H.264/AAC compatible : %s"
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
