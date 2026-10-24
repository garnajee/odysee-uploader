"""Point d'entrée CLI du script de préparation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .errors import OdyseeUploaderError
from .metadata import MetadataOverrides
from .preparation import PreparationOptions, VideoPreparer


def build_parser() -> argparse.ArgumentParser:
    """Construit le parseur d'arguments du script de préparation."""
    parser = argparse.ArgumentParser(
        description=(
            "Prépare une vidéo pour Odysee : profil config.toml, titre, "
            "description, tags, vignette, conversion MP4 H.264/AAC et "
            "métadonnées JSON."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exemples :\n"
            "  %(prog)s video.mkv --config config.toml\n"
            "  %(prog)s video.mkv --config config.toml --dry-run\n"
            "  %(prog)s video.mkv --profile cpva --force\n"
            "\n"
            "Puis :\n"
            "  odysee_tus_upload.py video.mp4 --metadata video.upload.json\n"
        ),
    )
    parser.add_argument("video", metavar="VIDÉO", help="fichier vidéo source")
    parser.add_argument(
        "--config",
        metavar="TOML",
        help=(
            "config.toml à utiliser (défaut : config.toml et config.toml.local "
            "du dossier courant, puis de la racine du dépôt)"
        ),
    )
    parser.add_argument("--profile", help="profil explicite de [profiles]")
    parser.add_argument(
        "--require-profile",
        action="store_true",
        help="échouer si aucun profil ne correspond au nom du fichier",
    )
    parser.add_argument("--title", help="forcer le titre Odysee")
    parser.add_argument("--name", help="forcer le nom du claim")
    parser.add_argument(
        "--description",
        default=None,
        help="forcer la description (sinon profil + template)",
    )
    parser.add_argument(
        "--tag",
        action="append",
        help="tag supplémentaire (répétable ou séparé par des virgules)",
    )
    parser.add_argument("--channel", help="forcer la chaîne cible")
    parser.add_argument("--thumbnail", help="forcer le chemin de la vignette")
    parser.add_argument("--language", help="forcer la langue (ex. fr)")
    parser.add_argument("--license", help="forcer la licence")
    parser.add_argument("--bid", help="forcer le dépôt en LBC")
    parser.add_argument(
        "--output",
        metavar="MP4",
        help="chemin du MP4 préparé (défaut : <nom>.mp4 à côté de la source)",
    )
    parser.add_argument(
        "--metadata-out",
        metavar="JSON",
        help="chemin du JSON (défaut : <nom>.upload.json à côté du MP4)",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="ne pas écrire le fichier de métadonnées",
    )
    parser.add_argument(
        "--no-transcode",
        action="store_true",
        help="refuser le réencodage (un remux MP4 reste autorisé)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="refaire la conversion même si le MP4 existe déjà",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="calculer les métadonnées sans convertir la vidéo",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg", help="chemin de ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe", help="chemin de ffprobe")
    parser.add_argument("--json", action="store_true", help="sortie JSON sur stdout")
    return parser


def main(
    argv: Sequence[str] | None = None,
    project_dir: Path | None = None,
) -> int:
    """Exécute la préparation et retourne un code de sortie Unix."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        overrides = MetadataOverrides(
            profile=args.profile,
            require_profile=args.require_profile,
            title=args.title,
            name=args.name,
            description=args.description,
            tags=list(args.tag or []),
            channel=args.channel,
            thumbnail=args.thumbnail,
            language=args.language,
            license=args.license,
            bid=args.bid,
        )
        options = PreparationOptions(
            config_path=args.config,
            overrides=overrides,
            output=Path(args.output) if args.output else None,
            metadata_out=Path(args.metadata_out) if args.metadata_out else None,
            write_metadata=not args.no_write,
            allow_transcode=not args.no_transcode,
            force=args.force,
            dry_run=args.dry_run,
            ffmpeg=args.ffmpeg,
            ffprobe=args.ffprobe,
        )

        result = VideoPreparer(options, project_dir=project_dir).run(Path(args.video))
        metadata = result.metadata.to_dict()

        if args.json:
            print(json.dumps(metadata, indent=2, ensure_ascii=False))
            return 0

        print()
        print("Préparation terminée.")
        print("  Source     : %s" % result.source)
        print("  Vidéo      : %s" % result.video)
        print("  Traitement : %s" % result.action)
        print("  Profil     : %s" % (metadata["profile"] or "(générique)"))
        print("  Titre      : %s" % metadata["title"])
        print("  Claim      : %s" % metadata["name"])
        print("  Chaîne     : %s" % (metadata["channel"] or "(chaîne principale)"))
        print("  Langue     : %s" % metadata["language"])
        print("  Licence    : %s" % metadata["license"])
        print("  Dépôt      : %s LBC" % metadata["bid"])
        print("  Tags       : %s" % (", ".join(metadata["tags"]) or "(aucun)"))
        print("  Vignette   : %s" % (metadata["thumbnail_path"] or "(aucune)"))
        if result.metadata_path:
            print(
                "  Métadonnées: %s%s"
                % (
                    result.metadata_path,
                    " (simulation, non écrit)" if args.dry_run else "",
                )
            )

        if args.dry_run:
            print()
            print("Simulation : aucun fichier vidéo ni JSON n'a été écrit.")
        else:
            print()
            print("Pour publier :")
            print(
                "  python3 odysee_tus_upload.py %s --metadata %s"
                % (result.video, result.metadata_path or "<metadata.json>")
            )
        return 0

    except OdyseeUploaderError as exc:
        print("Erreur : %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrompu.", file=sys.stderr)
        return 130


__all__ = ["build_parser", "main"]
