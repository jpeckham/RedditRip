# RedditRip Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `RedditRip`, a Windows-safe Python (`uv`) console application that discovers subreddit posts across a local date range via Arctic Shift (with optional live-Reddit supplement/fallback) and downloads all video posts—including multi-video albums—with audio into `<output>/<subreddit>/` using `yt-dlp` and `ffmpeg`.

**Architecture:** Six focused modules under `src/redditrip/` separate input parsing & Windows-safe naming (`parsing.py`, `models.py`), metadata-only post classification & curated allowlist resolution (`classifier.py`), Arctic Shift + live-Reddit discovery (`sources.py`), crash-safe per-subreddit deduplication & album resume (`archive.py`), `yt-dlp` + `ffmpeg` downloading (`downloader.py`), and the Typer/Rich CLI entrypoint (`cli.py`). Every network and `yt-dlp` boundary is injectable so the full suite runs deterministically offline under `pytest`.

**Tech Stack:** Python 3.11+, `uv`, `yt-dlp`, `ffmpeg`/`ffprobe` (system binary), `httpx`, `typer`, `rich`, `python-dotenv`, `pytest`, `respx`.

**Spec:** `docs/superpowers/specs/2026-11-28-reddit-video-downloader-design.md`

## Global Constraints

- Repository root: `C:\Users\james\source\repos\RedditRip`; Python `>=3.11`, managed via `uv` (`uv run redditrip ...`).
- `yt-dlp` is a Python dependency inside the `uv` environment; `ffmpeg` is a system binary discovered via `--ffmpeg-location` or `PATH` (present on host at `C:\ffmpeg\bin\ffmpeg.exe`).
- Never read personal browser cookies automatically; optional live-Reddit auth uses throwaway `script`-app env vars (`REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USERNAME`, `REDDIT_PASSWORD`, `REDDIT_USER_AGENT`) and optional `--cookies PATH` for `yt-dlp`.
- Dates (`--from`, `--to`, default "today", filename `YYYY-MM-DD` prefixes) use the machine's local timezone and convert to UTC epoch seconds for API queries.
- Output path: `<output>/<subreddit>/` (lowercase subreddit name); filenames: `YYYY-MM-DD - <sanitized_title> [<post_id>].mp4` (single video) and `YYYY-MM-DD - <sanitized_title> [<post_id> - 01].mp4` (multi-video album, zero-padded to `max(2, len(str(total_items)))`).
- Windows filename safety: replace `<>:"/\|?*` and ASCII control chars (`0x00–0x1F`), collapse whitespace, strip trailing dots/spaces, guard reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), cap title length at 100 chars.
- Curated allowlist defaults: `redgifs.com` (`*.redgifs.com`), `v.redd.it` / native `is_video`, `i.imgur.com/*.gifv|*.mp4`, `imgur.com/a/...`, `imgur.com/gallery/...`, `streamable.com` (`*.streamable.com`), `erome.com` (`*.erome.com`), direct `.mp4`/`.webm`/`.mov`/`.m4v`, plus `--allow-domain`.
- Always pass direct external URLs (never Reddit thread URLs) for allowlisted external hosts; for native `v.redd.it`, prefer `dash_url` then `hls_url` from metadata before falling back to Reddit permalink.
- Skip all `is_self == True`, `is_gallery == True`, static images, and unallowlisted hosts; keep silent video clips unless `--skip-silent` is passed.
- `--limit N` caps matched video posts (multi-video albums count as 1 post).

## Review Focus

- **Stickied old posts at the top of live `/new`:** A pinned post with `stickied: true` and `created_utc < start_utc` must not trigger early pagination stop in `RedditLiveClient` (pinned in Task 3).
- **HTML-escaped `&amp;` in Reddit/Arctic Shift URLs:** `dash_url`, `hls_url`, and external URLs containing `&amp;` must be unescaped via `html.unescape` before passing to `yt-dlp` (pinned in Task 2).
- **Multiple posts sharing the same `created_utc` second in Arctic Shift:** Pagination must deduplicate by `post_id` without dropping boundary posts and advance `after` if a full page yields no unseen IDs so it never loops forever (pinned in Task 3).
- **Windows-hostile titles (reserved names, trailing dots, control chars, >100 chars):** `sanitize_filename_title` must produce valid Windows filenames without raising `OSError` (pinned in Task 1).
- **Interrupted or failed downloads leaving temp clutter or corrupting archive:** Staging directories must be removed on exception or `KeyboardInterrupt`, and archive JSON writes must be atomic and resilient to corrupted files (pinned in Tasks 4 & 5).

---

## File Map

- `pyproject.toml` — `uv` project metadata, dependencies, `redditrip` console script entrypoint, pytest configuration.
- `.gitignore` — ignore `.venv/`, `__pycache__/`, `downloads/`, `.env`, `.pytest_cache/`, build artifacts.
- `src/redditrip/__init__.py` — package version export.
- `src/redditrip/__main__.py` — allows `python -m redditrip`.
- `src/redditrip/models.py` — core dataclasses (`DateRange`, `RedditPost`, `MediaTarget`, `ClassificationResult`, `DownloadOutcome`, `RunSummary`).
- `src/redditrip/parsing.py` — subreddit URL parser, local-timezone date-range parser, Windows-safe filename sanitizer and builder.
- `src/redditrip/classifier.py` — crosspost unwrapping, non-video exclusion, curated allowlist matching, audio-preserving URL selection.
- `src/redditrip/sources.py` — `ArcticShiftClient`, `RedditLiveClient`, and `discover_posts` orchestrator with `auto`/`arctic-shift`/`reddit` modes.
- `src/redditrip/archive.py` — atomic `.redditrip-archive.json` store with disk fallback check and per-item partial-album resume.
- `src/redditrip/downloader.py` — `ffmpeg` discovery, `VideoDownloader` wrapping `yt-dlp` for single videos and multi-video albums, staging cleanup, `--skip-silent` detection.
- `src/redditrip/cli.py` — Typer CLI, `.env` loading, Rich progress/summary, `Ctrl+C` handling, failure log writer.
- `README.md` — setup, CLI usage examples, optional throwaway Reddit `.env` guide.
- `tests/test_parsing.py`, `tests/test_classifier.py`, `tests/test_sources.py`, `tests/test_archive.py`, `tests/test_downloader.py`, `tests/test_cli.py` — unit & integration tests.

