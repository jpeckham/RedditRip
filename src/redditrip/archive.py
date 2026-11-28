"""Per-subreddit download archive, deduplication, and partial-album resume."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Literal

ARCHIVE_FILENAME = ".redditrip-archive.json"
_ARCHIVE_SCHEMA_VERSION = 1


@dataclass
class PostArchiveEntry:
    """Tracked download state for a single Reddit post inside a subreddit archive."""

    post_id: str
    status: Literal["complete", "partial"]
    source_url: str
    items: dict[str, str]
    updated_at: str


def _utc_now_iso() -> str:
    """Return the current UTC timestamp formatted as ISO-8601."""
    return datetime.now(timezone.utc).isoformat()


def _parse_archive_payload(data: Any) -> dict[str, PostArchiveEntry]:
    """Validate and deserialize a parsed archive JSON payload into entries."""
    if not isinstance(data, dict):
        raise ValueError("Archive root must be a JSON object.")

    if "version" in data:
        version = data["version"]
        if type(version) is not int or version != _ARCHIVE_SCHEMA_VERSION:
            raise ValueError(f"Unsupported archive version: {version!r}")

    posts_raw = data.get("posts")
    if not isinstance(posts_raw, dict):
        raise ValueError("Archive must contain a 'posts' object.")

    entries: dict[str, PostArchiveEntry] = {}
    for post_id, raw_entry in posts_raw.items():
        if not isinstance(post_id, str) or not post_id:
            raise ValueError(f"Invalid archive post_id key: {post_id!r}")
        if not isinstance(raw_entry, dict):
            raise ValueError(f"Archive entry for {post_id!r} must be an object.")

        status = raw_entry.get("status")
        if status not in ("complete", "partial"):
            raise ValueError(f"Invalid status {status!r} for post {post_id!r}.")

        source_url = raw_entry.get("source_url")
        if not isinstance(source_url, str):
            raise ValueError(f"Invalid source_url for post {post_id!r}.")

        updated_at = raw_entry.get("updated_at")
        if not isinstance(updated_at, str):
            raise ValueError(f"Invalid updated_at for post {post_id!r}.")

        items_raw = raw_entry.get("items")
        if not isinstance(items_raw, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in items_raw.items()
        ):
            raise ValueError(f"Invalid items mapping for post {post_id!r}.")

        entry_post_id = raw_entry.get("post_id", post_id)
        if not isinstance(entry_post_id, str) or entry_post_id != post_id:
            raise ValueError(f"Mismatched post_id {entry_post_id!r} for key {post_id!r}.")

        entries[post_id] = PostArchiveEntry(
            post_id=post_id,
            status=status,
            source_url=source_url,
            items=dict(items_raw),
            updated_at=updated_at,
        )

    return entries


class DownloadArchive:
    """Crash-safe per-subreddit JSON archive with disk fallback and album resume."""

    def __init__(self, subreddit_dir: Path) -> None:
        self.subreddit_dir = Path(subreddit_dir)
        self.archive_path = self.subreddit_dir / ARCHIVE_FILENAME
        self.warnings: list[str] = []
        self._entries: dict[str, PostArchiveEntry] = {}
        self._backup_corrupt_before_write = False
        self._load()

    def _load(self) -> None:
        """Load existing archive JSON if present, warning on corruption or bad schema."""
        if not self.archive_path.exists():
            return
        if not self.archive_path.is_file():
            self.warnings.append(
                f"Archive path {self.archive_path} is not a regular file; ignoring existing path."
            )
            return

        try:
            raw_text = self.archive_path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
            self._entries = _parse_archive_payload(payload)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self._entries = {}
            self._backup_corrupt_before_write = True
            self.warnings.append(
                f"Could not load archive {self.archive_path} ({exc}); "
                f"starting fresh and backing up corrupt file to {ARCHIVE_FILENAME}.bak before next write."
            )

    def _save(self) -> None:
        """Atomically persist the archive to disk via temp file and os.replace."""
        self.subreddit_dir.mkdir(parents=True, exist_ok=True)

        payload = {
            "version": _ARCHIVE_SCHEMA_VERSION,
            "posts": {
                post_id: {
                    "post_id": entry.post_id,
                    "status": entry.status,
                    "source_url": entry.source_url,
                    "items": dict(entry.items),
                    "updated_at": entry.updated_at,
                }
                for post_id, entry in self._entries.items()
            },
        }

        tmp_path = self.subreddit_dir / f"{ARCHIVE_FILENAME}.tmp"
        try:
            with tmp_path.open("w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True)
                fh.write("\n")
            if self._backup_corrupt_before_write:
                if self.archive_path.is_file():
                    bak_path = self.subreddit_dir / f"{ARCHIVE_FILENAME}.bak"
                    os.replace(self.archive_path, bak_path)
                self._backup_corrupt_before_write = False
            os.replace(tmp_path, self.archive_path)
        except BaseException:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def is_post_complete(self, post_id: str) -> bool:
        """Return True if the post is complete in the archive or has a matching single MP4 on disk."""
        entry = self._entries.get(post_id)
        if entry is not None:
            return entry.status == "complete"

        if not post_id or not self.subreddit_dir.is_dir():
            return False

        # Match literal " [<post_id>].mp4" suffix instead of Path.glob to avoid [] wildcard pitfalls.
        suffix = f" [{post_id}].mp4"
        return any(path.is_file() and path.name.endswith(suffix) for path in self.subreddit_dir.iterdir())

    def completed_item_keys(self, post_id: str) -> set[str]:
        """Return item keys recorded for post_id whose target files still exist on disk."""
        entry = self._entries.get(post_id)
        if entry is None:
            return set()
        return {
            key
            for key, filename in entry.items.items()
            if filename and (self.subreddit_dir / filename).is_file()
        }

    def record_item(
        self,
        post_id: str,
        source_url: str,
        item_key: str,
        filename: str,
        *,
        complete: bool = False,
    ) -> None:
        """Record a downloaded item for post_id and persist the updated archive atomically."""
        now_iso = _utc_now_iso()
        status: Literal["complete", "partial"] = "complete" if complete else "partial"
        entry = self._entries.get(post_id)
        if entry is None:
            self._entries[post_id] = PostArchiveEntry(
                post_id=post_id,
                status=status,
                source_url=source_url,
                items={item_key: filename},
                updated_at=now_iso,
            )
        else:
            entry.items[item_key] = filename
            entry.source_url = source_url
            entry.status = status
            entry.updated_at = now_iso
        self._save()

    def mark_complete(self, post_id: str, source_url: str) -> None:
        """Mark post_id as complete in the archive and persist atomically."""
        now_iso = _utc_now_iso()
        entry = self._entries.get(post_id)
        if entry is None:
            self._entries[post_id] = PostArchiveEntry(
                post_id=post_id,
                status="complete",
                source_url=source_url,
                items={},
                updated_at=now_iso,
            )
        else:
            entry.source_url = source_url
            entry.status = "complete"
            entry.updated_at = now_iso
        self._save()
