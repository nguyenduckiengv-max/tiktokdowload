import io
import os
import tempfile
import unittest
import zipfile
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend.media_extractor import (
    MediaNotFoundError,
    MediaTimeoutError,
    MediaUpstreamError,
)
from backend.server import app
from backend.url_resolver import InvalidTikTokURLError


def _mock_stream_response(status_code=200, content=b"data", headers=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.is_redirect = status_code in (301, 302, 303, 307, 308)
    resp.headers = headers or {}
    resp.iter_bytes.return_value = [content]
    if status_code >= 400 and status_code != 404:
        import httpx

        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "upstream error", request=MagicMock(), response=resp
        )
    else:
        resp.raise_for_status.return_value = None
    ctx = MagicMock()
    ctx.__enter__.return_value = resp
    ctx.__exit__.return_value = False
    return ctx


def _mock_httpx_client(responses):
    client = MagicMock()
    client.stream.side_effect = responses
    ctx = MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False
    return ctx


class TestServer(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_extract_invalid_url_returns_400_with_error(self):
        with patch(
            "backend.server.resolve_tiktok_url",
            side_effect=InvalidTikTokURLError("Unsupported domain"),
        ):
            resp = self.client.post(
                "/api/extract", json={"url": "https://example.com/not-tiktok"}
            )
        self.assertEqual(resp.status_code, 400)
        data = resp.json()
        self.assertEqual(
            set(data.keys()), {"type", "title", "images", "audio_url", "error"}
        )
        self.assertIsNone(data["type"])
        self.assertIn("Unsupported domain", data["error"])

    def test_extract_empty_url_returns_400(self):
        resp = self.client.post("/api/extract", json={"url": "   "})
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(resp.json().get("error"))

    def test_extract_missing_body_returns_400(self):
        resp = self.client.post(
            "/api/extract",
            content=b"not-json",
            headers={"content-type": "application/json"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(resp.json().get("error"))

    def test_extract_valid_slideshow_returns_200_contract(self):
        payload = {
            "type": "slideshow",
            "title": "Sample Slideshow",
            "images": [
                "https://p16-sign.tiktokcdn.com/img1.jpg",
                "https://p16-sign.tiktokcdn.com/img2.jpg",
            ],
            "audio_url": "https://v16.tiktokcdn.com/audio.mp3",
            "error": None,
        }
        with patch(
            "backend.server.resolve_tiktok_url",
            return_value={
                "resolved_url": "https://www.tiktok.com/@u/photo/123",
                "media_id": "123",
                "kind": "photo",
            },
        ), patch("backend.server.extract_media", return_value=payload):
            resp = self.client.post(
                "/api/extract", json={"url": "https://vt.tiktok.com/abc/"}
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), payload)

    def test_extract_error_status_mapping(self):
        cases = [
            (MediaNotFoundError("Private post"), 404),
            (MediaTimeoutError("Upstream timed out"), 504),
            (MediaUpstreamError("Extractor failed"), 502),
        ]
        for exc, expected_status in cases:
            with self.subTest(expected_status=expected_status):
                with patch(
                    "backend.server.resolve_tiktok_url",
                    return_value={
                        "resolved_url": "https://www.tiktok.com/@u/video/123",
                        "media_id": "123",
                        "kind": "video",
                    },
                ), patch("backend.server.extract_media", side_effect=exc):
                    resp = self.client.post(
                        "/api/extract",
                        json={"url": "https://www.tiktok.com/@u/video/123"},
                    )
                self.assertEqual(resp.status_code, expected_status)
                data = resp.json()
                self.assertEqual(
                    set(data.keys()), {"type", "title", "images", "audio_url", "error"}
                )
                self.assertEqual(data["error"], str(exc))

    def test_download_invalid_mode_returns_400(self):
        resp = self.client.get(
            "/api/download",
            params={"mode": "invalid", "url": "https://v16.tiktokcdn.com/a.mp3"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(resp.json().get("error"))

    def test_download_ssrf_blocked_hosts_return_400(self):
        blocked = [
            "http://127.0.0.1/secret",
            "http://localhost:8000/api/extract",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "https://evil.example.com/file.mp3",
            "file:///etc/passwd",
        ]
        for bad_url in blocked:
            with self.subTest(url=bad_url):
                resp = self.client.get(
                    "/api/download", params={"mode": "mp3", "url": bad_url}
                )
                self.assertEqual(resp.status_code, 400)
                self.assertTrue(resp.json().get("error"))

    def test_download_mp3_streams_and_cleans_tempfile(self):
        created_paths = []
        real_mkstemp = tempfile.mkstemp

        def track_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, **kwargs)
            created_paths.append(path)
            return fd, path

        mock_client = _mock_httpx_client(
            [_mock_stream_response(200, b"ID3fake-mp3", {"content-type": "audio/mpeg"})]
        )
        with patch("backend.server.tempfile.mkstemp", side_effect=track_mkstemp), patch(
            "backend.server.httpx.Client", return_value=mock_client
        ):
            resp = self.client.get(
                "/api/download",
                params={
                    "mode": "mp3",
                    "url": "https://v16.tiktokcdn.com/audio.mp3",
                    "title": "My Audio!",
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"ID3fake-mp3")
        self.assertIn("audio/mpeg", resp.headers.get("content-type", ""))
        self.assertIn("My-Audio.mp3", resp.headers.get("content-disposition", ""))
        self.assertTrue(created_paths)
        for path in created_paths:
            self.assertFalse(os.path.exists(path), f"Temp file not deleted: {path}")

    def test_download_img_streams_and_cleans_tempfile(self):
        created_paths = []
        real_mkstemp = tempfile.mkstemp

        def track_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, **kwargs)
            created_paths.append(path)
            return fd, path

        mock_client = _mock_httpx_client(
            [_mock_stream_response(200, b"webp-bytes", {"content-type": "image/webp"})]
        )
        with patch("backend.server.tempfile.mkstemp", side_effect=track_mkstemp), patch(
            "backend.server.httpx.Client", return_value=mock_client
        ):
            resp = self.client.get(
                "/api/download",
                params={
                    "mode": "img",
                    "url": "https://api.tiktokv.com/image/1.webp",
                    "title": "Slide-1",
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"webp-bytes")
        self.assertIn("image/webp", resp.headers.get("content-type", ""))
        self.assertIn("Slide-1.webp", resp.headers.get("content-disposition", ""))
        self.assertTrue(created_paths)
        for path in created_paths:
            self.assertFalse(os.path.exists(path), f"Temp file not deleted: {path}")

    def test_download_size_cap_returns_502_and_cleans_tempfile(self):
        created_paths = []
        real_mkstemp = tempfile.mkstemp

        def track_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, **kwargs)
            created_paths.append(path)
            return fd, path

        mock_client = _mock_httpx_client(
            [_mock_stream_response(200, b"x" * 100, {"content-type": "audio/mpeg"})]
        )
        with patch("backend.server.MAX_FILE_BYTES", 50), patch(
            "backend.server.tempfile.mkstemp", side_effect=track_mkstemp
        ), patch("backend.server.httpx.Client", return_value=mock_client):
            resp = self.client.get(
                "/api/download",
                params={
                    "mode": "mp3",
                    "url": "https://v16.tiktokcdn.com/audio.mp3",
                },
            )
        self.assertEqual(resp.status_code, 502)
        data = resp.json()
        self.assertEqual(
            set(data.keys()), {"type", "title", "images", "audio_url", "error"}
        )
        self.assertTrue(data.get("error"))
        self.assertTrue(created_paths)
        for path in created_paths:
            self.assertFalse(os.path.exists(path), f"Temp file not deleted: {path}")

    def test_download_zip_unexpected_error_cleans_tempfile_and_returns_502(self):
        created_paths = []
        real_mkstemp = tempfile.mkstemp

        def track_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, **kwargs)
            created_paths.append(path)
            return fd, path

        with patch("backend.server.tempfile.mkstemp", side_effect=track_mkstemp), patch(
            "backend.server._download_with_redirects",
            side_effect=OSError("disk error"),
        ):
            resp = self.client.get(
                "/api/download",
                params={
                    "mode": "zip",
                    "url": "https://p16.tiktokcdn.com/1.jpg",
                },
            )
        self.assertEqual(resp.status_code, 502)
        data = resp.json()
        self.assertEqual(
            set(data.keys()), {"type", "title", "images", "audio_url", "error"}
        )
        self.assertIn("disk error", data["error"])
        self.assertTrue(created_paths)
        for path in created_paths:
            self.assertFalse(os.path.exists(path), f"Temp file not deleted: {path}")

    def test_download_zip_from_tiktok_page_and_cleans_tempfiles(self):
        created_paths = []
        real_mkstemp = tempfile.mkstemp

        def track_mkstemp(*args, **kwargs):
            fd, path = real_mkstemp(*args, **kwargs)
            created_paths.append(path)
            return fd, path

        mock_client = _mock_httpx_client(
            [
                _mock_stream_response(200, b"img1bytes", {"content-type": "image/jpeg"}),
                _mock_stream_response(200, b"img2bytes", {"content-type": "image/png"}),
            ]
        )
        with patch("backend.server.tempfile.mkstemp", side_effect=track_mkstemp), patch(
            "backend.server.resolve_tiktok_url",
            return_value={
                "resolved_url": "https://www.tiktok.com/@u/photo/999",
                "media_id": "999",
                "kind": "photo",
            },
        ), patch(
            "backend.server.extract_media",
            return_value={
                "type": "slideshow",
                "title": "Album",
                "images": [
                    "https://p16.tiktokcdn.com/1.jpg",
                    "https://p16.tiktokcdn.com/2.png",
                ],
                "audio_url": None,
                "error": None,
            },
        ), patch("backend.server.httpx.Client", return_value=mock_client):
            resp = self.client.get(
                "/api/download",
                params={
                    "mode": "zip",
                    "url": "https://www.tiktok.com/@u/photo/999",
                    "title": "Album",
                },
            )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("application/zip", resp.headers.get("content-type", ""))
        self.assertIn("Album.zip", resp.headers.get("content-disposition", ""))
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            names = sorted(zf.namelist())
            self.assertEqual(names, ["Album_01.jpg", "Album_02.png"])
            self.assertEqual(zf.read("Album_01.jpg"), b"img1bytes")
            self.assertEqual(zf.read("Album_02.png"), b"img2bytes")
        self.assertTrue(created_paths)
        for path in created_paths:
            self.assertFalse(os.path.exists(path), f"Temp file not deleted: {path}")


if __name__ == "__main__":
    unittest.main()