---

### Task 1: Project Scaffold, Data Models & Input Parsing

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `src/redditrip/__init__.py`
- Create: `src/redditrip/models.py`
- Create: `src/redditrip/parsing.py`
- Test: `tests/test_parsing.py`

**Interfaces:**
- Consumes: none (foundational task).
- Produces:
  - `models.DateRange(start_utc: int, end_utc: int, start_label: str, end_label: str)`
  - `models.RedditPost(post_id: str, subreddit: str, title: str, created_utc: int, permalink: str, raw: dict[str, Any])`
  - `models.MediaTarget(post: RedditPost, url: str, fallback_url: str | None, host: str, is_native_video: bool)`
  - `models.ClassificationResult(target: MediaTarget | None, skip_reason: str | None, domain: str | None)`
  - `models.DownloadOutcome(post_id: str, status: Literal["downloaded", "skipped_existing", "skipped_silent", "failed"], files: list[str], error: str | None = None)`
  - `models.RunSummary(total_posts: int, matched_posts: int, downloaded_posts: int, downloaded_files: int, skipped_existing: int, skipped_non_video: int, skipped_silent: int, failed: list[tuple[str, str]], warnings: list[str])`
  - `parsing.parse_subreddit(raw: str) -> str`
  - `parsing.parse_date_range(from_str: str, to_str: str | None = None, *, tz: tzinfo | None = None, now: datetime | None = None) -> DateRange`
  - `parsing.sanitize_filename_title(title: str, max_length: int = 100) -> str`
  - `parsing.build_video_filename(created_utc: int, title: str, post_id: str, *, item_index: int | None = None, total_items: int = 1, tz: tzinfo | None = None) -> str`

- [ ] **Step 1: Scaffold `pyproject.toml`, `.gitignore`, and `src/redditrip/__init__.py`**

Create `pyproject.toml` with:
- `name = "redditrip"`, `version = "0.1.0"`, `requires-python = ">=3.11"`
- `dependencies = ["yt-dlp>=2025.1.0", "httpx>=0.27.0", "typer>=0.12.0", "rich>=13.7.0", "python-dotenv>=1.0.0"]`
- `[dependency-groups] dev = ["pytest>=8.0.0", "respx>=0.21.0"]`
- `[project.scripts] redditrip = "redditrip.cli:app"`
- `hatchling` build backend pointing at `src/redditrip`.

Create `.gitignore` ignoring `.venv/`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, `downloads/`, `.env`, `dist/`, `*.egg-info/`.

Run `uv sync` to create the project virtual environment and install dependencies.

- [ ] **Step 2: Write failing tests in `tests/test_parsing.py`**

```python
from datetime import datetime, timezone, timedelta
import pytest
from redditrip.parsing import (
    build_video_filename,
    parse_date_range,
    parse_subreddit,
    sanitize_filename_title,
)

CST = timezone(timedelta(hours=-6))

@pytest.mark.parametrize("raw,expected", [
    ("https://www.reddit.com/r/flicks/", "flicks"),
    ("https://old.reddit.com/r/Flicks/new/?sort=new", "flicks"),
    ("http://reddit.com/r/Test_Sub_123/top", "test_sub_123"),
    ("r/flicks", "flicks"),
    ("/r/flicks/", "flicks"),
    ("flicks", "flicks"),
])
def test_parse_subreddit_valid(raw, expected):
    assert parse_subreddit(raw) == expected

@pytest.mark.parametrize("raw", [
    "",
    "https://example.com/r/flicks",
    "https://www.reddit.com/u/someuser/",
    "https://www.reddit.com/",
    "a",
    "bad/name/here",
])
def test_parse_subreddit_invalid(raw):
    with pytest.raises(ValueError):
        parse_subreddit(raw)

def test_parse_date_range_local_calendar_days():
    dr = parse_date_range("2026-11-01", "2026-11-02", tz=CST)
    assert dr.start_utc == int(datetime(2026, 11, 1, 0, 0, 0, tzinfo=CST).timestamp())
    assert dr.end_utc == int(datetime(2026, 11, 2, 23, 59, 59, tzinfo=CST).timestamp())

def test_parse_date_range_defaults_to_today_local():
    now = datetime(2026, 11, 28, 13, 10, 0, tzinfo=CST)
    dr = parse_date_range("2026-11-20", None, tz=CST, now=now)
    assert dr.end_utc == int(datetime(2026, 11, 28, 23, 59, 59, tzinfo=CST).timestamp())

def test_parse_date_range_iso_timestamps_and_reversed_error():
    dr = parse_date_range("2026-11-01T10:00:00Z", "2026-11-01T12:00:00Z", tz=CST)
    assert dr.end_utc - dr.start_utc == 7200
    with pytest.raises(ValueError):
        parse_date_range("2026-11-10", "2026-11-01", tz=CST)

def test_sanitize_filename_title_windows_hostile_inputs():
    assert sanitize_filename_title('A: B/C\\D*E? "F"<G>|H\x01\t\n') == "A_ B_C_D_E_ _F__G__H" or all(
        c not in sanitize_filename_title('A: B/C\\D*E? "F"<G>|H\x01\t\n') for c in '<>:"/\\|?*\x01\t\n'
    )
    assert not sanitize_filename_title("check this out...   ").endswith((".", " "))
    assert sanitize_filename_title("CON").upper() != "CON"
    assert sanitize_filename_title("nul").upper() != "NUL"
    assert sanitize_filename_title("   ...   ") == "untitled"
    assert len(sanitize_filename_title("x" * 200, max_length=100)) <= 100

def test_build_video_filename_single_and_album_local_tz():
    # 2026-11-16 01:30 UTC is 2026-11-15 19:30 CST -> filename prefix must be local date 2026-11-15
    ts = int(datetime(2026, 11, 16, 1, 30, 0, tzinfo=timezone.utc).timestamp())
    assert build_video_filename(ts, "My Video!", "abc123", tz=CST) == "2026-11-15 - My Video! [abc123].mp4"
    assert build_video_filename(ts, "Album", "abc123", item_index=2, total_items=5, tz=CST) == "2026-11-15 - Album [abc123 - 02].mp4"
    assert build_video_filename(ts, "Big", "abc123", item_index=7, total_items=105, tz=CST) == "2026-11-15 - Big [abc123 - 007].mp4"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_parsing.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'redditrip.parsing'`

