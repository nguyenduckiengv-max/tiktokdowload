"""Unit tests for backend.media_extractor (100% mocked, no network calls)."""

from __future__ import annotations

import json
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import media_extractor
from backend.media_extractor import (
    MediaNotFoundError,
    MediaTimeoutError,
    MediaUpstreamError,
    extract_media,
)


class _FakeYoutubeDL:
    def __init__(self, opts, info=None, error=None):
        self.opts = opts
        self._info = info
        self._error = error

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def extract_info(self, url, download=False):
        if self._error is not None:
            raise self._error
        return self._info


def _make_fake_ytdlp(info=None, error=None, captured_opts=None, captured_urls=None):
    def factory(opts):
        if captured_opts is not None:
            captured_opts.update(opts)

        class _CapturingYDL(_FakeYoutubeDL):
            def extract_info(self, url, download=False):
                if captured_urls is not None:
                    captured_urls.append(url)
                return super().extract_info(url, download=download)

        return _CapturingYDL(opts, info=info, error=error)

    return SimpleNamespace(YoutubeDL=factory)


def _make_fake_httpx(responses=None, error=None, captured=None):
    """Build a fake httpx module; responses maps URL substring -> (status_code, text, json_data)."""

    class _FakeTimeoutException(Exception):
        pass

    class _FakeResponse:
        def __init__(self, status_code=200, text="", json_data=None):
            self.status_code = status_code
            self.text = text
            self._json_data = json_data

        def json(self):
            if self._json_data is None:
                raise ValueError("No JSON")
            return self._json_data

    class _FakeClient:
        def __init__(self, **kwargs):
            if captured is not None:
                captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def get(self, url, **kwargs):
            if captured is not None:
                captured.setdefault("requests", []).append((url, kwargs))
            if error is not None:
                raise error
            if callable(responses):
                return _FakeResponse(*responses(url, kwargs))
            if isinstance(responses, dict):
                for key, val in responses.items():
                    if key in url:
                        return _FakeResponse(*val)
            return _FakeResponse(status_code=200, text="", json_data=None)

    return SimpleNamespace(Client=_FakeClient, TimeoutException=_FakeTimeoutException)


