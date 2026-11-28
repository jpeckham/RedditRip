"""Post discovery via Arctic Shift and live Reddit (unauthenticated or OAuth script)."""

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import os
import time
from typing import Any, Literal

import httpx

from redditrip.models import DateRange, RedditPost

ARCTIC_SHIFT_SEARCH_URL = "https://arctic-shift.photon-reddit.com/api/posts/search"
REDDIT_ACCESS_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
DEFAULT_USER_AGENT = "python:redditrip:0.1.0 (local CLI)"
ARCTIC_SHIFT_PAGE_LIMIT = 100
REDDIT_PAGE_LIMIT = 100
RECENT_SUPPLEMENT_SECONDS = 48 * 3600

_CREDENTIAL_ENV_KEYS = (
    "REDDIT_CLIENT_ID",
    "REDDIT_CLIENT_SECRET",
    "REDDIT_USERNAME",
    "REDDIT_PASSWORD",
    "REDDIT_USER_AGENT",
)


@dataclass
class DiscoveryResult:
    """Discovered posts and any non-fatal warnings produced during discovery."""

    posts: list[RedditPost]
    warnings: list[str]


@dataclass
class RedditCredentials:
    """Dedicated Reddit script-app credentials for OAuth password-grant access."""

    client_id: str
    client_secret: str
    username: str
    password: str
    user_agent: str


def load_reddit_credentials(
    env: Mapping[str, str] | None = None,
) -> RedditCredentials | None:
    """Load optional Reddit script-app credentials when all required env vars are set."""
    source = os.environ if env is None else env
    values: list[str] = []
    for key in _CREDENTIAL_ENV_KEYS:
        raw = source.get(key)
        if not isinstance(raw, str) or not raw.strip():
            return None
        values.append(raw.strip())
    return RedditCredentials(*values)


@contextmanager
def _borrow_client(
    client: httpx.Client | None,
    *,
    headers: dict[str, str] | None = None,
) -> Iterator[httpx.Client]:
    """Yield an injected httpx.Client or create and close a temporary one."""
    if client is not None:
        yield client
        return
    with httpx.Client(timeout=30.0, headers=headers or {}) as created:
        yield created


def _retry_delay_seconds(response: httpx.Response | None, base_delay: float, attempt: int) -> float:
    """Compute exponential backoff delay in seconds when throttling is enabled."""
    if base_delay <= 0:
        return 0.0
    delay = base_delay * (2**attempt)
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass
    return delay


def _request_with_retries(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    max_retries: int,
    delay_seconds: float,
    retry_statuses: frozenset[int] = frozenset({429}),
    **kwargs: Any,
) -> httpx.Response:
    """Execute an HTTP request retrying configured statuses (e.g. 429), 5xx, and transport errors."""
    attempts = max(0, max_retries) + 1
    for attempt in range(attempts):
        response: httpx.Response | None = None
        try:
            response = client.request(method, url, **kwargs)
        except httpx.TransportError:
            if attempt >= attempts - 1:
                raise
            sleep_for = _retry_delay_seconds(None, delay_seconds, attempt)
            if sleep_for > 0:
                time.sleep(sleep_for)
            continue

        if response.status_code in retry_statuses or response.status_code >= 500:
            if attempt >= attempts - 1:
                response.raise_for_status()
            sleep_for = _retry_delay_seconds(response, delay_seconds, attempt)
            if sleep_for > 0:
                time.sleep(sleep_for)
            continue

        response.raise_for_status()
        return response

    raise RuntimeError("Unreachable retry loop exit.")  # pragma: no cover


def _parse_post_timestamp(raw: dict[str, Any]) -> int | None:
    """Parse created_utc from a Reddit or Arctic Shift post payload."""
    value = raw.get("created_utc")
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_reddit_post(raw: dict[str, Any], fallback_subreddit: str) -> RedditPost:
    """Normalize a raw Reddit/Arctic Shift submission dict into a RedditPost."""
    post_id = str(raw["id"])
    subreddit = str(raw.get("subreddit") or fallback_subreddit)
    title = html.unescape(str(raw.get("title") or ""))
    created_utc = int(raw["created_utc"])
    permalink = str(raw.get("permalink") or f"/r/{subreddit}/comments/{post_id}/")
    return RedditPost(
        post_id=post_id,
        subreddit=subreddit,
        title=title,
        created_utc=created_utc,
        permalink=permalink,
        raw=raw,
    )


def _merge_posts(*collections: Iterable[RedditPost]) -> list[RedditPost]:
    """Deduplicate posts by post_id and sort ascending by created_utc."""
    by_id: dict[str, RedditPost] = {}
    for posts in collections:
        for post in posts:
            if post.post_id not in by_id:
                by_id[post.post_id] = post
    return sorted(by_id.values(), key=lambda p: p.created_utc)


