from __future__ import annotations

import ipaddress
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from backend.media_extractor import (
    MediaNotFoundError,
    MediaTimeoutError,
    MediaUpstreamError,
    extract_media,
)
from backend.url_resolver import InvalidTikTokURLError, resolve_tiktok_url

ALLOWED_DOWNLOAD_DOMAINS = (
    "tiktok.com",
    "tiktokv.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tikcdn.io",
    "musical.ly",
    "byteoversea.com",
    "ibytedtos.com",
    "ibyteimg.com",
    "ttwstatic.com",
    "tikwm.com",
)
TIKTOK_PAGE_HOSTS = {
    "tiktok.com",
    "www.tiktok.com",
    "vt.tiktok.com",
    "vm.tiktok.com",
    "m.tiktok.com",
}
CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
DEFAULT_DOWNLOAD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.tiktok.com/",
}
MAX_REDIRECTS = 5
DOWNLOAD_TIMEOUT = 30.0
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_ZIP_BYTES = 150 * 1024 * 1024
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="TikTok Media Downloader")


def _error_payload(message: str) -> dict:
    return {
        "type": None,
        "title": "",
        "images": [],
        "audio_url": None,
        "error": message,
    }


def _json_error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=_error_payload(message))


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    msg = "; ".join(err.get("msg", "Invalid request") for err in exc.errors())
    return _json_error(400, msg or "Invalid request parameters")


def _sanitize_filename(title: Optional[str], default: str = "tiktok-media") -> str:
    if not title:
        return default
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", title.strip()).strip("-._")
    return cleaned[:64] or default


def _is_allowed_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    if not host or host == "localhost" or host.endswith((".localhost", ".local")):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return any(
        host == domain or host.endswith(f".{domain}")
        for domain in ALLOWED_DOWNLOAD_DOMAINS
    )


def _validate_download_url(raw_url: Optional[str]) -> str:
    if not raw_url or not isinstance(raw_url, str):
        raise ValueError("Missing download URL")
    url = raw_url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http/https URLs are allowed")
    host = parsed.hostname or ""
    if not _is_allowed_host(host):
        raise ValueError(f"Host is not allowed: {host or 'unknown'}")
    return url


def _cleanup_file(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _image_extension(url: str, content_type: str) -> str:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in CONTENT_TYPE_EXT:
        return CONTENT_TYPE_EXT[mime]
    ext = Path(urlparse(url).path).suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        return ext
    return ".jpg"


def _download_with_redirects(
    url: str,
    *,
    suffix: str,
    timeout: float = DOWNLOAD_TIMEOUT,
    max_bytes: int = MAX_FILE_BYTES,
) -> tuple[str, str, int]:
    current = _validate_download_url(url)
    fd, tmp_path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            headers=DEFAULT_DOWNLOAD_HEADERS,
        ) as client:
            for _ in range(MAX_REDIRECTS + 1):
                with client.stream("GET", current) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise MediaUpstreamError("Redirect missing Location header")
                        current = _validate_download_url(urljoin(current, location))
                        continue
                    if resp.status_code == 404:
                        raise MediaNotFoundError("Media file not found")
                    resp.raise_for_status()

                    content_length = resp.headers.get("content-length")
                    if content_length:
                        try:
                            if int(content_length) > max_bytes:
                                raise MediaUpstreamError("Media file exceeds size limit")
                        except ValueError:
                            pass

                    content_type = resp.headers.get("content-type", "")
                    written = 0
                    with open(tmp_path, "wb") as out:
                        for chunk in resp.iter_bytes():
                            written += len(chunk)
                            if written > max_bytes:
                                raise MediaUpstreamError("Media file exceeds size limit")
                            out.write(chunk)
                    return tmp_path, content_type, written
            raise MediaUpstreamError("Too many redirects while downloading media")
    except Exception:
        _cleanup_file(tmp_path)
        raise


