"""TikTok media extractor using httpx (HTML rehydration + tikwm fallback) and yt-dlp."""

from __future__ import annotations

import json
import re
import socket
from typing import Any

try:
    import httpx
except ImportError:  # pragma: no cover - depends on runtime environment
    httpx = None

try:
    import yt_dlp
except ImportError:  # pragma: no cover - depends on runtime environment
    yt_dlp = None

_AUDIO_EXTS = {"mp3", "m4a", "aac", "opus", "ogg", "wav", "flac"}
_IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "heic", "avif"}
_NOT_FOUND_MARKERS = (
    "private",
    "deleted",
    "removed",
    "not available",
    "unavailable",
    "not found",
    "404",
    "does not exist",
)
_TIMEOUT_MARKERS = ("timed out", "timeout")

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.tiktok.com/",
}

_REHYDRATION_RE = re.compile(
    r'<script[^>]+id=["\'](__UNIVERSAL_DATA_FOR_REHYDRATION__|SIGI_STATE)["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)


class MediaNotFoundError(Exception):
    """Raised when TikTok media is private, deleted, or otherwise unavailable (HTTP 404)."""


class MediaTimeoutError(Exception):
    """Raised when extracting TikTok media exceeds the configured timeout (HTTP 504)."""


class MediaUpstreamError(Exception):
    """Raised when an upstream or extraction error occurs (HTTP 502)."""


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _classify_error(exc: Exception) -> Exception:
    if isinstance(exc, (MediaNotFoundError, MediaTimeoutError, MediaUpstreamError)):
        return exc
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return MediaTimeoutError(f"Media extraction timed out: {exc}")
    if httpx is not None and isinstance(exc, getattr(httpx, "TimeoutException", ())):
        return MediaTimeoutError(f"Media extraction timed out: {exc}")

    message = str(exc) or exc.__class__.__name__
    lowered = message.lower()
    if any(marker in lowered for marker in _TIMEOUT_MARKERS):
        return MediaTimeoutError(f"Media extraction timed out: {message}")
    if any(marker in lowered for marker in _NOT_FOUND_MARKERS):
        return MediaNotFoundError(f"Media unavailable or deleted: {message}")
    return MediaUpstreamError(f"Media extraction failed: {message}")


def _is_http_url(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def _dedupe_urls(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        if _is_http_url(url) and url not in seen:
            seen.add(url)
            result.append(url)
    return result


def _extract_images(info: dict[str, Any]) -> list[str]:
    urls: list[str] = []

    raw_images = info.get("images")
    if isinstance(raw_images, list):
        for item in raw_images:
            if isinstance(item, str):
                urls.append(item)
            elif isinstance(item, dict):
                if _is_http_url(item.get("url")):
                    urls.append(item["url"])
                elif isinstance(item.get("url_list"), list) and item["url_list"]:
                    urls.append(item["url_list"][0])
                elif isinstance(item.get("display_image"), dict):
                    url_list = item["display_image"].get("url_list")
                    if isinstance(url_list, list) and url_list:
                        urls.append(url_list[0])
                elif isinstance(item.get("imageURL"), dict):
                    url_list = item["imageURL"].get("urlList")
                    if isinstance(url_list, list) and url_list:
                        urls.append(url_list[0])

    if not urls and isinstance(info.get("entries"), list):
        for entry in info["entries"]:
            if not isinstance(entry, dict):
                continue
            ext = str(entry.get("ext") or "").lower()
            if ext in _IMAGE_EXTS and _is_http_url(entry.get("url")):
                urls.append(entry["url"])
            elif isinstance(entry.get("images"), list):
                urls.extend(_extract_images(entry))

    return _dedupe_urls(urls)


def _extract_audio_url(info: dict[str, Any]) -> str | None:
    formats = info.get("formats")
    if isinstance(formats, list):
        audio_only = [
            f
            for f in formats
            if isinstance(f, dict)
            and _is_http_url(f.get("url"))
            and (
                f.get("vcodec") == "none"
                or str(f.get("ext") or "").lower() in _AUDIO_EXTS
            )
            and f.get("acodec") != "none"
        ]
        if audio_only:
            best = max(
                audio_only,
                key=lambda f: (
                    _safe_float(f.get("abr")),
                    _safe_float(f.get("tbr")),
                    _safe_float(f.get("quality")),
                ),
            )
            return best["url"]

    if _is_http_url(info.get("audio_url")):
        return info["audio_url"]

    top_url = info.get("url")
    if _is_http_url(top_url):
        ext = str(info.get("ext") or "").lower()
        vcodec = info.get("vcodec")
        if ext in _AUDIO_EXTS or vcodec == "none":
            return top_url

    return None


def _has_video_stream(info: dict[str, Any]) -> bool:
    formats = info.get("formats")
    if isinstance(formats, list) and formats:
        return any(
            isinstance(f, dict)
            and _is_http_url(f.get("url"))
            and f.get("vcodec") not in (None, "none")
            and str(f.get("ext") or "").lower() not in _AUDIO_EXTS | _IMAGE_EXTS
            for f in formats
        )
    vcodec = info.get("vcodec")
    ext = str(info.get("ext") or "").lower()
    if vcodec == "none" or ext in _AUDIO_EXTS or ext in _IMAGE_EXTS:
        return False
    return _is_http_url(info.get("url"))


def _find_item_struct_recursive(node: Any) -> dict[str, Any] | None:
    if isinstance(node, dict):
        if isinstance(node.get("itemStruct"), dict) and node["itemStruct"]:
            return node["itemStruct"]
        if isinstance(node.get("imagePost"), dict):
            return node
        for val in node.values():
            found = _find_item_struct_recursive(val)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_item_struct_recursive(item)
            if found is not None:
                return found
    return None


def _parse_item_struct_from_html(html: str) -> dict[str, Any] | None:
    for match in _REHYDRATION_RE.finditer(html):
        script_id, raw_json = match.group(1), match.group(2).strip()
        if not raw_json:
            continue
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue

        if script_id.upper() == "__UNIVERSAL_DATA_FOR_REHYDRATION__":
            scope = data.get("__DEFAULT_SCOPE__") or {}
            if isinstance(scope, dict):
                for detail in scope.values():
                    if not isinstance(detail, dict):
                        continue
                    status_msg = str(detail.get("statusMsg") or "")
                    if status_msg and any(m in status_msg.lower() for m in _NOT_FOUND_MARKERS):
                        raise MediaNotFoundError(f"Media unavailable or deleted: {status_msg}")
            found = _find_item_struct_recursive(scope or data)
            if found is not None:
                return found
        else:
            item_module = data.get("ItemModule")
            if isinstance(item_module, dict) and item_module:
                first_item = next(iter(item_module.values()), None)
                if isinstance(first_item, dict) and first_item:
                    return first_item
    return None


def _extract_via_html(resolved_url: str, timeout: float) -> dict[str, Any] | None:
    if httpx is None:
        return None

    with httpx.Client(headers=_BROWSER_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = client.get(resolved_url)

    if resp.status_code == 404:
        raise MediaNotFoundError("TikTok media returned HTTP 404.")
    if resp.status_code >= 400:
        raise MediaUpstreamError(f"TikTok page returned HTTP {resp.status_code}.")

    item_struct = _parse_item_struct_from_html(resp.text)
    if not item_struct:
        return None

    title = str(item_struct.get("desc") or item_struct.get("title") or "tiktok-media").strip() or "tiktok-media"

    raw_images = (item_struct.get("imagePost") or {}).get("images") or []
    images: list[str] = []
    if isinstance(raw_images, list):
        for img in raw_images:
            if not isinstance(img, dict):
                continue
            url_list = (img.get("imageURL") or {}).get("urlList") or (img.get("displayImage") or {}).get("urlList") or []
            if isinstance(url_list, list) and url_list and _is_http_url(url_list[0]):
                images.append(url_list[0])
    images = _dedupe_urls(images)

    music_url = (item_struct.get("music") or {}).get("playUrl")
    audio_url = music_url if _is_http_url(music_url) else None

    video_obj = item_struct.get("video") or {}
    has_video = bool(
        isinstance(video_obj, dict)
        and (_is_http_url(video_obj.get("playAddr")) or _is_http_url(video_obj.get("downloadAddr")))
    )

    if images:
        media_type = "slideshow"
    elif has_video:
        media_type = "video"
    elif audio_url:
        media_type = "audio_only"
    else:
        return None

    return {
        "type": media_type,
        "title": title,
        "images": images,
        "audio_url": audio_url,
        "error": None,
    }


def _extract_via_tikwm(resolved_url: str, timeout: float) -> dict[str, Any] | None:
    if httpx is None:
        return None

    with httpx.Client(headers=_BROWSER_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = client.get("https://www.tikwm.com/api/", params={"url": resolved_url, "hd": 1})

    if resp.status_code == 404:
        raise MediaNotFoundError("TikTok media returned HTTP 404.")
    if resp.status_code >= 400:
        raise MediaUpstreamError(f"TikTok API fallback returned HTTP {resp.status_code}.")

    try:
        payload = resp.json()
    except ValueError:
        return None

    if not isinstance(payload, dict):
        return None

    if payload.get("code") != 0:
        msg = str(payload.get("msg") or "")
        if msg and any(m in msg.lower() for m in _NOT_FOUND_MARKERS):
            raise MediaNotFoundError(f"Media unavailable or deleted: {msg}")
        return None

    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    title = str(data.get("title") or "tiktok-media").strip() or "tiktok-media"
    raw_images = data.get("images")
    images = _dedupe_urls(raw_images) if isinstance(raw_images, list) else []

    music_info = data.get("music_info") if isinstance(data.get("music_info"), dict) else {}
    music_url = data.get("music") or music_info.get("play")
    audio_url = music_url if _is_http_url(music_url) else None

    has_video = any(_is_http_url(data.get(k)) for k in ("hdplay", "play", "wmplay"))

    if images:
        media_type = "slideshow"
    elif has_video:
        media_type = "video"
    elif audio_url:
        media_type = "audio_only"
    else:
        return None

    return {
        "type": media_type,
        "title": title,
        "images": images,
        "audio_url": audio_url,
        "error": None,
    }


def _extract_html_or_api(resolved_url: str, timeout: float) -> dict[str, Any] | None:
    html_result = _extract_via_html(resolved_url, timeout)
    if html_result is not None:
        return html_result
    return _extract_via_tikwm(resolved_url, timeout)


def _extract_via_ytdlp(resolved_url: str, timeout: float) -> dict[str, Any]:
    if yt_dlp is None:
        raise MediaUpstreamError(
            "yt-dlp is not installed. Install yt-dlp or httpx to enable TikTok media extraction."
        )

    target_url = re.sub(r"/photo/(\d+)", r"/video/\1", resolved_url)
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": timeout,
        "retries": 1,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(target_url, download=False)

    if not isinstance(info, dict):
        raise MediaUpstreamError("Extractor returned empty or invalid metadata.")

    title = str(info.get("title") or info.get("description") or "tiktok-media").strip() or "tiktok-media"
    images = _extract_images(info)
    audio_url = _extract_audio_url(info)

    if images:
        media_type = "slideshow"
    elif audio_url and not _has_video_stream(info):
        media_type = "audio_only"
    elif _has_video_stream(info) or audio_url:
        media_type = "video"
    else:
        raise MediaNotFoundError("No downloadable media found for this TikTok URL.")

    return {
        "type": media_type,
        "title": title,
        "images": images,
        "audio_url": audio_url,
        "error": None,
    }


def extract_media(resolved_url: str, timeout: float = 15.0) -> dict[str, Any]:
    """Extract media metadata and direct no-watermark URLs from a resolved TikTok URL."""
    if not isinstance(resolved_url, str) or not resolved_url.strip():
        raise MediaUpstreamError("Missing resolved TikTok URL.")
    if httpx is None and yt_dlp is None:
        raise MediaUpstreamError(
            "Neither httpx nor yt-dlp is installed. Install them to enable TikTok media extraction."
        )

    is_photo = "/photo/" in resolved_url
    try:
        if is_photo and httpx is not None:
            result = _extract_html_or_api(resolved_url, timeout)
            if result is not None:
                return result

        if yt_dlp is not None:
            try:
                ydl_result = _extract_via_ytdlp(resolved_url, timeout)
                # yt-dlp often reports a TikTok photo slideshow as audio_only on /video/<id>;
                # verify via HTML/API before returning audio_only.
                if ydl_result["type"] == "audio_only" and httpx is not None and not is_photo:
                    fallback = _extract_html_or_api(resolved_url, timeout)
                    if fallback is not None and fallback["images"]:
                        return fallback
                return ydl_result
            except (MediaNotFoundError, MediaTimeoutError):
                raise
            except Exception as ydl_exc:
                if httpx is not None and not is_photo:
                    fallback = _extract_html_or_api(resolved_url, timeout)
                    if fallback is not None:
                        return fallback
                raise ydl_exc

        if httpx is not None:
            result = _extract_html_or_api(resolved_url, timeout)
            if result is not None:
                return result
            raise MediaNotFoundError("No downloadable media found in TikTok page.")

        raise MediaUpstreamError("No media extractor available.")
    except Exception as exc:
        raise _classify_error(exc) from exc
