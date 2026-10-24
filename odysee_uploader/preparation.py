"""Orchestration de la préparation d'une vidéo.

Ce module relie la configuration, la conversion média et la construction des
métadonnées. Il ne contient aucune logique de connexion à Odysee.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .config import RuntimeConfig
from .console import info, warn
from .constants import VIDEO_EXTENSIONS
from .errors import PreparationError
from .media import (
    BinaryLocator,
    MediaPreparer,
    MediaProbe,
    Mp4Converter,
)
from .metadata import MetadataOverrides, UploadMetadata, UploadMetadataBuilder
from .util import write_json_atomic


@dataclass
class PreparationOptions:
    """Options de haut niveau du script de préparation."""

    config_path: str | None = None
    overrides: MetadataOverrides = field(default_factory=MetadataOverrides)
    output: Path | None = None
    metadata_out: Path | None = None
    write_metadata: bool = True
    allow_transcode: bool = True
    force: bool = False
    dry_run: bool = False
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"


@dataclass
class PreparationResult:
    """Résultat complet d'une préparation, pour l'affichage CLI."""

    source: Path
    video: Path
    action: str
    metadata: UploadMetadata
    metadata_path: Path | None
    runtime: RuntimeConfig
    dry_run: bool


class VideoPreparer:
    """Prépare un fichier vidéo et écrit ses métadonnées JSON."""

    def __init__(
        self,
        options: PreparationOptions,
        project_dir: Path | None = None,
    ) -> None:
        self.options = options
        self.project_dir = project_dir

    def run(self, source: Path) -> PreparationResult:
        source = source.expanduser().resolve()
        if not source.is_file():
            raise PreparationError("vidéo introuvable : %s" % source)
        if source.suffix.lower() not in VIDEO_EXTENSIONS:
            raise PreparationError(
                "extension vidéo non reconnue : %s (attendu : %s)"
                % (source.suffix or "(aucune)", ", ".join(VIDEO_EXTENSIONS))
            )

        ffmpeg = BinaryLocator.find(self.options.ffmpeg, "ffmpeg")
        ffprobe = BinaryLocator.find(self.options.ffprobe, "ffprobe")

        runtime = RuntimeConfig.load(
            config_path=self.options.config_path,
            project_dir=self.project_dir,
        )
        if runtime.config_files:
            info("Configuration : %s" % ", ".join(str(path) for path in runtime.config_files))
        else:
            warn("aucun config.toml trouvé : préparation générique")

        output = self._resolve_output(source)
        probe = MediaProbe(ffprobe)
        converter = Mp4Converter(ffmpeg, probe)
        media_result = MediaPreparer(probe, converter).prepare(
            source=source,
            output=output,
            force=self.options.force,
            allow_transcode=self.options.allow_transcode,
            dry_run=self.options.dry_run,
        )

        metadata = UploadMetadataBuilder(
            runtime,
            self.options.overrides,
        ).build(
            source=source,
            video=media_result.path,
            action=media_result.action,
            probe=media_result.probe,
        )

        metadata_path = self._resolve_metadata_path(media_result.path)
        if metadata_path is not None and not self.options.dry_run:
            write_json_atomic(metadata_path, metadata.to_dict())

        return PreparationResult(
            source=source,
            video=media_result.path,
            action=media_result.action,
            metadata=metadata,
            metadata_path=metadata_path,
            runtime=runtime,
            dry_run=self.options.dry_run,
        )

    def _resolve_output(self, source: Path) -> Path:
        output = (
            self.options.output.expanduser().resolve()
            if self.options.output
            else source.with_suffix(".mp4")
        )
        if output.suffix.lower() != ".mp4":
            raise PreparationError("le fichier préparé doit avoir l'extension .mp4")
        if output == source and source.suffix.lower() != ".mp4":
            output = source.with_suffix(".mp4")
        return output

    def _resolve_metadata_path(self, video: Path) -> Path | None:
        if not self.options.write_metadata:
            return None
        if self.options.metadata_out:
            return self.options.metadata_out.expanduser().resolve()
        return video.with_suffix(".upload.json")


__all__ = ["PreparationOptions", "PreparationResult", "VideoPreparer"]
