"""CLI entry point for the preparation script."""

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
    """Build the preparation script argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Prepare a video for Odysee: config.toml profile, title, "
            "description, tags, thumbnail, H.264 or H.265/HEVC + AAC MP4 preparation, and "
            "JSON metadata."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  %(prog)s video.mkv --config config.toml\n"
            "  %(prog)s video.mkv --config config.toml --dry-run\n"
            "  %(prog)s video.mkv --profile cpva --force\n"
            "\n"
            "Then:\n"
            "  odysee_upload.py video.mp4 --metadata video.upload.json\n"
        ),
    )
    parser.add_argument("video", metavar="VIDEO", help="source video file")
    parser.add_argument(
        "--config",
        metavar="TOML",
        help=(
            "config.toml to use (default: config.toml and config.toml.local "
            "from the current directory, then from the repository root)"
        ),
    )
    parser.add_argument("--profile", help="explicit [profiles] entry")
    parser.add_argument(
        "--require-profile",
        action="store_true",
        help="fail when no profile matches the file name",
    )
    parser.add_argument("--title", help="override the Odysee title")
    parser.add_argument("--name", help="override the claim name")
    parser.add_argument(
        "--description",
        default=None,
        help="override the description (otherwise profile + template)",
    )
    parser.add_argument(
        "--tag",
        action="append",
        help="additional tag (repeatable or comma-separated)",
    )
    parser.add_argument("--channel", help="override the target channel")
    parser.add_argument("--thumbnail", help="override the thumbnail path")
    parser.add_argument("--language", help="override the language (e.g. en)")
    parser.add_argument("--license", help="override the license")
    parser.add_argument("--bid", help="override the LBC bid")
    parser.add_argument(
        "--output",
        metavar="MP4",
        help="path of the prepared MP4 (default: <name>.mp4 next to the source)",
    )
    parser.add_argument(
        "--metadata-out",
        metavar="JSON",
        help="JSON path (default: <name>.upload.json next to the MP4)",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="do not write the metadata file",
    )
    parser.add_argument(
        "--no-transcode",
        action="store_true",
        help="refuse re-encoding (an MP4 remux is still allowed)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="run the conversion again even if the MP4 already exists",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="compute metadata without converting the video",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg path")
    parser.add_argument("--ffprobe", default="ffprobe", help="ffprobe path")
    parser.add_argument("--json", action="store_true", help="JSON output on stdout")
    return parser


def main(
    argv: Sequence[str] | None = None,
    project_dir: Path | None = None,
) -> int:
    """Run preparation and return a Unix exit code."""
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
        print("Preparation complete.")
        print("  Source     : %s" % result.source)
        print("  Video      : %s" % result.video)
        print("  Action     : %s" % result.action)
        print("  Profile    : %s" % (metadata["profile"] or "(generic)"))
        print("  Title      : %s" % metadata["title"])
        print("  Claim      : %s" % metadata["name"])
        print("  Channel    : %s" % (metadata["channel"] or "(main channel)"))
        print("  Language   : %s" % metadata["language"])
        print("  License    : %s" % metadata["license"])
        print("  Bid        : %s LBC" % metadata["bid"])
        print("  Tags       : %s" % (", ".join(metadata["tags"]) or "(none)"))
        print("  Thumbnail  : %s" % (metadata["thumbnail_path"] or "(none)"))
        if result.metadata_path:
            print(
                "  Metadata   : %s%s"
                % (
                    result.metadata_path,
                    " (simulation, not written)" if args.dry_run else "",
                )
            )

        if args.dry_run:
            print()
            print("Simulation: no video or JSON file was written.")
        else:
            print()
            print("To publish:")
            print(
                "  python3 odysee_upload.py %s --metadata %s"
                % (result.video, result.metadata_path or "<metadata.json>")
            )
        return 0

    except OdyseeUploaderError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


__all__ = ["build_parser", "main"]
