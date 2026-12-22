"""Unit tests for backend.url_resolver (100% mocked, no real network calls)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend import url_resolver
from backend.url_resolver import InvalidTikTokURLError, MAX_REDIRECTS, resolve_tiktok_url


def _make_mock_httpx(head_response=None, get_response=None, side_effect=None):
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    if side_effect is not None:
        client.head.side_effect = side_effect
    else:
        client.head.return_value = head_response
    if get_response is not None:
        client.get.return_value = get_response

    mock_httpx = SimpleNamespace(Client=MagicMock(return_value=client))
    return mock_httpx, client


class TestResolveTikTokURL(unittest.TestCase):
    def test_full_video_url(self):
        url = "https://www.tiktok.com/@creator/video/7123456789012345678?is_from_webapp=1"
        result = resolve_tiktok_url(url)
        self.assertEqual(
            result,
            {
                "resolved_url": url,
                "media_id": "7123456789012345678",
                "kind": "video",
            },
        )

    def test_full_photo_url(self):
        url = "https://m.tiktok.com/@creator/photo/7987654321098765432/"
        result = resolve_tiktok_url(url)
        self.assertEqual(
            result,
            {
                "resolved_url": url,
                "media_id": "7987654321098765432",
                "kind": "photo",
            },
        )

    def test_short_link_redirect_vt(self):
        final = "https://www.tiktok.com/@creator/video/7222333444555666777"
        mock_httpx, client = _make_mock_httpx(
            head_response=SimpleNamespace(status_code=200, url=final)
        )
        with patch.object(url_resolver, "httpx", mock_httpx):
            result = resolve_tiktok_url("https://vt.tiktok.com/ZS1234567/", timeout=7.5)

        self.assertEqual(
            result,
            {
                "resolved_url": final,
                "media_id": "7222333444555666777",
                "kind": "video",
            },
        )
        mock_httpx.Client.assert_called_once_with(
            follow_redirects=True,
            max_redirects=MAX_REDIRECTS,
            timeout=7.5,
            headers={"User-Agent": url_resolver._USER_AGENT},
        )
        client.head.assert_called_once_with("https://vt.tiktok.com/ZS1234567/")

    def test_www_t_short_link_and_head_without_media_fallback_to_get(self):
        final = "https://www.tiktok.com/@creator/video/7444555666777888999"
        mock_httpx, client = _make_mock_httpx(
            head_response=SimpleNamespace(status_code=200, url="https://www.tiktok.com/t/ZT8123456/"),
            get_response=SimpleNamespace(status_code=200, url=final),
        )
        with patch.object(url_resolver, "httpx", mock_httpx):
            result = resolve_tiktok_url("https://www.tiktok.com/t/ZT8123456/")

        self.assertEqual(
            result,
            {
                "resolved_url": final,
                "media_id": "7444555666777888999",
                "kind": "video",
            },
        )
        client.head.assert_called_once_with("https://www.tiktok.com/t/ZT8123456/")
        client.get.assert_called_once_with("https://www.tiktok.com/t/ZT8123456/")

    def test_mobile_v_paths_normalized_to_video(self):
        for url, expected_id in [
            ("https://m.tiktok.com/v/7555666777888999000", "7555666777888999000"),
            ("https://m.tiktok.com/v/7555666777888999001.html?u_code=1", "7555666777888999001"),
        ]:
            with self.subTest(url=url):
                result = resolve_tiktok_url(url)
                self.assertEqual(
                    result,
                    {
                        "resolved_url": url,
                        "media_id": expected_id,
                        "kind": "video",
                    },
                )

    def test_short_link_redirect_vm_405_fallback_to_get(self):
        final = "https://www.tiktok.com/@creator/photo/7333444555666777888"
        mock_httpx, client = _make_mock_httpx(
            head_response=SimpleNamespace(status_code=405, url="https://vm.tiktok.com/ZM999/"),
            get_response=SimpleNamespace(status_code=200, url=final),
        )
        with patch.object(url_resolver, "httpx", mock_httpx):
            result = resolve_tiktok_url("https://vm.tiktok.com/ZM999/")

        self.assertEqual(result["kind"], "photo")
        self.assertEqual(result["media_id"], "7333444555666777888")
        client.get.assert_called_once_with("https://vm.tiktok.com/ZM999/")

    def test_short_link_redirect_to_disallowed_host_rejected(self):
        mock_httpx, _ = _make_mock_httpx(
            head_response=SimpleNamespace(
                status_code=200,
                url="https://tiktok.com.evil.com/@creator/video/7123456789012345678",
            )
        )
        with patch.object(url_resolver, "httpx", mock_httpx):
            with self.assertRaises(InvalidTikTokURLError):
                resolve_tiktok_url("https://vt.tiktok.com/ZSbad/")

    def test_short_link_redirect_failure_raises_invalid_error(self):
        mock_httpx, _ = _make_mock_httpx(side_effect=RuntimeError("Too many redirects"))
        with patch.object(url_resolver, "httpx", mock_httpx):
            with self.assertRaises(InvalidTikTokURLError):
                resolve_tiktok_url("https://vt.tiktok.com/ZSloop/")

    def test_short_link_without_httpx_raises_invalid_error(self):
        with patch.object(url_resolver, "httpx", None):
            with self.assertRaises(InvalidTikTokURLError):
                resolve_tiktok_url("https://vt.tiktok.com/ZSnohttpx/")

    def test_spoofed_domains_rejected(self):
        bad_urls = [
            "https://not-tiktok.com/@creator/video/7123456789012345678",
            "https://tiktok.com.evil.com/@creator/video/7123456789012345678",
            "https://evil-tiktok.com/@creator/video/7123456789012345678",
            "https://sub.www.tiktok.com/@creator/video/7123456789012345678",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(InvalidTikTokURLError):
                    resolve_tiktok_url(bad)

    def test_wrong_scheme_rejected(self):
        for bad in [
            "ftp://www.tiktok.com/@creator/video/7123456789012345678",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "www.tiktok.com/@creator/video/7123456789012345678",
        ]:
            with self.subTest(url=bad):
                with self.assertRaises(InvalidTikTokURLError):
                    resolve_tiktok_url(bad)

    def test_missing_or_non_numeric_id_rejected(self):
        for bad in [
            "",
            "   ",
            "https://www.tiktok.com/@creator",
            "https://www.tiktok.com/@creator/video/",
            "https://www.tiktok.com/@creator/video/notanumber",
            "https://www.tiktok.com/@creator/video/123abc",
            "https://www.tiktok.com/@creator/live/123456789",
        ]:
            with self.subTest(url=bad):
                with self.assertRaises(InvalidTikTokURLError):
                    resolve_tiktok_url(bad)


if __name__ == "__main__":
    unittest.main()
