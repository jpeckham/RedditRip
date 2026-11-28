"""Core data models for RedditRip."""

from dataclasses import dataclass
from typing import Any, Literal


@dataclass
class DateRange:
    """Inclusive UTC timestamp bounds and human-readable labels for a query window."""

    start_utc: int
    end_utc: int
    start_label: str
    end_label: str


@dataclass
class RedditPost:
    """Normalized metadata for a Reddit submission."""

    post_id: str
    subreddit: str
    title: str
    created_utc: int
    permalink: str
    raw: dict[str, Any]


@dataclass
class MediaTarget:
    """Resolved downloadable video target extracted from a RedditPost."""

    post: RedditPost
    url: str
    fallback_url: str | None
    host: str
    is_native_video: bool


@dataclass
class ClassificationResult:
    """Outcome of classifying a RedditPost for video download eligibility."""

    target: MediaTarget | None
    skip_reason: str | None
    domain: str | None


@dataclass
class DownloadOutcome:
    """Result of attempting to download media for a single RedditPost."""

    post_id: str
    status: Literal["downloaded", "skipped_existing", "skipped_silent", "failed"]
    files: list[str]
    error: str | None = None


@dataclass
class RunSummary:
    """Aggregate statistics and diagnostics for a RedditRip run."""

    total_posts: int
    matched_posts: int
    downloaded_posts: int
    downloaded_files: int
    skipped_existing: int
    skipped_non_video: int
    skipped_silent: int
    failed: list[tuple[str, str]]
    warnings: list[str]