@app.post("/api/extract")
async def api_extract(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except (ValueError, TypeError):
        return _json_error(400, "Invalid JSON body")

    if not isinstance(body, dict):
        return _json_error(400, "Request body must be a JSON object")

    raw_url = body.get("url")
    if not isinstance(raw_url, str) or not raw_url.strip():
        return _json_error(400, "URL must not be empty")

    try:
        resolved = await run_in_threadpool(resolve_tiktok_url, raw_url.strip())
    except InvalidTikTokURLError as exc:
        return _json_error(400, str(exc))
    except Exception as exc:
        return _json_error(502, f"Failed to resolve URL: {exc}")

    try:
        result = await run_in_threadpool(extract_media, resolved["resolved_url"])
    except MediaNotFoundError as exc:
        return _json_error(404, str(exc))
    except MediaTimeoutError as exc:
        return _json_error(504, str(exc))
    except MediaUpstreamError as exc:
        return _json_error(502, str(exc))
    except Exception as exc:
        return _json_error(502, f"Failed to extract media: {exc}")

    return JSONResponse(
        status_code=200,
        content={
            "type": result.get("type"),
            "title": result.get("title") or "",
            "images": list(result.get("images") or []),
            "audio_url": result.get("audio_url"),
            "error": result.get("error"),
        },
    )


@app.get("/api/download")
def api_download(
    mode: Optional[str] = Query(default=None),
    url: Optional[str] = Query(default=None),
    title: Optional[str] = Query(default=None),
):
    if mode not in ("mp3", "zip", "img"):
        return _json_error(400, "Invalid mode; expected 'mp3', 'zip', or 'img'")

    try:
        safe_url = _validate_download_url(url)
    except ValueError as exc:
        return _json_error(400, str(exc))

    slug = _sanitize_filename(title)

    if mode in ("mp3", "img"):
        suffix = ".mp3" if mode == "mp3" else ".img"
        try:
            tmp_path, content_type, _ = _download_with_redirects(
                safe_url, suffix=suffix, max_bytes=MAX_FILE_BYTES
            )
        except ValueError as exc:
            return _json_error(400, str(exc))
        except MediaNotFoundError as exc:
            return _json_error(404, str(exc))
        except httpx.TimeoutException:
            return _json_error(504, "Timed out while downloading media")
        except Exception as exc:
            return _json_error(502, f"Failed to download media: {exc}")

        if mode == "mp3":
            return FileResponse(
                tmp_path,
                media_type="audio/mpeg",
                filename=f"{slug}.mp3",
                background=BackgroundTask(_cleanup_file, tmp_path),
            )

        mime = content_type.split(";", 1)[0].strip().lower()
        media_type = mime if mime.startswith("image/") else "image/jpeg"
        ext = _image_extension(safe_url, content_type)
        return FileResponse(
            tmp_path,
            media_type=media_type,
            filename=f"{slug}{ext}",
            background=BackgroundTask(_cleanup_file, tmp_path),
        )

    # mode == "zip"
    host = (urlparse(safe_url).hostname or "").lower().rstrip(".")
    if host in TIKTOK_PAGE_HOSTS:
        try:
            resolved = resolve_tiktok_url(safe_url)
            extracted = extract_media(resolved["resolved_url"])
        except InvalidTikTokURLError as exc:
            return _json_error(400, str(exc))
        except MediaNotFoundError as exc:
            return _json_error(404, str(exc))
        except MediaTimeoutError as exc:
            return _json_error(504, str(exc))
        except Exception as exc:
            return _json_error(502, f"Failed to extract images: {exc}")
        image_urls = list(extracted.get("images") or [])
    else:
        image_urls = [safe_url]

    if not image_urls:
        return _json_error(404, "No images found to package")

    fd, zip_path = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    try:
        total_bytes = 0
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, img_url in enumerate(image_urls, start=1):
                remaining = MAX_ZIP_BYTES - total_bytes
                if remaining <= 0:
                    raise MediaUpstreamError("ZIP archive exceeds size limit")
                img_path, content_type, size = _download_with_redirects(
                    img_url,
                    suffix=".img",
                    max_bytes=min(MAX_FILE_BYTES, remaining),
                )
                total_bytes += size
                try:
                    ext = _image_extension(img_url, content_type)
                    zf.write(img_path, arcname=f"{slug}_{idx:02d}{ext}")
                finally:
                    _cleanup_file(img_path)
    except ValueError as exc:
        _cleanup_file(zip_path)
        return _json_error(400, str(exc))
    except MediaNotFoundError as exc:
        _cleanup_file(zip_path)
        return _json_error(404, str(exc))
    except httpx.TimeoutException:
        _cleanup_file(zip_path)
        return _json_error(504, "Timed out while downloading images")
    except Exception as exc:
        _cleanup_file(zip_path)
        return _json_error(502, f"Failed to download images: {exc}")

    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"{slug}.zip",
        background=BackgroundTask(_cleanup_file, zip_path),
    )


if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
