"""Tests for publish result extraction and dry-run mode."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from odysee_uploader.channels import Channel
from odysee_uploader.errors import OdyseeUploaderError
from odysee_uploader.publishing import (
    PublishApi,
    PublishMetadataLoader,
    PublishOptions,
    PublishOutputExtractor,
    VideoPublisher,
    lbry_url_to_web_url,
)
from odysee_uploader.publish_state import PublishStateStore


class LbryUrlTests(unittest.TestCase):
    def test_converts_lbry_url_to_web_url(self) -> None:
        self.assertEqual(
            lbry_url_to_web_url("lbry://@chaine#abcd/video#1234"),
            "https://odysee.com/@chaine:abcd/video:1234",
        )

    def test_keeps_https_url(self) -> None:
        self.assertEqual(
            lbry_url_to_web_url("https://odysee.com/@chaine:abcd/video:1234"),
            "https://odysee.com/@chaine:abcd/video:1234",
        )

    def test_empty_or_invalid_value(self) -> None:
        self.assertEqual(lbry_url_to_web_url(""), "")
        self.assertEqual(lbry_url_to_web_url("pas-une-url"), "")


class PublishOutputExtractorTests(unittest.TestCase):
    def test_extracts_first_output_of_sdk_response(self) -> None:
        result = {
            "outputs": [
                {
                    "claim_id": "claim123",
                    "name": "ma-video",
                    "permanent_url": "lbry://@chaine#chan123/ma-video#claim123",
                    "value": {"title": "Ma vidéo"},
                    "txid": "tx123",
                }
            ]
        }
        extracted = PublishOutputExtractor.extract(
            result, {"name": "ma-video", "title": "Titre de secours"}
        )

        self.assertEqual(extracted["claim_id"], "claim123")
        self.assertEqual(extracted["name"], "ma-video")
        self.assertEqual(extracted["title"], "Ma vidéo")
        self.assertEqual(
            extracted["permanent_url"],
            "lbry://@chaine#chan123/ma-video#claim123",
        )
        self.assertEqual(
            extracted["web_url"],
            "https://odysee.com/@chaine:chan123/ma-video:claim123",
        )
        self.assertEqual(extracted["txid"], "tx123")

    def test_accepts_a_list_result(self) -> None:
        result = [
            {
                "claimId": "claim456",
                "permanentUrl": "lbry://@chaine#chan456/video#claim456",
            }
        ]
        extracted = PublishOutputExtractor.extract(result, {"name": "video"})

        self.assertEqual(extracted["claim_id"], "claim456")
        self.assertEqual(extracted["name"], "video")
        self.assertEqual(
            extracted["permanent_url"], "lbry://@chaine#chan456/video#claim456"
        )

    def test_reconstructs_url_with_channel(self) -> None:
        channel = Channel(
            claim_id="chan789",
            name="@ma-chaine",
            title="Ma chaîne",
            height=None,
            timestamp=None,
            raw={},
        )
        extracted = PublishOutputExtractor.extract(
            {"claim_id": "claim789"},
            {"name": "ma-video", "title": "Ma vidéo"},
            channel,
        )

        self.assertEqual(
            extracted["permanent_url"],
            "lbry://@ma-chaine#chan789/ma-video#claim789",
        )
        self.assertEqual(
            extracted["web_url"],
            "https://odysee.com/@ma-chaine:chan789/ma-video:claim789",
        )
        self.assertEqual(extracted["title"], "Ma vidéo")

    def test_prefers_channel_url_when_sdk_returns_channelless_url(self) -> None:
        channel = Channel(
            claim_id="chan789",
            name="@ma-chaine",
            title="Ma chaîne",
            height=None,
            timestamp=None,
            raw={},
        )
        extracted = PublishOutputExtractor.extract(
            {
                "claim_id": "claim789",
                "name": "ma-video",
                "permanent_url": "lbry://ma-video#claim789",
            },
            {"name": "ma-video", "title": "Ma vidéo"},
            channel,
        )

        self.assertEqual(
            extracted["permanent_url"],
            "lbry://@ma-chaine#chan789/ma-video#claim789",
        )
        self.assertEqual(
            extracted["web_url"],
            "https://odysee.com/@ma-chaine:chan789/ma-video:claim789",
        )

    def test_reconstructs_url_without_channel(self) -> None:
        extracted = PublishOutputExtractor.extract(
            {"claim_id": "claim000"}, {"name": "video"}
        )
        self.assertEqual(extracted["permanent_url"], "lbry://video#claim000")
        self.assertEqual(extracted["web_url"], "https://odysee.com/video:claim000")

    def test_unknown_shape_produces_empty_claim(self) -> None:
        extracted = PublishOutputExtractor.extract({}, {"name": "video", "title": "T"})
        self.assertEqual(extracted["claim_id"], "")
        self.assertEqual(extracted["name"], "video")
        self.assertEqual(extracted["title"], "T")


class PublishMetadataLoaderTests(unittest.TestCase):
    def test_resolves_relative_paths_from_json_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata_path = root / "video.upload.json"
            metadata_path.write_text(
                json.dumps(
                    {
                        "video": "video.mp4",
                        "source": "../source.mkv",
                        "thumbnail_path": "data/thumb.jpg",
                        "title": "Titre",
                    }
                ),
                encoding="utf-8",
            )

            metadata = PublishMetadataLoader.load(str(metadata_path))

        self.assertEqual(metadata["video"], str((root / "video.mp4").resolve()))
        self.assertEqual(metadata["source"], str((root / "../source.mkv").resolve()))
        self.assertEqual(
            metadata["thumbnail_path"], str((root / "data" / "thumb.jpg").resolve())
        )
        self.assertEqual(metadata["_metadata_file"], str(metadata_path.resolve()))

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(OdyseeUploaderError):
            PublishMetadataLoader.load("/nonexistent/path/video.upload.json")

    def test_invalid_root_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            metadata_path = Path(tmp) / "video.upload.json"
            metadata_path.write_text("[]", encoding="utf-8")
            with self.assertRaises(OdyseeUploaderError):
                PublishMetadataLoader.load(str(metadata_path))


class PublishApiPollTests(unittest.TestCase):
    def test_transient_network_and_http_errors_eventually_succeed(self) -> None:
        api = PublishApi(http_client=object())
        outcomes: list[object] = [
            TimeoutError("timed out"),
            ("retry", "HTTP 503"),
            ("pending", None),
            ("success", {"claim_id": "claim123"}),
        ]

        def get_query(*args, **kwargs):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        api.get_query = get_query  # type: ignore[method-assign]
        now = [0.0]

        def sleep(seconds: float) -> None:
            now[0] += seconds

        result = api.poll(
            "token",
            "query-1",
            timeout=100,
            interval=1,
            sleep=sleep,
            clock=lambda: now[0],
        )

        self.assertEqual(result, {"claim_id": "claim123"})
        self.assertEqual(outcomes, [])

    def test_invalid_json_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            metadata_path = Path(tmp) / "video.upload.json"
            metadata_path.write_text("{invalide", encoding="utf-8")
            with self.assertRaises(OdyseeUploaderError):
                PublishMetadataLoader.load(str(metadata_path))


class DummyApi:
    def __init__(self) -> None:
        self.calls = 0

    def request_upload_token(self, auth_token: str):
        self.calls += 1
        raise AssertionError("no network call expected")

    def create_query(self, auth_token: str, params: dict):
        self.calls += 1
        raise AssertionError("no network call expected")

    def poll(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("no network call expected")


class DummyThumbnailUploader:
    def upload(self, path: Path) -> str:
        raise AssertionError("no thumbnail upload expected")


class VideoPublisherTests(unittest.TestCase):
    def _channel(self) -> Channel:
        return Channel(
            claim_id="chan123",
            name="@ma-chaine",
            title="Ma chaîne",
            height=1,
            timestamp=1,
            raw={},
        )

    def test_dry_run_does_not_touch_network(self) -> None:
        api = DummyApi()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            video.write_bytes(b"x" * 32)
            publisher = VideoPublisher(
                api,
                http_client=object(),
                thumbnail_uploader=DummyThumbnailUploader(),
                user_agent="Test/1.0",
            )
            result = publisher.publish(
                video,
                self._channel(),
                "jeton",
                {
                    "title": "Ma vidéo",
                    "name": "ma-video",
                    "description": "Description",
                    "tags": ["demo", "test"],
                    "languages": ["fr"],
                    "bid": "0.02",
                    "license": "Public Domain",
                    "profile": "cpva",
                },
                PublishOptions(dry_run=True),
            )

        self.assertTrue(result["dry_run"])
        self.assertEqual(result["claim_name"], "ma-video")
        self.assertEqual(result["title"], "Ma vidéo")
        self.assertEqual(result["description"], "Description")
        self.assertEqual(result["tags"], ["demo", "test"])
        self.assertEqual(result["languages"], ["fr"])
        self.assertEqual(result["bid"], "0.02000000")
        self.assertEqual(result["license"], "Public Domain")
        self.assertEqual(result["channel"]["claim_id"], "chan123")
        self.assertEqual(result["profile"], "cpva")
        self.assertEqual(api.calls, 0)

    def test_name_is_derived_from_title_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"x" * 32)
            publisher = VideoPublisher(
                DummyApi(),
                http_client=object(),
                thumbnail_uploader=DummyThumbnailUploader(),
                user_agent="Test/1.0",
            )
            result = publisher.publish(
                video,
                self._channel(),
                "jeton",
                {"title": "Une vidéo accentuée"},
                PublishOptions(dry_run=True),
            )

        self.assertEqual(result["claim_name"], "une-video-accentuee")

    def test_legacy_claim_name_is_preserved(self) -> None:
        stem = "zone.interdite.S2026E03.18.10.2026"
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / (stem + ".mp4")
            video.write_bytes(b"x" * 32)
            publisher = VideoPublisher(
                DummyApi(),
                http_client=object(),
                thumbnail_uploader=DummyThumbnailUploader(),
                user_agent="Test/1.0",
            )
            result = publisher.publish(
                video,
                self._channel(),
                "jeton",
                {"name": "nom-normalise"},
                PublishOptions(dry_run=True, legacy_claim_name=True),
            )

        self.assertEqual(result["claim_name"], stem)

    def test_command_line_values_override_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"x" * 32)
            publisher = VideoPublisher(
                DummyApi(),
                http_client=object(),
                thumbnail_uploader=DummyThumbnailUploader(),
                user_agent="Test/1.0",
            )
            result = publisher.publish(
                video,
                self._channel(),
                "jeton",
                {
                    "title": "Depuis JSON",
                    "name": "depuis-json",
                    "tags": ["json"],
                    "languages": ["en"],
                },
                PublishOptions(
                    title="Depuis CLI",
                    name="depuis-cli",
                    tags=["cli"],
                    languages=["fr"],
                    description="Description CLI",
                    bid="0.5",
                    license="Copyrighted",
                    dry_run=True,
                ),
            )

        self.assertEqual(result["title"], "Depuis CLI")
        self.assertEqual(result["claim_name"], "depuis-cli")
        self.assertEqual(result["tags"], ["cli"])
        self.assertEqual(result["languages"], ["fr"])
        self.assertEqual(result["description"], "Description CLI")
        self.assertEqual(result["bid"], "0.50000000")
        self.assertEqual(result["license"], "Copyrighted")

    def test_non_mp4_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mkv"
            video.write_bytes(b"x" * 32)
            publisher = VideoPublisher(
                DummyApi(),
                http_client=object(),
                thumbnail_uploader=DummyThumbnailUploader(),
                user_agent="Test/1.0",
            )
            with self.assertRaises(OdyseeUploaderError):
                publisher.publish(
                    video,
                    self._channel(),
                    "jeton",
                    {},
                    PublishOptions(dry_run=True),
                )

    def test_query_state_resumes_without_uploading_again(self) -> None:
        class ResumeApi(DummyApi):
            def __init__(self) -> None:
                super().__init__()
                self.polled: list[str] = []

            def poll(self, auth_token: str, query_id: str, **kwargs):
                self.polled.append(query_id)
                return {
                    "claim_id": "claim123",
                    "name": "video",
                    "permanent_url": "lbry://video#claim123",
                }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            video.write_bytes(b"x" * 32)
            state_path = root / "publish.json"
            store = PublishStateStore(
                state_path, video, "video", self._channel().claim_id
            )
            store.load()
            store.save(
                "query_created",
                query_id="query-1",
                upload_url="https://uploads.example/abc",
                params={"name": "video", "title": "Video"},
            )
            api = ResumeApi()
            publisher = VideoPublisher(
                api,
                http_client=object(),
                thumbnail_uploader=DummyThumbnailUploader(),
                user_agent="Test/1.0",
            )

            result = publisher.publish(
                video,
                self._channel(),
                "token",
                {"title": "Video", "name": "video"},
                PublishOptions(state_file=state_path),
            )

            persisted = PublishStateStore(
                state_path, video, "video", self._channel().claim_id
            ).load()

        self.assertEqual(api.polled, ["query-1"])
        self.assertEqual(api.calls, 0)
        self.assertEqual(result["claim_id"], "claim123")
        self.assertEqual(persisted["phase"], "published")

    def test_published_state_returns_cached_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "video.mp4"
            video.write_bytes(b"x" * 32)
            state_path = root / "publish.json"
            cached = {
                "video": str(video),
                "claim_name": "video",
                "claim_id": "claim123",
            }
            store = PublishStateStore(
                state_path, video, "video", self._channel().claim_id
            )
            store.load()
            store.save("published", result=cached)
            api = DummyApi()
            publisher = VideoPublisher(
                api,
                http_client=object(),
                thumbnail_uploader=DummyThumbnailUploader(),
                user_agent="Test/1.0",
            )

            result = publisher.publish(
                video,
                self._channel(),
                "token",
                {"title": "Video", "name": "video"},
                PublishOptions(state_file=state_path),
            )

        self.assertEqual(result["claim_id"], "claim123")
        self.assertEqual(api.calls, 0)


if __name__ == "__main__":
    unittest.main()
