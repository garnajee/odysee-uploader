"""Tests for restart-safe Odysee publication state."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from odysee_uploader.errors import OdyseeUploaderError
from odysee_uploader.publish_state import PublishStateStore


class PublishStateStoreTests(unittest.TestCase):
    def test_round_trip_contains_no_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            video.write_bytes(b"video")
            state_path = root / "publish.json"
            store = PublishStateStore(state_path, video, "claim", "channel")
            store.load()
            store.save(
                "query_created",
                upload_url="https://uploads.example/abc",
                query_id="query-1",
            )

            loaded = PublishStateStore(
                state_path, video, "claim", "channel"
            ).load()

        self.assertEqual(loaded["phase"], "query_created")
        self.assertEqual(loaded["query_id"], "query-1")
        self.assertNotIn("token", str(loaded).lower())

    def test_rejects_state_for_another_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            video.write_bytes(b"video")
            state_path = root / "publish.json"
            first = PublishStateStore(state_path, video, "claim-a", "channel")
            first.load()
            first.save("uploading", upload_url="https://uploads.example/abc")

            with self.assertRaises(OdyseeUploaderError):
                PublishStateStore(
                    state_path, video, "claim-b", "channel"
                ).load()

    def test_rejects_corrupt_state_to_prevent_duplicate_upload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            video.write_bytes(b"video")
            state_path = root / "publish.json"
            state_path.write_text("{broken", encoding="utf-8")

            with self.assertRaises(OdyseeUploaderError):
                PublishStateStore(
                    state_path, video, "claim", "channel"
                ).load()


if __name__ == "__main__":
    unittest.main()