- [ ] **Step 4: Implement `src/redditrip/models.py` and `src/redditrip/parsing.py`**

Implement the exact dataclasses listed in `Interfaces` in `src/redditrip/models.py`.
Implement `parse_subreddit`, `parse_date_range`, `sanitize_filename_title`, and `build_video_filename` in `src/redditrip/parsing.py`:
- `parse_subreddit`: parse with `urllib.parse.urlparse`; accept `reddit.com` / `*.reddit.com` hosts with `/r/<name>` path, or raw `r/<name>` / `<name>`, matching `^[A-Za-z0-9_]{2,21}$`.
- `parse_date_range`: resolve `tz = tz or datetime.now().astimezone().tzinfo`; distinguish date-only `YYYY-MM-DD` (start `00:00:00`, end `23:59:59` in `tz`) from ISO timestamps via `datetime.fromisoformat` (attach `tz` if naive).
- `sanitize_filename_title`: replace `<>:"/\|?*` and `0x00–0x1F` with `_`, collapse whitespace, strip leading/trailing spaces & dots, prefix `_` if stem matches Windows reserved names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, case-insensitive), truncate to `max_length` and re-strip trailing dots/spaces, default `"untitled"`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_parsing.py -v`
Expected: PASS (all tests green)

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock .gitignore src/redditrip/__init__.py src/redditrip/models.py src/redditrip/parsing.py tests/test_parsing.py
git commit -m "feat: scaffold project, models, and input/filename parsing"
```

---

### Task 2: Post Classification, Curated Allowlist & Media URL Resolution

**Files:**
- Create: `src/redditrip/classifier.py`
- Test: `tests/test_classifier.py`

**Interfaces:**
- Consumes: `models.RedditPost`, `models.MediaTarget`, `models.ClassificationResult`
- Produces:
  - `classifier.DEFAULT_ALLOWLIST_DOMAINS: frozenset[str]`
  - `classifier.classify_post(post: RedditPost, extra_domains: set[str] | None = None) -> ClassificationResult`

- [ ] **Step 1: Write failing tests in `tests/test_classifier.py`**

```python
from redditrip.classifier import classify_post
from redditrip.models import RedditPost

def _post(raw: dict, post_id: str = "p1", title: str = "Title") -> RedditPost:
    return RedditPost(
        post_id=post_id,
        subreddit="flicks",
        title=title,
        created_utc=1763000000,
        permalink=f"/r/flicks/comments/{post_id}/title/",
        raw=raw,
    )

def test_skips_self_gallery_static_image_and_deleted():
    assert classify_post(_post({"is_self": True, "url": "https://www.reddit.com/r/x/comments/p1/t/"})).skip_reason == "self_post"
    assert classify_post(_post({"is_gallery": True, "url": "https://www.reddit.com/gallery/p1"})).skip_reason == "gallery"
    assert classify_post(_post({"url": "https://i.redd.it/abc.jpg"})).skip_reason == "static_image"
    assert classify_post(_post({"url": "https://i.imgur.com/abc.png"})).skip_reason == "static_image"
    assert classify_post(_post({"url": "[removed]"})).skip_reason == "deleted"

def test_prefers_direct_redgifs_url_over_reddit_mirror():
    post = _post({
        "url_overridden_by_dest": "https://www.redgifs.com/watch/coolclip?a=1&amp;b=2",
        "is_video": False,
        "preview": {"reddit_video_preview": {"fallback_url": "https://v.redd.it/silent/DASH_720.mp4"}},
    })
    res = classify_post(post)
    assert res.target is not None
    assert res.target.url == "https://www.redgifs.com/watch/coolclip?a=1&b=2"
    assert res.target.is_native_video is False
    assert res.target.host == "www.redgifs.com"

def test_native_vreddit_prefers_dash_then_hls_then_permalink_and_unescapes():
    p_dash = _post({
        "is_video": True,
        "url": "https://v.redd.it/vid123",
        "media": {"reddit_video": {
            "dash_url": "https://v.redd.it/vid123/DASHPlaylist.mpd?a=1&amp;b=2",
            "hls_url": "https://v.redd.it/vid123/HLSPlaylist.m3u8",
        }},
    })
    res = classify_post(p_dash)
    assert res.target is not None
    assert res.target.is_native_video is True
    assert res.target.url == "https://v.redd.it/vid123/DASHPlaylist.mpd?a=1&b=2"
    assert res.target.fallback_url == "https://www.reddit.com/r/flicks/comments/p1/title/"

    p_hls = _post({
        "is_video": True,
        "url": "https://v.redd.it/vid456",
        "secure_media": {"reddit_video": {"hls_url": "https://v.redd.it/vid456/HLSPlaylist.m3u8?x=1&amp;y=2"}},
    })
    assert classify_post(p_hls).target.url == "https://v.redd.it/vid456/HLSPlaylist.m3u8?x=1&y=2"

    p_no_manifest = _post({"is_video": True, "url": "https://v.redd.it/vid789"})
    assert classify_post(p_no_manifest).target.url == "https://www.reddit.com/r/flicks/comments/p1/title/"

def test_allowlisted_hosts_direct_video_and_extra_domains():
    for url in [
        "https://i.imgur.com/clip.gifv",
        "https://i.imgur.com/clip.mp4",
        "https://imgur.com/a/album123",
        "https://streamable.com/abcde",
        "https://www.erome.com/a/xyz987",
        "https://cdn.example.org/files/movie.mp4",
    ]:
        assert classify_post(_post({"url": url})).target is not None, url

    blocked = classify_post(_post({"url": "https://promo.example.com/creator"}))
    assert blocked.target is None
    assert blocked.skip_reason == "unsupported_host"
    assert blocked.domain == "promo.example.com"

    allowed = classify_post(_post({"url": "https://customhost.tv/watch/1"}), extra_domains={"customhost.tv"})
    assert allowed.target is not None

def test_unwraps_crosspost_keeping_outer_post_identity():
    post = _post({
        "url": "https://www.reddit.com/r/orig/comments/orig1/t/",
        "crosspost_parent_list": [{
            "id": "orig1",
            "title": "Original Title",
            "url": "https://v3.redgifs.com/watch/origclip",
            "is_self": False,
        }],
    }, post_id="outer99", title="Outer Title")
    res = classify_post(post)
    assert res.target is not None
    assert res.target.post.post_id == "outer99"
    assert res.target.post.title == "Outer Title"
    assert res.target.url == "https://v3.redgifs.com/watch/origclip"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_classifier.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'redditrip.classifier'`

