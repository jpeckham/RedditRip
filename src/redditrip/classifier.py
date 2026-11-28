"""Post classification, curated allowlist matching, and media URL resolution."""

import html
from typing import Any
from urllib.parse import urlparse

from redditrip.models import ClassificationResult, MediaTarget, RedditPost

DEFAULT_ALLOWLIST_DOMAINS: frozenset[str] = frozenset(
    {
        "redgifs.com",
        "streamable.com",
        "erome.com",
    }
)

_STATIC_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
_DIRECT_VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov", ".m4v")
_IMGUR_DIRECT_EXTENSIONS = (".gifv", ".mp4")
_IMGUR_PAGE_HOSTS = frozenset({"imgur.com", "www.imgur.com", "m.imgur.com"})
_DELETED_MARKERS = frozenset({"[deleted]", "[removed]"})


def _unwrap_crosspost(raw: dict[str, Any]) -> dict[str, Any]:
    """Follow crosspost_parent_list to the root post dict while guarding against cycles."""
    current = raw
    seen_obj_ids: set[int] = {id(current)}
    seen_post_ids: set[str] = set()
    current_id = current.get("id")
    if isinstance(current_id, str) and current_id:
        seen_post_ids.add(current_id)

    while True:
        parents = current.get("crosspost_parent_list")
        if not isinstance(parents, list) or not parents:
            break
        parent = parents[0]
        if not isinstance(parent, dict) or id(parent) in seen_obj_ids:
            break
        parent_id = parent.get("id")
        if isinstance(parent_id, str) and parent_id:
            if parent_id in seen_post_ids:
                break
            seen_post_ids.add(parent_id)
        seen_obj_ids.add(id(parent))
        current = parent

    return current


def _extract_primary_url(raw: dict[str, Any]) -> str:
    """Extract and HTML-unescape the primary media URL from a Reddit post dict."""
    for key in ("url_overridden_by_dest", "url"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return html.unescape(value).strip()
    return ""


def _host_matches(host: str, domain: str) -> bool:
    """Return True if host equals domain or is a subdomain of domain."""
    return host == domain or host.endswith(f".{domain}")


def _normalize_domains(extra_domains: set[str] | None) -> frozenset[str]:
    if not extra_domains:
        return DEFAULT_ALLOWLIST_DOMAINS
    normalized = {
        domain.strip().lower().lstrip(".")
        for domain in extra_domains
        if isinstance(domain, str) and domain.strip().lstrip(".")
    }
    return DEFAULT_ALLOWLIST_DOMAINS | normalized


def _is_external_allowlisted(
    host: str,
    path: str,
    allowlist_domains: frozenset[str],
) -> bool:
    """Check whether an external HTTP(S) host/path is eligible for video extraction."""
    if any(_host_matches(host, domain) for domain in allowlist_domains):
        return True
    if host == "i.imgur.com" and path.endswith(_IMGUR_DIRECT_EXTENSIONS):
        return True
    if host in _IMGUR_PAGE_HOSTS and path.startswith(("/a/", "/gallery/")):
        return True
    if not _host_matches(host, "v.redd.it") and path.endswith(_DIRECT_VIDEO_EXTENSIONS):
        return True
    return False


def _reddit_video_dicts(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect reddit_video metadata dicts from secure_media and media."""
    dicts: list[dict[str, Any]] = []
    for container_key in ("secure_media", "media"):
        container = raw.get(container_key)
        if isinstance(container, dict):
            rv = container.get("reddit_video")
            if isinstance(rv, dict):
                dicts.append(rv)
    return dicts


def _build_permalink_url(post: RedditPost, root: dict[str, Any]) -> str | None:
    """Resolve a full Reddit permalink URL from the outer post or unwrapped root."""
    for candidate in (post.permalink, root.get("permalink")):
        if not isinstance(candidate, str):
            continue
        cleaned = html.unescape(candidate).strip()
        if not cleaned:
            continue
        if cleaned.startswith(("http://", "https://")):
            return cleaned
        if cleaned.startswith("/"):
            return f"https://www.reddit.com{cleaned}"
        return f"https://www.reddit.com/{cleaned}"
    return None


def _resolve_native_video_url(
    reddit_videos: list[dict[str, Any]],
    fallback_url: str | None,
    primary_url: str,
) -> str:
    """Prefer DASH manifest, then HLS manifest, then reddit_video fallback_url, then permalink."""
    for field in ("dash_url", "hls_url", "fallback_url"):
        for rv in reddit_videos:
            candidate = rv.get(field)
            if isinstance(candidate, str) and candidate.strip():
                return html.unescape(candidate).strip()
    return fallback_url or primary_url


def classify_post(
    post: RedditPost,
    extra_domains: set[str] | None = None,
) -> ClassificationResult:
    """Classify a RedditPost as a downloadable video target or a skipped non-video post."""
    root = _unwrap_crosspost(post.raw)

    if root.get("is_self"):
        return ClassificationResult(target=None, skip_reason="self_post", domain=None)
    if root.get("is_gallery"):
        return ClassificationResult(target=None, skip_reason="gallery", domain=None)

    url = _extract_primary_url(root)
    if not url or url.lower() in _DELETED_MARKERS:
        return ClassificationResult(target=None, skip_reason="deleted", domain=None)

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()

    if path.endswith(_STATIC_IMAGE_EXTENSIONS):
        return ClassificationResult(target=None, skip_reason="static_image", domain=host or None)

    is_http = parsed.scheme.lower() in ("http", "https") and bool(host)
    allowlist_domains = _normalize_domains(extra_domains)

    if is_http and _is_external_allowlisted(host, path, allowlist_domains):
        return ClassificationResult(
            target=MediaTarget(
                post=post,
                url=url,
                fallback_url=None,
                host=host,
                is_native_video=False,
            ),
            skip_reason=None,
            domain=host,
        )

    reddit_videos = _reddit_video_dicts(root)
    is_native = bool(root.get("is_video")) or _host_matches(host, "v.redd.it") or bool(reddit_videos)
    if is_native:
        permalink_url = _build_permalink_url(post, root)
        target_url = _resolve_native_video_url(reddit_videos, permalink_url, url)
        target_host = (urlparse(target_url).hostname or "").lower() or host or "v.redd.it"
        return ClassificationResult(
            target=MediaTarget(
                post=post,
                url=target_url,
                fallback_url=None if target_url == permalink_url else permalink_url,
                host=target_host,
                is_native_video=True,
            ),
            skip_reason=None,
            domain=target_host,
        )

    return ClassificationResult(
        target=None,
        skip_reason="unsupported_host",
        domain=host or None,
    )