class TestMediaExtractor(unittest.TestCase):
    def test_extract_slideshow_from_html_rehydration(self):
        payload = {
            "__DEFAULT_SCOPE__": {
                "webapp.video-detail": {
                    "itemInfo": {
                        "itemStruct": {
                            "desc": "Tokyo Night Slideshow",
                            "imagePost": {
                                "images": [
                                    {"imageURL": {"urlList": ["https://cdn.tiktok.com/slide1.jpg"]}},
                                    {"imageURL": {"urlList": ["https://cdn.tiktok.com/slide2.jpg"]}},
                                    {"imageURL": {"urlList": ["https://cdn.tiktok.com/slide1.jpg"]}},
                                ]
                            },
                            "music": {"playUrl": "https://cdn.tiktok.com/bgm.mp3"},
                        }
                    }
                }
            }
        }
        html = (
            '<html><head>'
            f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{json.dumps(payload)}</script>'
            '</head><body></body></html>'
        )
        captured = {}
        fake_httpx = _make_fake_httpx(responses={"tiktok.com": (200, html, None)}, captured=captured)
        with patch.object(media_extractor, "httpx", fake_httpx), patch.object(media_extractor, "yt_dlp", None):
            result = extract_media("https://www.tiktok.com/@user/photo/777", timeout=9.0)

        self.assertEqual(captured.get("timeout"), 9.0)
        self.assertEqual(captured["headers"].get("Referer"), "https://www.tiktok.com/")
        self.assertEqual(
            result,
            {
                "type": "slideshow",
                "title": "Tokyo Night Slideshow",
                "images": [
                    "https://cdn.tiktok.com/slide1.jpg",
                    "https://cdn.tiktok.com/slide2.jpg",
                ],
                "audio_url": "https://cdn.tiktok.com/bgm.mp3",
                "error": None,
            },
        )

    def test_extract_slideshow_when_ytdlp_returns_audio_only_on_video_url(self):
        ytdlp_info = {
            "title": "Slideshow Sound",
            "ext": "mp3",
            "vcodec": "none",
            "url": "https://cdn.tiktok.com/sound_only.mp3",
        }
        tikwm_json = {
            "code": 0,
            "data": {
                "title": "Real Photo Slideshow",
                "images": [
                    "https://p16-common-sign.tiktokcdn-us.com/img1.jpeg",
                    "https://p16-common-sign.tiktokcdn-us.com/img2.jpeg",
                ],
                "music": "https://v19-perf.tiktokcdn-us.com/bgm.mp3",
            },
        }
        fake_httpx = _make_fake_httpx(
            responses={
                "tikwm.com": (200, "", tikwm_json),
                "tiktok.com": (200, "<html></html>", None),
            }
        )
        with (
            patch.object(media_extractor, "httpx", fake_httpx),
            patch.object(media_extractor, "yt_dlp", _make_fake_ytdlp(info=ytdlp_info)),
        ):
            result = extract_media("https://www.tiktok.com/@user/video/888", timeout=10.0)

        self.assertEqual(
            result,
            {
                "type": "slideshow",
                "title": "Real Photo Slideshow",
                "images": [
                    "https://p16-common-sign.tiktokcdn-us.com/img1.jpeg",
                    "https://p16-common-sign.tiktokcdn-us.com/img2.jpeg",
                ],
                "audio_url": "https://v19-perf.tiktokcdn-us.com/bgm.mp3",
                "error": None,
            },
        )

    def test_extract_slideshow_via_tikwm_api_when_html_empty(self):
        tikwm_json = {
            "code": 0,
            "data": {
                "title": "API Slideshow",
                "images": ["https://p16-sign.tiktokcdn-us.com/p1.jpeg"],
                "music_info": {"play": "https://v19.tiktokcdn-us.com/m1.mp3"},
            },
        }
        fake_httpx = _make_fake_httpx(
            responses={
                "tikwm.com": (200, "", tikwm_json),
                "tiktok.com": (200, "<html>challenge</html>", None),
            }
        )
        with patch.object(media_extractor, "httpx", fake_httpx), patch.object(media_extractor, "yt_dlp", None):
            result = extract_media("https://www.tiktok.com/@user/photo/999", timeout=11.0)

        self.assertEqual(
            result,
            {
                "type": "slideshow",
                "title": "API Slideshow",
                "images": ["https://p16-sign.tiktokcdn-us.com/p1.jpeg"],
                "audio_url": "https://v19.tiktokcdn-us.com/m1.mp3",
                "error": None,
            },
        )

    def test_extract_slideshow_with_audio_via_ytdlp(self):
        info = {
            "title": "Sunset Photo Dump",
            "images": [
                {"url": "https://cdn.tiktok.com/img1.jpg"},
                {"display_image": {"url_list": ["https://cdn.tiktok.com/img2.webp"]}},
                "https://cdn.tiktok.com/img1.jpg",
            ],
            "formats": [
                {"url": "https://cdn.tiktok.com/audio_low.m4a", "vcodec": "none", "acodec": "aac", "abr": 64},
                {"url": "https://cdn.tiktok.com/audio_hq.mp3", "vcodec": "none", "acodec": "mp3", "abr": "bad-float"},
            ],
        }
        captured = {}
        captured_urls = []
        with (
            patch.object(media_extractor, "httpx", None),
            patch.object(
                media_extractor,
                "yt_dlp",
                _make_fake_ytdlp(info=info, captured_opts=captured, captured_urls=captured_urls),
            ),
        ):
            result = extract_media("https://www.tiktok.com/@user/photo/123456", timeout=12.5)

        self.assertEqual(captured.get("socket_timeout"), 12.5)
        self.assertEqual(captured_urls, ["https://www.tiktok.com/@user/video/123456"])
        self.assertEqual(
            result,
            {
                "type": "slideshow",
                "title": "Sunset Photo Dump",
                "images": [
                    "https://cdn.tiktok.com/img1.jpg",
                    "https://cdn.tiktok.com/img2.webp",
                ],
                "audio_url": "https://cdn.tiktok.com/audio_low.m4a",
                "error": None,
            },
        )

    def test_extract_audio_only(self):
        info = {
            "title": "Original Sound",
            "ext": "mp3",
            "vcodec": "none",
            "url": "https://cdn.tiktok.com/sound.mp3",
        }
        with patch.object(media_extractor, "httpx", None), patch.object(media_extractor, "yt_dlp", _make_fake_ytdlp(info=info)):
            result = extract_media("https://www.tiktok.com/@user/video/111")

        self.assertEqual(
            result,
            {
                "type": "audio_only",
                "title": "Original Sound",
                "images": [],
                "audio_url": "https://cdn.tiktok.com/sound.mp3",
                "error": None,
            },
        )

    def test_extract_video_picks_audio_only_format(self):
        info = {
            "title": "Cool Clip",
            "formats": [
                {"url": "https://cdn.tiktok.com/video.mp4", "vcodec": "h264", "acodec": "aac", "tbr": 800},
                {"url": "https://cdn.tiktok.com/audio.m4a", "vcodec": "none", "acodec": "aac", "abr": 128},
            ],
        }
        with patch.object(media_extractor, "httpx", None), patch.object(media_extractor, "yt_dlp", _make_fake_ytdlp(info=info)):
            result = extract_media("https://www.tiktok.com/@user/video/222")

        self.assertEqual(result["type"], "video")
        self.assertEqual(result["title"], "Cool Clip")
        self.assertEqual(result["images"], [])
        self.assertEqual(result["audio_url"], "https://cdn.tiktok.com/audio.m4a")
        self.assertIsNone(result["error"])

    def test_video_without_audio_stream_returns_none_not_mp4(self):
        info = {
            "title": "Video Only Stream",
            "ext": "mp4",
            "vcodec": "h264",
            "url": "https://cdn.tiktok.com/video.mp4",
            "formats": [
                {"url": "https://cdn.tiktok.com/video.mp4", "vcodec": "h264", "acodec": "aac", "ext": "mp4"},
            ],
        }
        with patch.object(media_extractor, "httpx", None), patch.object(media_extractor, "yt_dlp", _make_fake_ytdlp(info=info)):
            result = extract_media("https://www.tiktok.com/@user/video/223")

        self.assertEqual(result["type"], "video")
        self.assertIsNone(result["audio_url"])

    def test_private_or_deleted_raises_not_found(self):
        for msg in (
            "ERROR: This video is private",
            "HTTP Error 404: Not Found",
            "Video unavailable or has been deleted",
        ):
            with self.subTest(msg=msg):
                with patch.object(media_extractor, "httpx", None), patch.object(media_extractor, "yt_dlp", _make_fake_ytdlp(error=RuntimeError(msg))):
                    with self.assertRaises(MediaNotFoundError):
                        extract_media("https://www.tiktok.com/@user/video/333")

    def test_timeout_raises_media_timeout_error(self):
        for err in (
            socket.timeout("timed out"),
            TimeoutError("request timeout"),
            RuntimeError("Connection timed out while reading"),
        ):
            with self.subTest(err=repr(err)):
                with patch.object(media_extractor, "httpx", None), patch.object(media_extractor, "yt_dlp", _make_fake_ytdlp(error=err)):
                    with self.assertRaises(MediaTimeoutError):
                        extract_media("https://www.tiktok.com/@user/video/444", timeout=5.0)

    def test_upstream_failure_raises_media_upstream_error(self):
        with patch.object(media_extractor, "httpx", None), patch.object(media_extractor, "yt_dlp", _make_fake_ytdlp(error=RuntimeError("HTTP Error 500: Internal Error"))):
            with self.assertRaises(MediaUpstreamError):
                extract_media("https://www.tiktok.com/@user/video/555")

    def test_missing_extractors_raises_media_upstream_error(self):
        with patch.object(media_extractor, "httpx", None), patch.object(media_extractor, "yt_dlp", None):
            with self.assertRaises(MediaUpstreamError):
                extract_media("https://www.tiktok.com/@user/video/666")


if __name__ == "__main__":
    unittest.main()
