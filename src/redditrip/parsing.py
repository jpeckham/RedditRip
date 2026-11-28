"""Input and filename parsing helpers for RedditRip."""

from datetime import date, datetime, tzinfo
import re
from urllib.parse import urlparse

from redditrip.models import DateRange

_SUBREDDIT_RE = re.compile(r"^[A-Za-z0-9_]{2,21}$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ILLEGAL_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_RE = re.compile(r"\s+")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _localize_naive(dt: datetime, tz: tzinfo | None) -> datetime:
    """Attach tz to a naive datetime, or resolve the OS local DST offset when tz is None."""
    if tz is None:
        return dt.astimezone()
    return dt.replace(tzinfo=tz)


def parse_subreddit(raw: str) -> str:
    """Parse a subreddit name from a Reddit URL, r/<name>, or bare subreddit string."""
    stripped = raw.strip()
    if not stripped:
        raise ValueError("Subreddit input cannot be empty.")

    parsed = urlparse(stripped)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme in subreddit input: {raw!r}")
        host = (parsed.hostname or "").lower()
        if host != "reddit.com" and not host.endswith(".reddit.com"):
            raise ValueError(f"URL host is not reddit.com: {raw!r}")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2 or parts[0].lower() != "r":
            raise ValueError(f"Reddit URL does not specify a subreddit path: {raw!r}")
        candidate = parts[1]
    else:
        path = stripped.strip("/")
        if path.lower().startswith("r/"):
            candidate = path[2:]
        else:
            candidate = path

    if not _SUBREDDIT_RE.match(candidate):
        raise ValueError(f"Invalid subreddit name: {raw!r}")
    return candidate.lower()


def _parse_date_bound(raw: str, *, is_end: bool, tz: tzinfo | None) -> tuple[datetime, str]:
    text = raw.strip()
    if not text:
        raise ValueError("Date bound cannot be empty.")

    if _DATE_ONLY_RE.match(text):
        parsed_date = date.fromisoformat(text)
        naive = (
            datetime(parsed_date.year, parsed_date.month, parsed_date.day, 23, 59, 59)
            if is_end
            else datetime(parsed_date.year, parsed_date.month, parsed_date.day, 0, 0, 0)
        )
        return _localize_naive(naive, tz), parsed_date.isoformat()

    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = _localize_naive(dt, tz)
    return dt, dt.isoformat()


def parse_date_range(
    from_str: str,
    to_str: str | None = None,
    *,
    tz: tzinfo | None = None,
    now: datetime | None = None,
) -> DateRange:
    """Parse start and optional end dates/timestamps into inclusive UTC epoch bounds."""
    start_dt, start_label = _parse_date_bound(from_str, is_end=False, tz=tz)

    if to_str is None or not to_str.strip():
        if now is None:
            local_now = datetime.now().astimezone() if tz is None else datetime.now(tz)
        elif now.tzinfo is None:
            local_now = _localize_naive(now, tz)
        else:
            local_now = now.astimezone() if tz is None else now.astimezone(tz)
        today = local_now.date()
        end_dt = _localize_naive(datetime(today.year, today.month, today.day, 23, 59, 59), tz)
        end_label = today.isoformat()
    else:
        end_dt, end_label = _parse_date_bound(to_str, is_end=True, tz=tz)

    start_utc = int(start_dt.timestamp())
    end_utc = int(end_dt.timestamp())
    if end_utc < start_utc:
        raise ValueError(f"End of date range ({end_label}) precedes start ({start_label}).")

    return DateRange(
        start_utc=start_utc,
        end_utc=end_utc,
        start_label=start_label,
        end_label=end_label,
    )


def sanitize_filename_title(title: str, max_length: int = 100) -> str:
    """Sanitize a post title into a Windows-safe filename component."""
    if max_length <= 0:
        raise ValueError("max_length must be positive.")

    cleaned = _WHITESPACE_RE.sub(" ", title)
    cleaned = _ILLEGAL_FILENAME_CHARS_RE.sub("_", cleaned)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        return "untitled"

    stem = cleaned.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")

    return cleaned or "untitled"


def build_video_filename(
    created_utc: int,
    title: str,
    post_id: str,
    *,
    item_index: int | None = None,
    total_items: int = 1,
    tz: tzinfo | None = None,
) -> str:
    """Build a Windows-safe local-date video filename for a post or album item."""
    local_dt = (
        datetime.fromtimestamp(created_utc).astimezone()
        if tz is None
        else datetime.fromtimestamp(created_utc, tz=tz)
    )
    date_prefix = local_dt.strftime("%Y-%m-%d")
    safe_title = sanitize_filename_title(title)

    if item_index is not None and total_items > 1:
        pad_width = max(2, len(str(total_items)))
        tag = f"{post_id} - {item_index:0{pad_width}d}"
    else:
        tag = post_id

    return f"{date_prefix} - {safe_title} [{tag}].mp4"