- [ ] **Step 3: Implement `src/redditrip/classifier.py`**

Implement `DEFAULT_ALLOWLIST_DOMAINS` and `classify_post(post: RedditPost, extra_domains: set[str] | None = None) -> ClassificationResult`:
- Unwrap `crosspost_parent_list` iteratively (guarding against cycles) so media inspection uses the root post dict while `MediaTarget.post` remains the outer `post`.
- Check `is_self`, `is_gallery`, empty/`[deleted]`/`[removed]` URL, and static image extensions (`.jpg`, `.jpeg`, `.png`, `.webp`, `.bmp`).
- Always `html.unescape` URLs extracted from Reddit/Arctic Shift JSON (`url_overridden_by_dest`, `url`, `dash_url`, `hls_url`).
- Match external allowlisted hosts first (`redgifs.com`, `streamable.com`, `erome.com` and subdomains; `i.imgur.com` with `.gifv`/`.mp4`; `imgur.com` with `/a/` or `/gallery/`; direct video extensions `.mp4`/`.webm`/`.mov`/`.m4v`; and any `extra_domains` / their subdomains).
- Then check native Reddit video (`is_video`, `v.redd.it`, or `media.reddit_video` / `secure_media.reddit_video`), selecting `dash_url` -> `hls_url` -> Reddit permalink (using outer or root permalink as fallback).
- Otherwise return `ClassificationResult(target=None, skip_reason="unsupported_host", domain=host)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_classifier.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/redditrip/classifier.py tests/test_classifier.py
git commit -m "feat: add post classifier, allowlist, and audio-preserving URL resolver"
```

---

### Task 3: Post Discovery (Arctic Shift + Live-Reddit Fallback/Supplement)

**Files:**
- Create: `src/redditrip/sources.py`
- Test: `tests/test_sources.py`

**Interfaces:**
- Consumes: `models.DateRange`, `models.RedditPost`
- Produces:
  - `sources.DiscoveryResult(posts: list[RedditPost], warnings: list[str])`
  - `sources.RedditCredentials(client_id: str, client_secret: str, username: str, password: str, user_agent: str)`
  - `sources.load_reddit_credentials(env: Mapping[str, str] | None = None) -> RedditCredentials | None`
  - `sources.ArcticShiftClient(client: httpx.Client | None = None, delay_seconds: float = 0.3, max_retries: int = 3)` with `.fetch_posts(subreddit: str, date_range: DateRange) -> list[RedditPost]`
  - `sources.RedditLiveClient(credentials: RedditCredentials | None = None, client: httpx.Client | None = None, delay_seconds: float = 1.0, max_retries: int = 3)` with `.fetch_posts(subreddit: str, date_range: DateRange) -> DiscoveryResult`
  - `sources.discover_posts(subreddit: str, date_range: DateRange, *, source: Literal["auto", "arctic-shift", "reddit"] = "auto", now_utc: int | None = None, arctic_client: ArcticShiftClient | None = None, reddit_client: RedditLiveClient | None = None) -> DiscoveryResult`

- [ ] **Step 1: Write failing tests in `tests/test_sources.py`**

