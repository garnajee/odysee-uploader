"""Tests for metadata: titles, descriptions, licenses, claim, and thumbnail."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from odysee_uploader.config import RuntimeConfig
from odysee_uploader.errors import ConfigurationError, MetadataError
from odysee_uploader.metadata import (
    BidNormalizer,
    ClaimName,
    DescriptionRenderer,
    LicenseMapper,
    LocalThumbnailResolver,
    MetadataOverrides,
    TagList,
    TitleFormatter,
    UploadMetadataBuilder,
)


class TitleFormatterTests(unittest.TestCase):
    def test_cpva_date_title(self) -> None:
        formatter = TitleFormatter("Ma chaîne principale")
        title = formatter.format(
            "cpva-12-03-2026",
            "cpva",
            {"identifier": "cpva-", "pretty_name": "Ça peut vous arriver"},
        )
        self.assertEqual(
            title, "Ça peut vous arriver | 12/03/2026 | Ma chaîne principale"
        )

    def test_episode_title_and_date(self) -> None:
        formatter = TitleFormatter()
        title = formatter.format(
            "le.maillon.faible.Un.titre.S02E03.06.05.2026",
            "lemaillonfaible",
            {
                "identifier": "le.maillon.faible.",
                "pretty_name": "Le maillon faible |",
                "channel": "Ma chaîne secondaire",
            },
        )
        self.assertEqual(
            title,
            "Le maillon faible | Un Titre S02E03 | 06/05/2026 | "
            "Ma chaîne secondaire",
        )

    def test_episode_without_title(self) -> None:
        formatter = TitleFormatter("Ma chaîne secondaire")
        title = formatter.format(
            "le.maillon.faible.S02E03.06.05.2026",
            "lemaillonfaible",
            {
                "identifier": "le.maillon.faible.",
                "pretty_name": "Le maillon faible |",
            },
        )
        self.assertEqual(
            title,
            "Le maillon faible | S02E03 | 06/05/2026 | Ma chaîne secondaire",
        )

    def test_title_channel_overrides_channel(self) -> None:
        formatter = TitleFormatter("Défaut")
        title = formatter.format(
            "cpva-01-02-2026",
            "cpva",
            {
                "identifier": "cpva-",
                "pretty_name": "Émission",
                "channel": "Chaîne cible",
                "title_channel": "Chaîne du titre",
            },
        )
        self.assertTrue(title.endswith("| Chaîne du titre"))

    def test_unknown_filename_falls_back_to_clean_name(self) -> None:
        formatter = TitleFormatter()
        title = formatter.format("video-inconnue", "", {})
        self.assertEqual(title, "Video Inconnue")


class DescriptionRendererTests(unittest.TestCase):
    def test_replaces_content_and_common_variables(self) -> None:
        renderer = DescriptionRenderer(
            "{content}\n\nTelegram : {telegram_url}",
            {"telegram_url": "https://t.me/exemple"},
        )
        rendered = renderer.render("Ma description")
        self.assertEqual(
            rendered, "Ma description\n\nTelegram : https://t.me/exemple"
        )

    def test_missing_variable_is_left_intact(self) -> None:
        renderer = DescriptionRenderer("{content} {absente}", {})
        self.assertEqual(renderer.render("Texte"), "Texte {absente}")


class ClaimNameTests(unittest.TestCase):
    def test_normalize_accents_and_punctuation(self) -> None:
        self.assertEqual(
            ClaimName.normalize("Ça peut vous arriver — 12/03/2026"),
            "ca-peut-vous-arriver-12-03-2026",
        )

    def test_normalize_truncates_to_40_characters(self) -> None:
        value = ClaimName.normalize("a" * 60)
        self.assertEqual(len(value), 40)
        self.assertTrue(ClaimName.PATTERN.fullmatch(value))

    def test_empty_value_becomes_video(self) -> None:
        self.assertEqual(ClaimName.normalize(""), "video")

    def test_validate_rejects_invalid_names(self) -> None:
        for invalid in ("", "Majuscule", "-debut", "espace interne", "a" * 41):
            with self.subTest(invalid=invalid):
                with self.assertRaises(MetadataError):
                    ClaimName.validate(invalid)

    def test_validate_accepts_slug(self) -> None:
        self.assertEqual(ClaimName.validate("cpva-12-03-2026"), "cpva-12-03-2026")

    def test_legacy_preserves_case_dots_and_length(self) -> None:
        value = (
            "zone.interdite.toujours.plus.grand.toujours.plus."
            "spectaculaire.S2026E03.18.10.2026"
        )
        self.assertEqual(ClaimName.legacy(value), value)

    def test_legacy_accepts_short_cpva_name(self) -> None:
        self.assertEqual(
            ClaimName.legacy("cpva-24-10-2026-no-ads"),
            "cpva-24-10-2026-no-ads",
        )

    def test_legacy_falls_back_for_unsupported_characters(self) -> None:
        self.assertEqual(
            ClaimName.legacy("Ça peut vous arriver / 24-10-2026"),
            "ca-peut-vous-arriver-24-10-2026",
        )


class LicenseAndBidTests(unittest.TestCase):
    def test_license_mapping(self) -> None:
        self.assertEqual(
            LicenseMapper.map("creativeCommons"),
            "Creative Commons Attribution 4.0 International",
        )
        self.assertEqual(LicenseMapper.map("public domain"), "Public Domain")
        self.assertEqual(LicenseMapper.map(""), "None")
        self.assertEqual(LicenseMapper.map("Licence maison"), "Licence maison")

    def test_bid_normalization(self) -> None:
        self.assertEqual(BidNormalizer.normalize("0.01"), "0.01000000")
        self.assertEqual(BidNormalizer.normalize(1), "1.00000000")

    def test_invalid_bid_raises(self) -> None:
        for value in ("abc", "0", "-1"):
            with self.subTest(value=value):
                with self.assertRaises(MetadataError):
                    BidNormalizer.normalize(value)


class TagListTests(unittest.TestCase):
    def test_parse_and_merge_preserve_order_without_duplicates(self) -> None:
        tags = TagList.merge(
            ["un, deux", "deux"],
            "trois, un",
        )
        self.assertEqual(tags, ["un", "deux", "trois"])


class ThumbnailResolverTests(unittest.TestCase):
    def test_resolves_profile_thumbnail_under_files_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            thumbnail = root / "data" / "cpva.jpg"
            thumbnail.write_bytes(b"image")

            resolver = LocalThumbnailResolver(
                {"thumbnail_path": "./data/"}, config_dir=root
            )
            resolved = resolver.resolve("cpva.jpg")

        self.assertEqual(resolved, str(thumbnail.resolve()))

    def test_missing_thumbnail_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            resolver = LocalThumbnailResolver({}, config_dir=Path(tmp))
            self.assertEqual(resolver.resolve("absente.jpg"), "")


class UploadMetadataBuilderTests(unittest.TestCase):
    PROBE = {
        "video": {
            "codec_name": "h264",
            "pix_fmt": "yuv420p",
            "width": 1920,
            "height": 1080,
        },
        "audio": {"codec_name": "aac"},
        "duration": "1234.5",
    }

    def _config(self, root: Path) -> RuntimeConfig:
        config_file = root / "config.toml"
        config_file.write_text("[upload]\n", encoding="utf-8")
        return RuntimeConfig(
            data={
                "upload": {
                    "channel": "Ma chaîne principale",
                    "channel_url": "@ma-chaine",
                    "deposit": 0.01,
                    "language": "fr",
                    "license_type": "creativeCommons",
                    "license_notice": "Attribution 4.0",
                },
                "files": {"thumbnail_path": "./data/"},
                "common": {
                    "description_template": "{content}\n\n{odysee_url}",
                    "odysee_url": "https://odysee.com/@ma-chaine",
                },
                "profiles": {
                    "cpva": {
                        "identifier": "cpva-",
                        "pretty_name": "Ça peut vous arriver",
                        "thumbnail_path": "cpva.jpg",
                        "tags": ["cpva", "m6"],
                        "description": "Émission présentée par Julien Courbet.",
                    }
                },
            },
            config_files=[config_file],
            project_dir=root,
        )

    def test_build_uses_profile_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data" / "cpva.jpg").write_bytes(b"image")
            source = root / "cpva-12-03-2026.mkv"
            video = root / "cpva-12-03-2026.mp4"

            metadata = UploadMetadataBuilder(self._config(root)).build(
                source=source,
                video=video,
                action="remux",
                probe=self.PROBE,
            )

        self.assertEqual(metadata.profile, "cpva")
        self.assertEqual(
            metadata.title,
            "Ça peut vous arriver | 12/03/2026 | Ma chaîne principale",
        )
        self.assertEqual(metadata.name, "cpva-12-03-2026")
        self.assertEqual(metadata.tags, ["cpva", "m6"])
        self.assertIn("Julien Courbet", metadata.description)
        self.assertIn("https://odysee.com/@ma-chaine", metadata.description)
        self.assertEqual(metadata.channel, "Ma chaîne principale")
        self.assertEqual(metadata.channel_url, "@ma-chaine")
        self.assertEqual(metadata.language, "fr")
        self.assertEqual(metadata.languages, ["fr"])
        self.assertEqual(metadata.bid, "0.01000000")
        self.assertEqual(
            metadata.license, "Creative Commons Attribution 4.0 International"
        )
        self.assertEqual(metadata.thumbnail_path, str((root / "data" / "cpva.jpg").resolve()))
        self.assertEqual(metadata.video_action, "remux")
        self.assertEqual(metadata.video_codec, "h264")
        self.assertEqual(metadata.audio_codec, "aac")
        self.assertEqual(metadata.pix_fmt, "yuv420p")
        self.assertEqual(metadata.width, 1920)
        self.assertEqual(metadata.duration, "1234.5")

    def test_overrides_win(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "cpva-12-03-2026.mkv"
            overrides = MetadataOverrides(
                title="Titre forcé",
                name="claim-force",
                description="Description forcée",
                tags=["supplementaire"],
                channel="Chaîne forcée",
                language="en",
                license="publicDomain",
                bid="0.5",
            )
            metadata = UploadMetadataBuilder(
                self._config(root), overrides
            ).build(
                source=source,
                video=root / "cpva-12-03-2026.mp4",
                action="transcode",
                probe=self.PROBE,
            )

        self.assertEqual(metadata.title, "Titre forcé")
        self.assertEqual(metadata.name, "claim-force")
        self.assertEqual(metadata.description, "Description forcée")
        self.assertEqual(metadata.tags, ["cpva", "m6", "supplementaire"])
        self.assertEqual(metadata.channel, "Chaîne forcée")
        self.assertEqual(metadata.language, "en")
        self.assertEqual(metadata.license, "Public Domain")
        self.assertEqual(metadata.bid, "0.50000000")

    def test_require_profile_fails_without_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder = UploadMetadataBuilder(
                self._config(root),
                MetadataOverrides(require_profile=True),
            )
            with self.assertRaises(ConfigurationError):
                builder.build(
                    source=root / "sans-profil.mkv",
                    video=root / "sans-profil.mp4",
                    action="remux",
                    probe=self.PROBE,
                )

    def test_to_dict_is_json_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata = UploadMetadataBuilder(self._config(root)).build(
                source=root / "cpva-01-02-2026.mkv",
                video=root / "cpva-01-02-2026.mp4",
                action="none",
                probe=self.PROBE,
            )
            data = metadata.to_dict()

        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["description"], "Émission présentée par Julien Courbet.\n\nhttps://odysee.com/@ma-chaine")
        self.assertEqual(data["container"], "mp4")
        self.assertIsInstance(data["tags"], list)


if __name__ == "__main__":
    unittest.main()
