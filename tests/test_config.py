"""Tests de configuration, profils et fichiers .env."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from odysee_uploader.config import (
    ConfigFileLocator,
    DotEnvLoader,
    ProfileRegistry,
    RuntimeConfig,
    TomlFileLoader,
    deep_merge_dict,
    unquote_dotenv_value,
)
from odysee_uploader.errors import ConfigurationError


class DeepMergeTests(unittest.TestCase):
    def test_merges_nested_tables_and_replaces_lists(self) -> None:
        base = {
            "upload": {"channel": "principale", "tags": ["a", "b"]},
            "common": {"telegram_url": "https://t.me/a"},
        }
        overlay = {
            "upload": {"channel": "secondaire", "tags": ["c"]},
            "common": {"odysee_url": "https://odysee.com/@a"},
        }

        merged = deep_merge_dict(base, overlay)

        self.assertEqual(merged["upload"]["channel"], "secondaire")
        self.assertEqual(merged["upload"]["tags"], ["c"])
        self.assertEqual(merged["common"]["telegram_url"], "https://t.me/a")
        self.assertEqual(merged["common"]["odysee_url"], "https://odysee.com/@a")
        # Les entrées d'origine ne sont pas mutées.
        self.assertEqual(base["upload"]["channel"], "principale")
        self.assertEqual(base["upload"]["tags"], ["a", "b"])


class TomlLoaderTests(unittest.TestCase):
    def test_load_many_applies_local_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "config.toml"
            local = root / "config.toml.local"
            base.write_text(
                '[user]\nemail = "base@example.com"\n\n[upload]\nchannel = "Principale"\n',
                encoding="utf-8",
            )
            local.write_text(
                '[user]\nemail = "local@example.com"\n',
                encoding="utf-8",
            )

            merged = TomlFileLoader().load_many([base, local])

        self.assertEqual(merged["user"]["email"], "local@example.com")
        self.assertEqual(merged["upload"]["channel"], "Principale")

    def test_locator_rejects_missing_explicit_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            locator = ConfigFileLocator(Path(tmp))
            with self.assertRaises(ConfigurationError):
                locator.discover(str(Path(tmp) / "absent.toml"))


class DotEnvTests(unittest.TestCase):
    def test_unquote_and_escape(self) -> None:
        self.assertEqual(unquote_dotenv_value("simple"), "simple")
        self.assertEqual(unquote_dotenv_value("'deux mots'"), "deux mots")
        self.assertEqual(unquote_dotenv_value('"ligne\\nsuivante"'), "ligne\nsuivante")

    def test_loads_values_without_overriding_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "ODYSEE_EMAIL=depuis-fichier@example.com\n"
                "ODYSEE_PASSWORD='mot de passe'\n"
                "export ODYSEE_AUTH_TOKEN=jeton\n"
                "LIGNE_INVALIDE\n",
                encoding="utf-8",
            )
            loader = DotEnvLoader(Path(tmp))
            with mock.patch.dict(
                os.environ,
                {"ODYSEE_EMAIL": "depuis-environnement@example.com"},
                clear=True,
            ):
                loaded = loader.load(env_file)
                self.assertEqual(
                    os.environ["ODYSEE_EMAIL"], "depuis-environnement@example.com"
                )
                self.assertEqual(os.environ["ODYSEE_PASSWORD"], "mot de passe")
                self.assertEqual(os.environ["ODYSEE_AUTH_TOKEN"], "jeton")

        self.assertEqual(loaded["ODYSEE_EMAIL"], "depuis-fichier@example.com")


class ProfileRegistryTests(unittest.TestCase):
    PROFILES = {
        "le": {"identifier": "le."},
        "lemaillonfaible": {
            "identifier": "le.maillon.faible.",
            "pretty_name": "Le maillon faible |",
        },
        "cpva": {"identifier": "cpva-", "pretty_name": "Ça peut vous arriver"},
    }

    def test_longest_prefix_wins(self) -> None:
        registry = ProfileRegistry(self.PROFILES)
        match = registry.find("le.maillon.faible.S02E03.06.05.2026")
        self.assertTrue(match.matched)
        self.assertEqual(match.key, "lemaillonfaible")
        self.assertEqual(match.identifier, "le.maillon.faible.")

    def test_explicit_profile_is_case_insensitive(self) -> None:
        registry = ProfileRegistry(self.PROFILES)
        match = registry.find("fichier-inconnu.mkv", requested="CPVA")
        self.assertTrue(match.matched)
        self.assertEqual(match.key, "cpva")

    def test_unknown_profile_raises(self) -> None:
        registry = ProfileRegistry(self.PROFILES)
        with self.assertRaises(ConfigurationError):
            registry.find("fichier.mkv", requested="absent")

    def test_no_match_is_reported(self) -> None:
        registry = ProfileRegistry(self.PROFILES)
        match = registry.find("autre-video.mkv")
        self.assertFalse(match.matched)
        self.assertEqual(match.key, "")


class RuntimeConfigTests(unittest.TestCase):
    def test_sections_and_defaults(self) -> None:
        config = RuntimeConfig(data={"upload": {"channel": "Ma chaîne"}})
        self.assertEqual(config.section("upload")["channel"], "Ma chaîne")
        self.assertEqual(config.section("absent"), {})
        self.assertEqual(config.value("upload", "channel"), "Ma chaîne")
        self.assertEqual(config.value("upload", "deposit", "0.01"), "0.01")

    def test_explicit_load_merges_toml_and_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_path = root / "config.toml"
            env_path = root / ".env"
            config_path.write_text(
                '[upload]\nchannel = "Principale"\ndeposit = 0.02\n',
                encoding="utf-8",
            )
            env_path.write_text("ODYSEE_EMAIL=a@example.com\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {}, clear=True):
                config = RuntimeConfig.load(
                    config_path=str(config_path),
                    env_path=str(env_path),
                    project_dir=root,
                )
                self.assertEqual(os.environ["ODYSEE_EMAIL"], "a@example.com")

        self.assertEqual(config.value("upload", "channel"), "Principale")
        self.assertEqual(config.config_files, [config_path.resolve()])


if __name__ == "__main__":
    unittest.main()