```python
import httpx
import respx
from redditrip.models import DateRange
from redditrip.sources import (
    ArcticShiftClient,
    RedditCredentials,
    RedditLiveClient,
    discover_posts,
    load_reddit_credentials,
)

def _raw_post(pid: str, ts: int, *, stickied: bool = False) -> dict:
    return {
        "id": pid,
        "subreddit": "flicks",
        "title": f"Post {pid}",
        "created_utc": ts,
        "permalink": f"/r/flicks/comments/{pid}/post/",
        "url": f"https://www.redgifs.com/watch/{pid}",
        "stickied": stickied,
    }

@respx.mock
def test_arctic_shift_paginates_dedups_same_second_and_avoids_infinite_loop():
    dr = DateRange(1000, 2000, "start", "end")
    route = respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        side_effect=[
            httpx.Response(200, json={"data": [_raw_post(f"a{i}", 1100) for i in range(100)]}),
            # All 100 share ts=1100; next request with after=1100 returns same 100 -> client must advance to 1101
            httpx.Response(200, json={"data": [_raw_post(f"a{i}", 1100) for i in range(100)]}),
            httpx.Response(200, json={"data": [_raw_post("b1", 1500)]}),
        ]
    )
    posts = ArcticShiftClient(delay_seconds=0).fetch_posts("flicks", dr)
    assert len(posts) == 101
    assert posts[-1].post_id == "b1"
    assert route.call_count == 3

@respx.mock
def test_arctic_shift_retries_429():
    dr = DateRange(1000, 2000, "start", "end")
    respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        side_effect=[
            httpx.Response(429),
            httpx.Response(200, json={"data": [_raw_post("p1", 1200)]}),
        ]
    )
    posts = ArcticShiftClient(delay_seconds=0, max_retries=2).fetch_posts("flicks", dr)
    assert [p.post_id for p in posts] == ["p1"]

@respx.mock
def test_reddit_live_ignores_stickied_old_post_and_warns_if_capped():
    dr = DateRange(1000, 2000, "start", "end")
    respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        side_effect=[
            httpx.Response(200, json={"data": {
                "after": None,
                "children": [
                    {"data": _raw_post("sticky_old", 500, stickied=True)},
                    {"data": _raw_post("in_range", 1800)},
                    {"data": _raw_post("still_newer_than_start", 1500)},
                ],
            }}),
        ]
    )
    res = RedditLiveClient(delay_seconds=0).fetch_posts("flicks", dr)
    assert [p.post_id for p in res.posts] == ["still_newer_than_start", "in_range"]
    assert any("1,000" in w or "cap" in w.lower() or "earliest" in w.lower() for w in res.warnings)

@respx.mock
def test_reddit_live_oauth_script_password_grant():
    creds = RedditCredentials("cid", "csec", "botuser", "botpass", "redditrip/0.1 by botuser")
    respx.post("https://www.reddit.com/api/v1/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "tok123", "token_type": "bearer"})
    )
    oauth_route = respx.get("https://oauth.reddit.com/r/flicks/new").mock(
        return_value=httpx.Response(200, json={"data": {
            "after": None,
            "children": [
                {"data": _raw_post("p2", 1500)},
                {"data": _raw_post("p_before", 900)},
            ],
        }})
    )
    res = RedditLiveClient(credentials=creds, delay_seconds=0).fetch_posts("flicks", DateRange(1000, 2000, "s", "e"))
    assert [p.post_id for p in res.posts] == ["p2"]
    assert res.warnings == []
    assert oauth_route.calls[0].request.headers["Authorization"] == "bearer tok123"

@respx.mock
def test_discover_posts_auto_supplements_recent_and_survives_live_failure():
    now = 200_000
    dr = DateRange(now - 7200, now, "s", "e")
    respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        return_value=httpx.Response(200, json={"data": [_raw_post("p1", now - 3600)]})
    )
    respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        return_value=httpx.Response(403)
    )
    res = discover_posts(
        "flicks",
        dr,
        source="auto",
        now_utc=now,
        arctic_client=ArcticShiftClient(delay_seconds=0),
        reddit_client=RedditLiveClient(delay_seconds=0, max_retries=0),
    )
    assert [p.post_id for p in res.posts] == ["p1"]
    assert len(res.warnings) == 1

def test_load_reddit_credentials_requires_all_fields():
    assert load_reddit_credentials({}) is None
    creds = load_reddit_credentials({
        "REDDIT_CLIENT_ID": "id",
        "REDDIT_CLIENT_SECRET": "sec",
        "REDDIT_USERNAME": "u",
        "REDDIT_PASSWORD": "p",
        "REDDIT_USER_AGENT": "ua",
    })
    assert creds is not None and creds.username == "u"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_sources.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'redditrip.sources'`

- [ ] **Step 3: Implement `src/redditrip/sources.py`**

Implement `DiscoveryResult`, `RedditCredentials`, `load_reddit_credentials`, `ArcticShiftClient`, `RedditLiveClient`, and `discover_posts`:
- `ArcticShiftClient.fetch_posts`: query `after`, `before`, `limit=100`, `sort="asc"`. Keep `seen_ids`; filter returned posts strictly to `start_utc <= created_utc <= end_utc`. When `len(batch) == 100`: if new IDs were found, set next `after = last_ts` (or `last_ts + 1` if all items in the batch were already seen / same timestamp yielded 0 new items); stop when `len(batch) < 100` or `after > end_utc`. Retry 429/5xx/transport errors with backoff.
- `RedditLiveClient.fetch_posts`: if `credentials` present, fetch bearer token via `POST https://www.reddit.com/api/v1/access_token` with Basic Auth `(client_id, client_secret)` and `data={"grant_type": "password", "username": ..., "password": ...}`, then query `https://oauth.reddit.com/r/{subreddit}/new`; otherwise query `https://www.reddit.com/r/{subreddit}/new.json` with `raw_json=1`. Ignore `stickied == True` when checking whether `created_utc < start_utc` reached the start of the window. If listing ends (`after is None`) without seeing a non-stickied post older than `start_utc`, emit an explicit warning noting the ~1,000-post listing cap and earliest post timestamp reached. Return posts sorted ascending by `created_utc`.
- `discover_posts`: merge Arctic Shift + Live Reddit by `post_id` (sorted ascending by `created_utc`); in `auto` mode, supplement when `date_range.end_utc >= now_utc - 48 * 3600` (catching live failures into a warning), or fall back to Live Reddit if Arctic Shift raises.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_sources.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/redditrip/sources.py tests/test_sources.py
git commit -m "feat: add Arctic Shift and live-Reddit post discovery"
```

---

### Task 4: Per-Subreddit Archive, Deduplication & Partial-Album Resume

**Files:**
- Create: `src/redditrip/archive.py`
- Test: `tests/test_archive.py`

**Interfaces:**
- Consumes: standard library (`json`, `os`, `pathlib`, `datetime`).
- Produces:
  - `archive.ARCHIVE_FILENAME = ".redditrip-archive.json"`
  - `archive.PostArchiveEntry(post_id: str, status: Literal["complete", "partial"], source_url: str, items: dict[str, str], updated_at: str)`
  - `archive.DownloadArchive(subreddit_dir: Path)` with:
    - `.is_post_complete(post_id: str) -> bool`
    - `.completed_item_keys(post_id: str) -> set[str]`
    - `.record_item(post_id: str, source_url: str, item_key: str, filename: str, *, complete: bool = False) -> None`
    - `.mark_complete(post_id: str, source_url: str) -> None`
    - `.warnings: list[str]`

- [ ] **Step 1: Write failing tests in `tests/test_archive.py`**

```python
from pathlib import Path
from redditrip.archive import ARCHIVE_FILENAME, DownloadArchive

def test_archive_records_single_and_persists_atomically(tmp_path: Path):
    arc = DownloadArchive(tmp_path)
    assert not arc.is_post_complete("p1")
    (tmp_path / "2026-11-15 - Clip [p1].mp4").write_bytes(b"mp4")
    arc.record_item("p1", "https://redgifs.com/watch/x", "0", "2026-11-15 - Clip [p1].mp4", complete=True)

    reloaded = DownloadArchive(tmp_path)
    assert reloaded.is_post_complete("p1")
    assert (tmp_path / ARCHIVE_FILENAME).exists()

