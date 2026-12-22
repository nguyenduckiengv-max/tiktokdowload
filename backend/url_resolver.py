"""TikTok URL validator and short-link redirect resolver."""

from __future__ import annotations

import re
from urllib.parse import urlparse

try:
    import httpx
except ImportError:  # pragma: no cover - optional at import time for environments without httpx
    httpx = None

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_HOSTS = frozenset({
    "tiktok.com",
    "www.tiktok.com",
    "vt.tiktok.com",
    "vm.tiktok.com",
    "m.tiktok.com",
})
SHORT_HOSTS = frozenset({"vt.tiktok.com", "vm.tiktok.com"})
MAX_REDIRECTS = 5

_MEDIA_PATH_RE = re.compile(r"/(video|photo|v)/(\d+)(?:\.html)?(?:/|$)")
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class InvalidTikTokURLError(ValueError):
    """Raised when a URL is not a valid or resolvable TikTok media URL."""


def _validate_url(url: str) -> tuple[str, str, str]:
    """Validate scheme and host allowlist, returning (cleaned_url, host, path)."""
    if not isinstance(url, str):
        raise InvalidTikTokURLError("URL must be a string.")

    cleaned = url.strip()
    if not cleaned:
        raise InvalidTikTokURLError("URL must not be empty.")

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise InvalidTikTokURLError(
            f"Invalid URL scheme '{scheme or '<empty>'}'; only http and https are allowed."
        )

    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in ALLOWED_HOSTS:
        raise InvalidTikTokURLError(f"Unsupported host '{host or '<empty>'}'.")

    return cleaned, host, parsed.path


def _follow_redirect(url: str, timeout: float) -> str:
    """Follow redirects for a TikTok short link with explicit timeout and redirect cap."""
    if httpx is None:
        raise InvalidTikTokURLError(
            "httpx is not installed; cannot resolve short TikTok links."
        )

    try:
        with httpx.Client(
            follow_redirects=True,
            max_redirects=MAX_REDIRECTS,
            timeout=timeout,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            response = client.head(url)
            head_url = str(response.url)
            if response.status_code == 405 or not _MEDIA_PATH_RE.search(urlparse(head_url).path):
                response = client.get(url)
            return str(response.url)
    except InvalidTikTokURLError:
        raise
    except Exception as exc:
        raise InvalidTikTokURLError(f"Failed to resolve redirect: {exc}") from exc


def resolve_tiktok_url(url: str, timeout: float = 10.0) -> dict:
    """Validate a TikTok URL, resolve short-link redirects, and extract media ID and kind.

    Returns:
        {"resolved_url": str, "media_id": str, "kind": "video" | "photo"}
    """
    cleaned, host, path = _validate_url(url)

    resolved_url = cleaned
    if host in SHORT_HOSTS or path.startswith("/t/"):
        resolved_url = _follow_redirect(cleaned, timeout=timeout)
        resolved_url, _, path = _validate_url(resolved_url)

    match = _MEDIA_PATH_RE.search(path)
    if not match:
        raise InvalidTikTokURLError(
            "TikTok URL does not contain a valid /video/<id>, /photo/<id>, or /v/<id> path."
        )

    raw_kind, media_id = match.group(1), match.group(2)
    kind = "video" if raw_kind == "v" else raw_kind
    return {
        "resolved_url": resolved_url,
        "media_id": media_id,
        "kind": kind,
    }
