"""Tests for the TUS protocol and upload resume."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from typing import Any

from odysee_uploader.errors import (
    OdyseeUploaderError,
    RetryableHttpError,
    UploadNotFoundError,
)
from odysee_uploader.tus import (
    FileSlice,
    TusClient,
    TusUploader,
    decode_tus_metadata,
    encode_tus_metadata,
    normalize_receptacle_url,
    normalize_tus_url,
    remote_id_from_url,
)


class MetadataEncodingTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        metadata = {
            "filename": "vidéo accéntuée.mp4",
            "filetype": "video/mp4",
            "checksum_sha256": "abc123",
        }
        encoded = encode_tus_metadata(metadata)
        self.assertIn("filename ", encoded)
        self.assertEqual(decode_tus_metadata(encoded), metadata)

    def test_decode_empty(self) -> None:
        self.assertEqual(decode_tus_metadata(""), {})
        self.assertEqual(
            decode_tus_metadata("filename dmlkZW8ubXA0"),
            {"filename": "video.mp4"},
        )


class UrlTests(unittest.TestCase):
    def test_normalize_tus_url(self) -> None:
        self.assertEqual(
            normalize_tus_url("https://uploads.example.com"),
            "https://uploads.example.com/uploads/",
        )
        self.assertEqual(
            normalize_tus_url("https://uploads.example.com/v1/uploads"),
            "https://uploads.example.com/v1/uploads/",
        )

    def test_normalize_tus_url_rejects_relative(self) -> None:
        with self.assertRaises(OdyseeUploaderError):
            normalize_tus_url("/uploads/")

    def test_normalize_receptacle_url(self) -> None:
        self.assertEqual(
            normalize_receptacle_url("https://receptacle.example.com"),
            "https://receptacle.example.com/v1",
        )
        self.assertEqual(
            normalize_receptacle_url("https://receptacle.example.com/v1/"),
            "https://receptacle.example.com/v1",
        )

    def test_remote_id(self) -> None:
        self.assertEqual(
            remote_id_from_url("https://uploads.example.com/v1/uploads/abc%20123"),
            "abc 123",
        )


class FileSliceTests(unittest.TestCase):
    def test_bounds_reads_and_reports_progress(self) -> None:
        progress: list[int] = []
        body = FileSlice(
            io.BytesIO(b"abcdef"),
            4,
            callback=progress.append,
            base_offset=10,
        )
        self.assertEqual(body.read(2), b"ab")
        self.assertEqual(body.read(10), b"cd")
        self.assertEqual(body.read(10), b"")
        self.assertEqual(progress, [12, 14])

    def test_premature_eof_raises(self) -> None:
        body = FileSlice(io.BytesIO(b"abc"), 10)
        self.assertEqual(body.read(10), b"abc")
        with self.assertRaises(OdyseeUploaderError):
            body.read(10)


class FakeResponse:
    def __init__(self, status: int, headers: dict[str, str] | None = None, body: bytes = b"") -> None:
        self.status = status
        self.headers = headers or {}
        self.body = body


class FakeHttpClient:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError("réponse HTTP inattendue")
        return self.responses.pop(0)


class TusClientTests(unittest.TestCase):
    def test_check_server_and_create(self) -> None:
        http = FakeHttpClient(
            [
                FakeResponse(
                    204,
                    {
                        "tus-extension": "creation,creation-with-upload",
                        "tus-max-size": "1048576",
                    },
                ),
                FakeResponse(201, {"location": "/v1/uploads/abc"}),
            ]
        )
        client = TusClient(
            "https://uploads.example.com/v1/uploads/",
            token="jeton",
            user_agent="Test/1.0",
            http_client=http,
        )

        extensions, max_size = client.check_server()
        upload_url = client.create(10, {"filename": "video.mp4"})

        self.assertEqual(extensions, ["creation", "creation-with-upload"])
        self.assertEqual(max_size, 1048576)
        self.assertEqual(upload_url, "https://uploads.example.com/v1/uploads/abc")

        options_call, create_call = http.calls
        self.assertEqual(options_call["method"], "OPTIONS")
        self.assertEqual(options_call["headers"]["Authorization"], "Bearer jeton")
        self.assertEqual(options_call["headers"]["Tus-Resumable"], "1.0.0")

        self.assertEqual(create_call["method"], "POST")
        self.assertEqual(create_call["headers"]["Upload-Length"], "10")
        self.assertEqual(
            decode_tus_metadata(create_call["headers"]["Upload-Metadata"]),
            {"filename": "video.mp4"},
        )

    def test_create_requires_creation_extension(self) -> None:
        http = FakeHttpClient([FakeResponse(204, {"tus-extension": "termination"})])
        client = TusClient(
            "https://uploads.example.com/uploads/", http_client=http
        )
        with self.assertRaises(OdyseeUploaderError):
            client.create(1, {})

    def test_head_parses_offset_length_and_metadata(self) -> None:
        encoded = encode_tus_metadata({"filename": "video.mp4"})
        http = FakeHttpClient(
            [
                FakeResponse(
                    200,
                    {
                        "upload-offset": "42",
                        "upload-length": "100",
                        "upload-metadata": encoded,
                    },
                )
            ]
        )
        client = TusClient(
            "https://uploads.example.com/uploads/", http_client=http
        )
        offset, length, metadata, _ = client.head(
            "https://uploads.example.com/uploads/abc"
        )

        self.assertEqual(offset, 42)
        self.assertEqual(length, 100)
        self.assertEqual(metadata, {"filename": "video.mp4"})

    def test_head_accepts_tus_204_response(self) -> None:
        http = FakeHttpClient(
            [FakeResponse(204, {"upload-offset": "0", "upload-length": "10"})]
        )
        client = TusClient(
            "https://uploads.example.com/uploads/", http_client=http
        )

        offset, length, _, _ = client.head(
            "https://uploads.example.com/uploads/abc"
        )

        self.assertEqual((offset, length), (0, 10))


class FakeUploadClient:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.uploaded = b""
        self.offset = 0
        self.head_calls = 0
        self.patch_offsets: list[int] = []

    def head(self, upload_url: str):
        self.head_calls += 1
        if not self.uploaded:
            return 0, len(self.data), {"checksum_sha256": "digest"}, {}
        return len(self.uploaded), len(self.data), {"checksum_sha256": "digest"}, {}

    def patch(self, upload_url, offset, chunk_len, fileobj, progress=None):
        self.patch_offsets.append(offset)
        fileobj.seek(offset)
        chunk = fileobj.read(chunk_len)
        self.uploaded += chunk
        if progress is not None:
            progress(len(self.uploaded))
        return len(self.uploaded)


class TusUploaderTests(unittest.TestCase):
    def test_upload_sends_all_chunks_and_verifies_offsets(self) -> None:
        data = b"0123456789abcdefghij"
        client = FakeUploadClient(data)
        progress: list[int] = []

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(data)
            TusUploader(client, max_attempts=1).upload(
                "https://uploads.example.com/uploads/abc",
                path,
                len(data),
                checksum="digest",
                chunk_size=8,
                progress=progress.append,
            )

        self.assertEqual(client.uploaded, data)
        self.assertEqual(client.patch_offsets, [0, 8, 16])
        self.assertEqual(progress, [8, 16, 20])
        self.assertGreaterEqual(client.head_calls, 2)

    def test_checksum_mismatch_is_rejected_before_upload(self) -> None:
        data = b"0123456789"
        client = FakeUploadClient(data)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(data)
            with self.assertRaises(OdyseeUploaderError):
                TusUploader(client, max_attempts=1).upload(
                    "https://uploads.example.com/uploads/abc",
                    path,
                    len(data),
                    checksum="autre",
                    chunk_size=8,
                )

        self.assertEqual(client.uploaded, b"")

    def test_initial_head_retries_eventual_404(self) -> None:
        data = b"0123456789"
        client = FakeUploadClient(data)
        original_head = client.head
        failures = [UploadNotFoundError("not ready"), UploadNotFoundError("not ready")]

        def eventual_head(upload_url: str):
            if failures:
                raise failures.pop(0)
            return original_head(upload_url)

        client.head = eventual_head  # type: ignore[method-assign]
        sleeps: list[float] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(data)
            TusUploader(
                client,
                max_attempts=1,
                availability_delays=(1.0, 2.0),
                sleep=sleeps.append,
            ).upload(
                "https://uploads.example.com/uploads/abc",
                path,
                len(data),
                checksum="digest",
                chunk_size=10,
            )

        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertEqual(client.uploaded, data)

    def test_patch_timeout_resumes_from_server_offset(self) -> None:
        data = b"0123456789"

        class InterruptedClient(FakeUploadClient):
            interrupted = False

            def patch(self, upload_url, offset, chunk_len, fileobj, progress=None):
                self.patch_offsets.append(offset)
                fileobj.seek(offset)
                if not self.interrupted:
                    self.interrupted = True
                    self.uploaded += fileobj.read(4)
                    raise RetryableHttpError("socket timed out")
                self.uploaded += fileobj.read(chunk_len)
                return len(self.uploaded)

        client = InterruptedClient(data)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(data)
            TusUploader(client, max_attempts=2, sleep=lambda _: None).upload(
                "https://uploads.example.com/uploads/abc",
                path,
                len(data),
                checksum="digest",
                chunk_size=10,
            )

        self.assertEqual(client.patch_offsets, [0, 4])
        self.assertEqual(client.uploaded, data)


if __name__ == "__main__":
    unittest.main()