def test_archive_detects_existing_single_video_on_disk_without_json(tmp_path: Path):
    (tmp_path / "2026-11-15 - Old [p2].mp4").write_bytes(b"mp4")
    arc = DownloadArchive(tmp_path)
    assert arc.is_post_complete("p2")

def test_archive_partial_album_resume_verifies_files_on_disk(tmp_path: Path):
    arc = DownloadArchive(tmp_path)
    f1 = "2026-11-15 - Alb [p3 - 01].mp4"
    f2 = "2026-11-15 - Alb [p3 - 02].mp4"
    (tmp_path / f1).write_bytes(b"v1")
    arc.record_item("p3", "https://erome.com/a/1", "1", f1, complete=False)
    assert not arc.is_post_complete("p3")
    assert arc.completed_item_keys("p3") == {"1"}

    # If user deletes f1 from disk, resume must not treat key "1" as already completed
    (tmp_path / f1).unlink()
    assert arc.completed_item_keys("p3") == set()

    (tmp_path / f1).write_bytes(b"v1")
    (tmp_path / f2).write_bytes(b"v2")
    arc.record_item("p3", "https://erome.com/a/1", "1", f1, complete=False)
    arc.record_item("p3", "https://erome.com/a/1", "2", f2, complete=True)
    assert DownloadArchive(tmp_path).is_post_complete("p3")

def test_archive_handles_corrupted_json_gracefully(tmp_path: Path):
    (tmp_path / ARCHIVE_FILENAME).write_text("{corrupt json", encoding="utf-8")
    arc = DownloadArchive(tmp_path)
    assert not arc.is_post_complete("p1")
    assert len(arc.warnings) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_archive.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'redditrip.archive'`

- [ ] **Step 3: Implement `src/redditrip/archive.py`**

Implement `DownloadArchive`:
- Loads `<subreddit_dir>/.redditrip-archive.json` if present; on `json.JSONDecodeError` or invalid schema, records a human-readable warning in `self.warnings` and starts with empty in-memory dict (backing up corrupt file to `.redditrip-archive.json.bak` before overwriting on next write).
- `is_post_complete`: returns `True` if archive entry has `status == "complete"`; if no entry exists in archive, checks disk for any file matching `f"* [{post_id}].mp4"`. (If archive entry is `partial`, returns `False`.)
- `completed_item_keys`: returns `{k for k, fname in entry.items.items() if (subreddit_dir / fname).exists()}`.
- `_save`: writes UTF-8 JSON to `<subreddit_dir>/.redditrip-archive.json.tmp` and swaps via `os.replace`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_archive.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/redditrip/archive.py tests/test_archive.py
git commit -m "feat: add crash-safe per-subreddit archive with partial-album resume"
```

---

### Task 5: `yt-dlp` Video & Multi-Video Album Downloader

**Files:**
- Create: `src/redditrip/downloader.py`
- Test: `tests/test_downloader.py`

**Interfaces:**
- Consumes: `models.MediaTarget`, `models.DownloadOutcome`, `parsing.build_video_filename`, `archive.DownloadArchive`
- Produces:
  - `downloader.FfmpegNotFoundError(RuntimeError)`
  - `downloader.find_ffmpeg(ffmpeg_location: Path | None = None) -> Path`
  - `downloader.VideoDownloader(ffmpeg_path: Path, *, cookies_path: Path | None = None, download_delay: float = 0.5, verbose: bool = False, tz: tzinfo | None = None, ydl_factory: Callable[[dict[str, Any]], Any] | None = None)` with:
    - `.download_target(target: MediaTarget, output_dir: Path, archive: DownloadArchive, *, skip_silent: bool = False, on_item_progress: Callable[[int, int, str], None] | None = None) -> DownloadOutcome`

- [ ] **Step 1: Write failing tests in `tests/test_downloader.py`**

