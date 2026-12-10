"""Tests for media compatibility and ffmpeg command construction."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from odysee_uploader.errors import MediaError
from odysee_uploader.media import (
    MediaPreparer,
    MediaProbe,
    Mp4Converter,
    can_remux,
    is_browser_compatible,
    is_mp4_container,
    map_stream_args,
    paths_equal,
)


def compatible_probe(codec: str = "h264", pix_fmt: str = "yuv420p") -> dict:
    return {
        "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": "10.0",
        "size": 1000,
        "video": {
            "index": 0,
            "codec_name": codec,
            "pix_fmt": pix_fmt,
            "width": 1280,
            "height": 720,
        },
        "audio": {"index": 1, "codec_name": "aac"},
    }


class CompatibilityTests(unittest.TestCase):
    def test_browser_compatible_mp4(self) -> None:
        probe = compatible_probe()
        self.assertTrue(is_mp4_container(probe))
        self.assertTrue(is_browser_compatible(probe, ".mp4"))
        self.assertTrue(can_remux(probe))

    def test_mp4_extension_is_required(self) -> None:
        probe = compatible_probe()
        self.assertFalse(is_browser_compatible(probe, ".mkv"))

    def test_hevc_eight_and_ten_bit_are_accepted(self) -> None:
        for pix_fmt in ("yuv420p", "yuvj420p", "yuv420p10le"):
            with self.subTest(pix_fmt=pix_fmt):
                probe = compatible_probe("hevc", pix_fmt)
                self.assertTrue(is_browser_compatible(probe, ".mp4"))
                self.assertTrue(can_remux(probe))

    def test_h264_ten_bit_is_rejected(self) -> None:
        probe = compatible_probe(pix_fmt="yuv420p10le")
        self.assertFalse(is_browser_compatible(probe, ".mp4"))
        self.assertFalse(can_remux(probe))

    def test_hevc_incompatible_pixel_formats_are_rejected(self) -> None:
        for pix_fmt in ("yuv420p12le", "yuv422p", "yuv444p"):
            with self.subTest(pix_fmt=pix_fmt):
                probe = compatible_probe("hevc", pix_fmt)
                self.assertFalse(is_browser_compatible(probe, ".mp4"))
                self.assertFalse(can_remux(probe))

    def test_incompatible_audio_is_rejected(self) -> None:
        for codec in ("h264", "hevc"):
            with self.subTest(codec=codec):
                probe = compatible_probe(codec)
                probe["audio"] = {"index": 1, "codec_name": "mp3"}
                self.assertFalse(is_browser_compatible(probe, ".mp4"))
                self.assertFalse(can_remux(probe))

    def test_video_without_audio_is_accepted(self) -> None:
        probe = compatible_probe()
        probe["audio"] = None
        self.assertTrue(is_browser_compatible(probe, ".mp4"))
        self.assertTrue(can_remux(probe))

    def test_map_streams_uses_first_video_and_audio(self) -> None:
        self.assertEqual(
            map_stream_args(compatible_probe()), ["-map", "0:0", "-map", "0:1"]
        )
        self.assertEqual(map_stream_args({}), [])

    def test_paths_equal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            path.write_bytes(b"x")
            self.assertTrue(paths_equal(path, path))
            self.assertTrue(paths_equal(path, Path(tmp) / "." / "video.mp4"))


class MediaProbeTests(unittest.TestCase):
    def test_attached_picture_is_not_the_main_video_stream(self) -> None:
        class StubProbe(MediaProbe):
            def _run(self, path: Path) -> dict:
                return {
                    "streams": [
                        {
                            "index": 0,
                            "codec_type": "video",
                            "disposition": {"attached_pic": 1},
                        },
                        {
                            "index": 1,
                            "codec_type": "video",
                            "codec_name": "h264",
                            "pix_fmt": "yuv420p",
                        },
                        {"index": 2, "codec_type": "audio", "codec_name": "aac"},
                    ],
                    "format": {
                        "format_name": "matroska,webm",
                        "duration": "42.0",
                        "size": "123",
                    },
                }

        probe = StubProbe("ffprobe").probe(Path("video.mkv"))
        self.assertEqual(probe["video"]["index"], 1)
        self.assertEqual(probe["audio"]["index"], 2)
        self.assertEqual(probe["duration"], "42.0")
        self.assertEqual(probe["size"], 123)

    def test_zero_size_falls_back_to_zero(self) -> None:
        class StubProbe(MediaProbe):
            def _run(self, path: Path) -> dict:
                return {"streams": [], "format": {}}

        probe = StubProbe("ffprobe").probe(Path("video.mkv"))
        self.assertIsNone(probe["video"])
        self.assertIsNone(probe["audio"])
        self.assertEqual(probe["size"], 0)


class Mp4ConverterTests(unittest.TestCase):
    def test_remux_command_uses_copy(self) -> None:
        converter = Mp4Converter("ffmpeg", MediaProbe("ffprobe"))
        command = converter._remux_command(
            Path("source.mkv"), Path("output.mp4"), compatible_probe()
        )

        self.assertIn("-c", command)
        self.assertEqual(command[command.index("-c") + 1], "copy")
        self.assertIn("+faststart", command)
        self.assertNotIn("libx264", command)
        self.assertEqual(command[-1], "output.mp4")

    def test_transcode_command_uses_h264_and_aac(self) -> None:
        converter = Mp4Converter("ffmpeg", MediaProbe("ffprobe"))
        command = converter._transcode_command(
            Path("source.avi"), Path("output.mp4"), {"video": {"index": 0}}
        )

        self.assertIn("libx264", command)
        self.assertIn("aac", command)
        self.assertIn("yuv420p", command)
        self.assertIn("scale=trunc(iw/2)*2:trunc(ih/2)*2", command)

    def test_no_transcode_refuses_incompatible_source(self) -> None:
        class StubProbe(MediaProbe):
            def probe(self, path: Path) -> dict:
                return {
                    "format_name": "avi",
                    "video": {"codec_name": "mpeg4", "pix_fmt": "yuv420p"},
                    "audio": {"codec_name": "mp3"},
                }

        converter = Mp4Converter("ffmpeg", StubProbe("ffprobe"))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(MediaError):
                converter.convert(
                    Path(tmp) / "source.avi",
                    Path(tmp) / "output.mp4",
                    StubProbe("ffprobe").probe(Path("source.avi")),
                    allow_transcode=False,
                )


class MediaPreparerTests(unittest.TestCase):
    class StubProbe(MediaProbe):
        def __init__(self, results: dict) -> None:
            super().__init__("ffprobe")
            self.results = results
            self.calls: list[Path] = []

        def probe(self, path: Path) -> dict:
            self.calls.append(path)
            return self.results.get(path.name, self.results.get("*", {}))

    class FailingConverter:
        def convert(self, *args, **kwargs):
            raise AssertionError("the converter must not be called")

    def test_dry_run_reports_remux_without_converting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.mkv"
            output = root / "source.mp4"
            source.write_bytes(b"source")
            preparer = MediaPreparer(
                self.StubProbe({"source.mkv": compatible_probe()}),
                self.FailingConverter(),
            )
            result = preparer.prepare(source, output, dry_run=True)

        self.assertEqual(result.action, "remux (simulation)")
        self.assertFalse(output.exists())

    def test_dry_run_reports_transcode_for_incompatible_codec(self) -> None:
        probe = compatible_probe()
        probe["video"] = dict(probe["video"], codec_name="mpeg4")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.avi"
            output = root / "source.mp4"
            source.write_bytes(b"source")
            preparer = MediaPreparer(
                self.StubProbe({"source.avi": probe}),
                self.FailingConverter(),
            )
            result = preparer.prepare(source, output, dry_run=True)

        self.assertEqual(result.action, "transcode (simulation)")

    def test_existing_compatible_output_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.mkv"
            output = root / "source.mp4"
            source.write_bytes(b"source")
            output.write_bytes(b"converted")
            preparer = MediaPreparer(
                self.StubProbe(
                    {
                        "source.mkv": compatible_probe(),
                        "source.mp4": compatible_probe(),
                    }
                ),
                self.FailingConverter(),
            )
            result = preparer.prepare(source, output)

        self.assertEqual(result.action, "existing")
        self.assertEqual(result.path, output)

    def test_already_compatible_source_is_not_modified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "video.mp4"
            source.write_bytes(b"video")
            preparer = MediaPreparer(
                self.StubProbe({"video.mp4": compatible_probe()}),
                self.FailingConverter(),
            )
            result = preparer.prepare(source, source)

        self.assertEqual(result.action, "none")
        self.assertEqual(result.path, source)

    def test_missing_video_stream_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "audio.mp3"
            source.write_bytes(b"audio")
            preparer = MediaPreparer(
                self.StubProbe({"audio.mp3": {"audio": {"codec_name": "mp3"}}}),
                self.FailingConverter(),
            )
            with self.assertRaises(MediaError):
                preparer.prepare(source, root / "audio.mp4")

    def test_hevc_mp4_is_reused_without_transcoding(self) -> None:
        for pix_fmt in ("yuv420p", "yuv420p10le"):
            with self.subTest(pix_fmt=pix_fmt), tempfile.TemporaryDirectory() as tmp:
                source = Path(tmp) / "video.mp4"
                source.write_bytes(b"video")
                preparer = MediaPreparer(
                    self.StubProbe({"video.mp4": compatible_probe("hevc", pix_fmt)}),
                    self.FailingConverter(),
                )
                result = preparer.prepare(source, source, allow_transcode=False)

                self.assertEqual(result.action, "none")
                self.assertEqual(result.path, source)

    def test_hevc_mkv_is_remuxed_and_validated_without_transcoding(self) -> None:
        for pix_fmt in ("yuv420p", "yuv420p10le"):
            with self.subTest(pix_fmt=pix_fmt), tempfile.TemporaryDirectory() as tmp:
                source = Path(tmp) / "video.mkv"
                output = Path(tmp) / "video.mp4"
                source.write_bytes(b"video")
                source_probe = compatible_probe("hevc", pix_fmt)
                source_probe["format_name"] = "matroska,webm"
                probe = self.StubProbe(
                    {
                        "video.mkv": source_probe,
                        "video.mp4": compatible_probe("hevc", pix_fmt),
                    }
                )
                preparer = MediaPreparer(probe, Mp4Converter("ffmpeg", probe))

                def write_output(command, **kwargs):
                    Path(command[-1]).write_bytes(b"remuxed video")

                with patch(
                    "odysee_uploader.media.subprocess.run", side_effect=write_output
                ) as run:
                    result = preparer.prepare(source, output, allow_transcode=False)

                self.assertEqual(result.action, "remux")
                self.assertEqual(result.probe["video"]["codec_name"], "hevc")
                self.assertEqual(result.probe["video"]["pix_fmt"], pix_fmt)
                self.assertEqual(output.read_bytes(), b"remuxed video")
                self.assertEqual(probe.calls, [source, output])
                run.assert_called_once()
                command = run.call_args.args[0]
                self.assertEqual(command[command.index("-c") + 1], "copy")
                self.assertNotIn("libx264", command)


if __name__ == "__main__":
    unittest.main()
