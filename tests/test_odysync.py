"""Tests for manifests, ZIP packages, and OdyseeSync mode state."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from odysee_uploader.errors import PackageError
from odysee_uploader.odysync import (
    MediaPackage,
    PackageManifest,
    UploadStateStore,
)
from odysee_uploader.util import sha256_file


class PackageManifestTests(unittest.TestCase):
    def test_build_serialize_and_parse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "video.mp4"
            second = root / "notes.txt"
            first.write_bytes(b"video-content")
            second.write_text("notes", encoding="utf-8")

            manifest = PackageManifest.build([first, second], "2.0.0")
            yaml_text = manifest.to_yaml()
            entries = PackageManifest.parse_entries(yaml_text)

        self.assertEqual(manifest.version, "1.0")
        self.assertEqual(manifest.app_version, "2.0.0")
        self.assertEqual(len(manifest.files), 2)
        self.assertIn('path: "video.mp4"', yaml_text)
        self.assertEqual(entries[0]["path"], "video.mp4")
        self.assertEqual(entries[0]["size"], len(b"video-content"))
        self.assertEqual(entries[0]["checksum"], manifest.files[0]["checksum"])
        self.assertEqual(entries[1]["path"], "notes.txt")

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(PackageError):
            PackageManifest.build([Path("/nonexistent/path/video.mp4")], "2.0.0")


class MediaPackageTests(unittest.TestCase):
    def test_create_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            subtitle = root / "video.srt"
            video.write_bytes(b"video" * 100)
            subtitle.write_text("1\n00:00:00 --> 00:00:01\nBonjour\n", encoding="utf-8")
            zip_path = root / "package.zip"

            manifest = MediaPackage.create([video, subtitle], zip_path, "2.0.0")
            validation = MediaPackage.validate(zip_path)

            self.assertTrue(zip_path.is_file())
            self.assertEqual(manifest.files[0]["checksum"], sha256_file(video))
            self.assertIn("manifest.yml", validation["names"])
            self.assertIn("video.mp4", validation["names"])
            self.assertEqual(len(validation["entries"]), 2)

    def test_zip_without_manifest_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr("video.mp4", b"video")

            with self.assertRaises(PackageError):
                MediaPackage.validate(zip_path)

    def test_checksum_mismatch_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            video.write_bytes(b"original content")
            valid_zip = root / "valid.zip"
            tampered_zip = root / "tampered.zip"
            MediaPackage.create([video], valid_zip, "2.0.0")

            with zipfile.ZipFile(valid_zip, "r") as archive:
                manifest_text = archive.read("manifest.yml")
                original = archive.read("video.mp4")

            with zipfile.ZipFile(tampered_zip, "w") as archive:
                archive.writestr("video.mp4", original + b"modifie")
                archive.writestr("manifest.yml", manifest_text)

            with self.assertRaises(PackageError):
                MediaPackage.validate(tampered_zip)

    def test_missing_zip_is_rejected(self) -> None:
        with self.assertRaises(PackageError):
            MediaPackage.validate(Path("/nonexistent/path/package.zip"))


class UploadStateStoreTests(unittest.TestCase):
    STATE = {
        "size": 100,
        "checksum_sha256": "ABC123",
        "channel_id": "chan",
        "video_id": "video",
        "artifact_id": "video.zip",
        "remote_id": "upload-1",
    }

    def test_matches_all_identity_fields(self) -> None:
        self.assertTrue(
            UploadStateStore.matches(
                self.STATE, 100, "abc123", "chan", "video", "video.zip"
            )
        )

    def test_rejects_empty_state(self) -> None:
        self.assertFalse(
            UploadStateStore.matches({}, 100, "abc123", "chan", "video", "video.zip")
        )

    def test_rejects_any_mismatch(self) -> None:
        self.assertFalse(
            UploadStateStore.matches(
                self.STATE, 99, "abc123", "chan", "video", "video.zip"
            )
        )
        self.assertFalse(
            UploadStateStore.matches(
                self.STATE, 100, "autre", "chan", "video", "video.zip"
            )
        )
        self.assertFalse(
            UploadStateStore.matches(
                self.STATE, 100, "abc123", "autre", "video", "video.zip"
            )
        )
        self.assertFalse(
            UploadStateStore.matches(
                self.STATE, 100, "abc123", "chan", "autre", "video.zip"
            )
        )
        self.assertFalse(
            UploadStateStore.matches(
                self.STATE, 100, "abc123", "chan", "video", "autre.zip"
            )
        )

    def test_round_trip_through_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            store = UploadStateStore(path)
            store.write(self.STATE)
            loaded = store.read()

        self.assertEqual(loaded, self.STATE)


if __name__ == "__main__":
    unittest.main()