```python
from datetime import timezone
from pathlib import Path
import pytest
from redditrip.archive import DownloadArchive
from redditrip.downloader import FfmpegNotFoundError, VideoDownloader, find_ffmpeg
from redditrip.models import MediaTarget, RedditPost

class FakeYDL:
    def __init__(self, opts, responses, fail_urls=None):
        self.opts = opts
        self.responses = responses
        self.fail_urls = fail_urls or set()
        self.seen_calls = []

    def __enter__(self): return self
    def __exit__(self, *a): return False

    def extract_info(self, url, download=True):
        self.seen_calls.append((url, download, dict(self.opts)))
        if url in self.fail_urls:
            raise RuntimeError(f"boom {url}")
        info = self.responses[url]
        if download:
            outtmpl = self.opts["outtmpl"]
            if isinstance(outtmpl, dict):
                outtmpl = outtmpl["default"]
            out_path = Path(outtmpl.replace("%(ext)s", "mp4"))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"fake-mp4-data")
        return info

def _target(url: str, post_id: str = "p1", fallback: str | None = None, native: bool = False) -> MediaTarget:
    post = RedditPost(post_id, "flicks", "Great Clip", 1763164800, f"/r/flicks/comments/{post_id}/x/", {})
    return MediaTarget(post=post, url=url, fallback_url=fallback, host="redgifs.com", is_native_video=native)

def test_find_ffmpeg_missing_raises(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(FfmpegNotFoundError):
        find_ffmpeg(None)
    fake_exe = tmp_path / "ffmpeg.exe"
    fake_exe.write_bytes(b"")
    assert find_ffmpeg(fake_exe) == fake_exe

def test_download_single_video_and_skip_on_rerun(tmp_path: Path):
    url = "https://www.redgifs.com/watch/clip1"
    responses = {url: {"id": "clip1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"}}
    calls = []
    def factory(opts):
        ydl = FakeYDL(opts, responses)
        calls.append(ydl)
        return ydl

    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(Path("ffmpeg"), download_delay=0, tz=timezone.utc, ydl_factory=factory)
    out1 = dl.download_target(_target(url), tmp_path, arc)
    assert out1.status == "downloaded"
    assert len(out1.files) == 1
    assert (tmp_path / out1.files[0]).exists()
    assert not (tmp_path / ".redditrip-tmp").exists() or not any((tmp_path / ".redditrip-tmp").iterdir())

    # Second run skips without invoking yt-dlp
    prev_calls = len(calls)
    out2 = dl.download_target(_target(url), tmp_path, arc)
    assert out2.status == "skipped_existing"
    assert len(calls) == prev_calls

def test_download_album_filters_images_and_resumes_partial(tmp_path: Path):
    album_url = "https://www.erome.com/a/alb1"
    v1_url = "https://www.erome.com/v/1"
    v2_url = "https://www.erome.com/v/2"
    responses = {
        album_url: {
            "_type": "playlist",
            "entries": [
                {"id": "img1", "url": "https://erome.com/i/1.jpg", "ext": "jpg", "vcodec": "none"},
                {"id": "v1", "webpage_url": v1_url, "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
                {"id": "v2", "webpage_url": v2_url, "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
            ],
        },
        v1_url: {"id": "v1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
        v2_url: {"id": "v2", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
    }
    arc = DownloadArchive(tmp_path)
    # First run fails on v2 -> v1 saved, post remains partial
    dl1 = VideoDownloader(
        Path("ffmpeg"), download_delay=0, tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses, fail_urls={v2_url}),
    )
    out1 = dl1.download_target(_target(album_url, post_id="alb1"), tmp_path, arc)
    assert out1.status == "failed"
    assert len(out1.files) == 1
    assert not arc.is_post_complete("alb1")

    # Second run succeeds on v2 only and marks complete
    seen = []
    def factory2(opts):
        ydl = FakeYDL(opts, responses)
        seen.append(ydl)
        return ydl
    dl2 = VideoDownloader(Path("ffmpeg"), download_delay=0, tz=timezone.utc, ydl_factory=factory2)
    out2 = dl2.download_target(_target(album_url, post_id="alb1"), tmp_path, arc)
    assert out2.status == "downloaded"
    assert arc.is_post_complete("alb1")
    downloaded_urls = [c[0] for y in seen for c in y.seen_calls if c[1] is True]
    assert downloaded_urls == [v2_url]

def test_native_vreddit_falls_back_to_permalink_and_skip_silent(tmp_path: Path):
    dash = "https://v.redd.it/abc/DASHPlaylist.mpd"
    perma = "https://www.reddit.com/r/flicks/comments/p9/x/"
    responses = {perma: {"id": "p9", "ext": "mp4", "acodec": "none", "vcodec": "h264"}}
    dl = VideoDownloader(
        Path("ffmpeg"), download_delay=0, tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses, fail_urls={dash}),
    )
    arc = DownloadArchive(tmp_path)
    out = dl.download_target(_target(dash, post_id="p9", fallback=perma, native=True), tmp_path, arc, skip_silent=True)
    assert out.status == "skipped_silent"
    assert not list(tmp_path.glob("*.mp4"))

def test_keyboard_interrupt_cleans_staging_dir(tmp_path: Path):
    url = "https://www.redgifs.com/watch/interrupted"
    class InterruptingYDL(FakeYDL):
        def extract_info(self, u, download=True):
            if download:
                outtmpl = self.opts["outtmpl"]
                p = Path((outtmpl["default"] if isinstance(outtmpl, dict) else outtmpl).replace("%(ext)s", "mp4.part"))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"partial")
                raise KeyboardInterrupt()
            return {"id": "int1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"}
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(Path("ffmpeg"), download_delay=0, tz=timezone.utc, ydl_factory=lambda opts: InterruptingYDL(opts, {}))
    with pytest.raises(KeyboardInterrupt):
        dl.download_target(_target(url, post_id="int1"), tmp_path, arc)
    assert not (tmp_path / ".redditrip-tmp" / "int1").exists()
    assert not list(tmp_path.glob("*.part"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_downloader.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'redditrip.downloader'`

- [ ] **Step 3: Implement `src/redditrip/downloader.py`**

Implement `FfmpegNotFoundError`, `find_ffmpeg`, and `VideoDownloader`:
- `find_ffmpeg`: if `ffmpeg_location` is given, accept either the executable path or a directory containing `ffmpeg`/`ffmpeg.exe`; otherwise use `shutil.which("ffmpeg")`; raise `FfmpegNotFoundError` with clear message if missing.
- `yt-dlp` base options:
  - `format`: `"bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"`
  - `merge_output_format`: `"mp4"`
  - `ffmpeg_location`: `str(ffmpeg_path.parent)`
  - `quiet`: `not verbose`, `no_warnings`: `not verbose`, `noprogress`: `True`
  - `cookiefile`: `str(cookies_path)` if set