class ArcticShiftClient:
    """Client for querying archived Reddit submissions from Arctic Shift."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        delay_seconds: float = 0.5,
        max_retries: int = 3,
    ) -> None:
        self.client = client
        self.delay_seconds = delay_seconds
        self.max_retries = max_retries

    def fetch_posts(self, subreddit: str, date_range: DateRange) -> list[RedditPost]:
        """Fetch all subreddit posts within date_range, handling same-second pagination."""
        posts: list[RedditPost] = []
        seen_ids: set[str] = set()
        current_after = date_range.start_utc
        page_index = 0

        with _borrow_client(self.client, headers={"User-Agent": DEFAULT_USER_AGENT}) as client:
            while current_after <= date_range.end_utc:
                if page_index > 0 and self.delay_seconds > 0:
                    time.sleep(self.delay_seconds)
                page_index += 1

                response = _request_with_retries(
                    client,
                    "GET",
                    ARCTIC_SHIFT_SEARCH_URL,
                    max_retries=self.max_retries,
                    delay_seconds=self.delay_seconds,
                    retry_statuses=frozenset({422, 429}),
                    params={
                        "subreddit": subreddit,
                        "after": current_after,
                        "before": date_range.end_utc,
                        "limit": ARCTIC_SHIFT_PAGE_LIMIT,
                        "sort": "asc",
                    },
                )
                payload = response.json()
                batch = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(batch, list) or not batch:
                    break

                new_in_batch = 0
                last_ts: int | None = None
                for item in batch:
                    if not isinstance(item, dict):
                        continue
                    raw_id = item.get("id")
                    created_utc = _parse_post_timestamp(item)
                    if not raw_id or created_utc is None:
                        continue

                    post_id = str(raw_id)
                    last_ts = created_utc
                    if post_id in seen_ids:
                        continue

                    seen_ids.add(post_id)
                    new_in_batch += 1
                    if date_range.start_utc <= created_utc <= date_range.end_utc:
                        posts.append(_to_reddit_post(item, fallback_subreddit=subreddit))

                if len(batch) < ARCTIC_SHIFT_PAGE_LIMIT or last_ts is None:
                    break

                if new_in_batch > 0:
                    next_after = last_ts if last_ts >= current_after else current_after + 1
                else:
                    # A full page of already-seen IDs means all items share <= current_after; advance +1s.
                    next_after = max(current_after + 1, last_ts + 1)

                if next_after > date_range.end_utc:
                    break
                current_after = next_after

        posts.sort(key=lambda p: p.created_utc)
        return posts


class RedditLiveClient:
    """Client for fetching recent subreddit posts from Reddit's /new listing."""

    def __init__(
        self,
        credentials: RedditCredentials | None = None,
        client: httpx.Client | None = None,
        delay_seconds: float = 1.0,
        max_retries: int = 3,
    ) -> None:
        self.credentials = credentials
        self.client = client
        self.delay_seconds = delay_seconds
        self.max_retries = max_retries

    def _fetch_auth_header(self, client: httpx.Client, creds: RedditCredentials) -> str:
        """Obtain an OAuth bearer Authorization header using Reddit's script password grant."""
        response = _request_with_retries(
            client,
            "POST",
            REDDIT_ACCESS_TOKEN_URL,
            max_retries=self.max_retries,
            delay_seconds=self.delay_seconds,
            auth=(creds.client_id, creds.client_secret),
            data={
                "grant_type": "password",
                "username": creds.username,
                "password": creds.password,
            },
            headers={"User-Agent": creds.user_agent},
        )
        payload = response.json()
        access_token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(access_token, str) or not access_token:
            raise RuntimeError("Reddit OAuth token endpoint did not return an access_token.")
        token_type = str(payload.get("token_type") or "bearer").lower()
        return f"{token_type} {access_token}"

    def fetch_posts(self, subreddit: str, date_range: DateRange) -> DiscoveryResult:
        """Fetch live /new posts within date_range and warn if Reddit's ~1,000-post cap cuts off."""
        posts: list[RedditPost] = []
        seen_ids: set[str] = set()
        warnings: list[str] = []
        reached_start = False
        earliest_non_stickied_ts: int | None = None

        user_agent = self.credentials.user_agent if self.credentials else DEFAULT_USER_AGENT
        with _borrow_client(self.client, headers={"User-Agent": user_agent}) as client:
            if self.credentials is not None:
                auth_header = self._fetch_auth_header(client, self.credentials)
                endpoint = f"https://oauth.reddit.com/r/{subreddit}/new"
                headers = {
                    "Authorization": auth_header,
                    "User-Agent": self.credentials.user_agent,
                }
            else:
                endpoint = f"https://www.reddit.com/r/{subreddit}/new.json"
                headers = {"User-Agent": DEFAULT_USER_AGENT}

            after_token: str | None = None
            page_index = 0
            while True:
                if page_index > 0 and self.delay_seconds > 0:
                    time.sleep(self.delay_seconds)
                page_index += 1

                params: dict[str, Any] = {"limit": REDDIT_PAGE_LIMIT, "raw_json": 1}
                if after_token is not None:
                    params["after"] = after_token

                response = _request_with_retries(
                    client,
                    "GET",
                    endpoint,
                    max_retries=self.max_retries,
                    delay_seconds=self.delay_seconds,
                    headers=headers,
                    params=params,
                )
                payload = response.json()
                listing = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(listing, dict):
                    break

                children = listing.get("children")
                if not isinstance(children, list):
                    children = []

                for child in children:
                    raw = child.get("data") if isinstance(child, dict) else None
                    if not isinstance(raw, dict):
                        continue
                    raw_id = raw.get("id")
                    created_utc = _parse_post_timestamp(raw)
                    if not raw_id or created_utc is None:
                        continue

                    post_id = str(raw_id)
                    is_stickied = bool(raw.get("stickied"))
                    if not is_stickied:
                        if earliest_non_stickied_ts is None or created_utc < earliest_non_stickied_ts:
                            earliest_non_stickied_ts = created_utc
                        if created_utc < date_range.start_utc:
                            reached_start = True

                    if (
                        post_id not in seen_ids
                        and date_range.start_utc <= created_utc <= date_range.end_utc
                    ):
                        seen_ids.add(post_id)
                        posts.append(_to_reddit_post(raw, fallback_subreddit=subreddit))

                next_after = listing.get("after")
                if reached_start or not isinstance(next_after, str) or not next_after or next_after == after_token:
                    break
                after_token = next_after

        if not reached_start:
            if earliest_non_stickied_ts is not None:
                earliest_str = datetime.fromtimestamp(
                    earliest_non_stickied_ts, tz=timezone.utc
                ).strftime("%Y-%m-%d %H:%M:%S UTC")
                warnings.append(
                    f"Live Reddit listing reached its ~1,000-post cap at earliest post {earliest_str} "
                    f"before reaching the requested start date; older posts may be missing."
                )
            else:
                warnings.append(
                    "Live Reddit listing ended at its ~1,000-post cap before reaching any "
                    "non-stickied post older than the requested start date; older posts may be missing."
                )

        posts.sort(key=lambda p: p.created_utc)
        return DiscoveryResult(posts=posts, warnings=warnings)