- Extraction: call `extract_info(url, download=False)` (retrying with `target.fallback_url` when `target.is_native_video` and `fallback_url` is set).
- Album detection: if `"entries"` in info and info["entries"] is a non-empty list, filter to video entries (skip entries where `ext` is an image extension or `vcodec == "none"` and no video formats); treat 1 filtered entry as a single video and 2+ entries as an album.
- Audio check for `--skip-silent`: inspect `requested_formats` / `acodec` in info dict; if indeterminate, probe staged `.mp4` via `ffprobe` if available.
- Staging & cleanup: stage each download in `output_dir / ".redditrip-tmp" / post_id`, move the produced `.mp4` via `os.replace` to `output_dir / filename`, call `archive.record_item(...)`, and always `shutil.rmtree(stage_dir, ignore_errors=True)` in a `finally:` block (including on `KeyboardInterrupt`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_downloader.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/redditrip/downloader.py tests/test_downloader.py
git commit -m "feat: add yt-dlp video and album downloader with ffmpeg muxing"
```

---

### Task 6: CLI Orchestration, Progress Reporting, `Ctrl+C` Handling & Docs

**Files:**
- Create: `src/redditrip/cli.py`
- Create: `src/redditrip/__main__.py`
- Create: `README.md`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes:
  - `models.*`
  - `parsing.parse_subreddit`, `parsing.parse_date_range`
  - `classifier.classify_post`
  - `sources.discover_posts`, `sources.load_reddit_credentials`, `sources.RedditLiveClient`
  - `archive.DownloadArchive`
  - `downloader.find_ffmpeg`, `downloader.VideoDownloader`, `downloader.FfmpegNotFoundError`
- Produces:
  - `cli.app: typer.Typer` (entrypoint for `redditrip` console script)
  - `cli.run_download(...) -> RunSummary` (programmatic runner invoked by `app` and directly testable)

- [ ] **Step 1: Write failing tests in `tests/test_cli.py`**

```python
from pathlib import Path
from typer.testing import CliRunner
from redditrip.cli import app
from redditrip.models import DownloadOutcome, RedditPost
from redditrip.sources import DiscoveryResult

runner = CliRunner()

def _post(pid: str, url: str) -> RedditPost:
    return RedditPost(pid, "flicks", f"Title {pid}", 1763164800, f"/r/flicks/comments/{pid}/t/", {"url": url})

def test_cli_dry_run_does_not_download_and_respects_allowlist(tmp_path: Path, monkeypatch):
    posts = [
        _post("p1", "https://www.redgifs.com/watch/a"),
        _post("p2", "https://i.redd.it/pic.jpg"),
        _post("p3", "https://promo.example.com/x"),
    ]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    result = runner.invoke(app, [
        "https://www.reddit.com/r/flicks/",
        "--from", "2026-11-01",
        "--to", "2026-11-28",
        "--output", str(tmp_path),
        "--dry-run",
    ])
    assert result.exit_code == 0
    assert "p1" in result.stdout
    assert not list((tmp_path / "flicks").glob("*.mp4")) if (tmp_path / "flicks").exists() else True

def test_cli_respects_limit_and_writes_failure_log(tmp_path: Path, monkeypatch):
    posts = [
        _post("p1", "https://www.redgifs.com/watch/a"),
        _post("p2", "https://www.redgifs.com/watch/b"),
        _post("p3", "https://www.redgifs.com/watch/c"),
    ]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    outcomes = {
        "p1": DownloadOutcome("p1", "downloaded", ["2026-11-15 - Title p1 [p1].mp4"]),
        "p2": DownloadOutcome("p2", "failed", [], error="HTTP 410 Gone"),
    }
    seen_ids = []
    class FakeDownloader:
        def __init__(self, *a, **kw): pass
        def download_target(self, target, output_dir, archive, **kw):
            seen_ids.append(target.post.post_id)
            return outcomes[target.post.post_id]

    monkeypatch.setattr("redditrip.cli.VideoDownloader", FakeDownloader)

    result = runner.invoke(app, [
        "flicks",
        "--from", "2026-11-01",
        "--to", "2026-11-28",
        "--output", str(tmp_path),
        "--limit", "2",
    ])
    assert result.exit_code == 0
    assert seen_ids == ["p1", "p2"]
    fail_logs = list((tmp_path / "flicks").glob("failed-*.log"))
    assert len(fail_logs) == 1
    assert "HTTP 410 Gone" in fail_logs[0].read_text(encoding="utf-8")

def test_cli_fails_fast_when_ffmpeg_missing(tmp_path: Path, monkeypatch):
    from redditrip.downloader import FfmpegNotFoundError
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: (_ for _ in ()).throw(FfmpegNotFoundError("ffmpeg not found")))
    result = runner.invoke(app, ["flicks", "--from", "2026-11-01", "--output", str(tmp_path)])
    assert result.exit_code != 0
    assert "ffmpeg" in result.output.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'redditrip.cli'`

- [ ] **Step 3: Implement `src/redditrip/cli.py`, `src/redditrip/__main__.py`, and `README.md`**

Implement `cli.py` with Typer command matching all spec flags:
- `subreddit: str` (positional)
- `--from` (`from_date: str`, required)
- `--to` (`to_date: Optional[str] = None`)
- `-o / --output` (`Path = Path("./downloads")`)
- `--source` (`SourceMode(str, Enum)` with values `"auto"`, `"arctic-shift"`, `"reddit"`, default `SourceMode.auto`)
- `--allow-domain` (`list[str] = []`, repeatable)
- `--cookies` (`Optional[Path] = None`)
- `--ffmpeg-location` (`Optional[Path] = None`)
- `--dry-run` (`bool = False`)
- `--skip-silent` (`bool = False`)
- `--limit` (`Optional[int] = None`)
- `--verbose` (`bool = False`)

Behavior:
- Call `dotenv.load_dotenv()` at start so optional throwaway Reddit env vars in `.env` are picked up automatically.
- Parse subreddit and date range; fail cleanly with exit code 2 on invalid input.
- Verify `ffmpeg` via `find_ffmpeg(ffmpeg_location)` at startup (fail fast with exit code 1 if missing).
- Print startup banner (subreddit, local date range, source mode, output directory `<output>/<subreddit>`, `ffmpeg` path).
- Discover posts via `discover_posts`; print any warnings in yellow.
- Classify posts via `classify_post(post, extra_domains=...)`; in `--dry-run`, print matched video posts table and summary without creating video files or contacting media hosts.
- Apply `--limit` to matched video posts; iterate with `[i/total]` progress (and `(item/album_total)` via `on_item_progress`).
- Catch `KeyboardInterrupt` cleanly: print notice and partial summary, exit with code 130.
- Print final Rich summary table; if `summary.failed` is non-empty, write `<output>/<subreddit>/failed-YYYYMMDD-HHMMSS.log` with post IDs, URLs, and errors.

Create `src/redditrip/__main__.py` invoking `app()`, and `README.md` with installation (`uv sync`), common examples (`--dry-run`, `--from/--to`, `--allow-domain`, `--skip-silent`, updating `yt-dlp` via `uv lock --upgrade-package yt-dlp`), and optional throwaway Reddit `.env` setup.

- [ ] **Step 4: Run full test suite and CLI help verification**

Run: `uv run pytest -v && uv run redditrip --help`
Expected: All unit & CLI tests PASS and `--help` lists all expected flags cleanly.

- [ ] **Step 5: Commit**

```bash
git add src/redditrip/cli.py src/redditrip/__main__.py README.md tests/test_cli.py
git commit -m "feat: add redditrip CLI, progress reporting, failure logging, and docs"
```