def discover_posts(
    subreddit: str,
    date_range: DateRange,
    *,
    source: Literal["auto", "arctic-shift", "reddit"] = "auto",
    now_utc: int | None = None,
    arctic_client: ArcticShiftClient | None = None,
    reddit_client: RedditLiveClient | None = None,
) -> DiscoveryResult:
    """Discover subreddit posts using Arctic Shift, live Reddit, or auto supplement/fallback."""
    arctic = arctic_client or ArcticShiftClient()
    reddit = reddit_client or RedditLiveClient()

    if source == "arctic-shift":
        return DiscoveryResult(posts=_merge_posts(arctic.fetch_posts(subreddit, date_range)), warnings=[])

    if source == "reddit":
        res = reddit.fetch_posts(subreddit, date_range)
        return DiscoveryResult(posts=_merge_posts(res.posts), warnings=list(res.warnings))

    if source != "auto":
        raise ValueError(f"Unsupported discovery source: {source!r}")

    effective_now = int(time.time()) if now_utc is None else now_utc
    try:
        arctic_posts = arctic.fetch_posts(subreddit, date_range)
    except Exception as exc:
        live_res = reddit.fetch_posts(subreddit, date_range)
        warnings = [f"Arctic Shift lookup failed ({exc}); falling back to live Reddit."]
        warnings.extend(live_res.warnings)
        return DiscoveryResult(posts=_merge_posts(live_res.posts), warnings=warnings)

    warnings: list[str] = []
    live_posts: list[RedditPost] = []
    if date_range.end_utc >= effective_now - RECENT_SUPPLEMENT_SECONDS:
        supplement_start = max(date_range.start_utc, effective_now - RECENT_SUPPLEMENT_SECONDS)
        supplement_range = DateRange(
            start_utc=supplement_start,
            end_utc=date_range.end_utc,
            start_label=date_range.start_label,
            end_label=date_range.end_label,
        )
        try:
            live_res = reddit.fetch_posts(subreddit, supplement_range)
        except Exception as exc:
            warnings.append(
                f"Live-Reddit supplement failed ({exc}); continuing with Arctic Shift posts only."
            )
        else:
            live_posts = live_res.posts
            warnings.extend(live_res.warnings)

    return DiscoveryResult(posts=_merge_posts(arctic_posts, live_posts), warnings=warnings)
