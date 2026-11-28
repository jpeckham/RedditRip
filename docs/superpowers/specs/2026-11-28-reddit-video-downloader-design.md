# RedditRip — Subreddit Video Downloader Design

**Date:** 2026-11-28  
**Status:** Ready for Approval  
**Repository:** `C:\Users\james\source\repos\RedditRip`

---

## 1. Intent & Why

The user wants a local console application (`RedditRip`) that takes a Reddit subreddit URL (for example, `https://www.reddit.com/r/flicks/`) and a date range, finds every video post in that window, and downloads each video **with its audio** into an organized local folder for easy offline watching.

The user expects to typically pull date ranges spanning a couple of weeks to a couple of months. They want to avoid putting their personal Reddit account at risk of rate-limit flags or bans, though they are willing to create a dedicated throwaway account if live Reddit authentication is ever required.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Accept a subreddit URL (or subreddit name like `r/flicks` / `flicks`) and a date range from the command line.
- Discover all posts in that subreddit within the date range, including multi-month ranges on active subreddits that exceed Reddit's ~1,000-post live listing cap.
- Download each video post **with audio** whenever the source actually has audio:
  - Prefer direct external media URLs from a curated allowlist of common Reddit video hosts (RedGifs, Imgur video/gifv/albums, Streamable, Erome, direct `.mp4`/`.webm`) rather than Reddit's silent re-encoded previews.
  - Download all videos when a post links to a multi-video album (e.g., Erome or Imgur albums).
  - Mux separate video and audio DASH streams for native `v.redd.it` videos via `ffmpeg`, reading the archived `dash_url`/`hls_url` directly first so no Reddit login is needed.
  - Unwrap crossposts to locate the underlying video source.
- Save playable `.mp4` files under `<output>/<subreddit>/` with chronologically sortable, Windows-safe filenames:
  - Single-video post: `YYYY-MM-DD - <title> [<post_id>].mp4`
  - Multi-video album post: `YYYY-MM-DD - <title> [<post_id> - 01].mp4`, `[<post_id> - 02].mp4`, etc.
- Skip text/self posts, static image/gallery posts, and links outside the curated video-host allowlist cleanly.
- Keep silent video clips (GIFs / videos that genuinely have no audio track) by default, while offering an opt-in `--skip-silent` flag.
- Track downloaded post IDs (and album item IDs) so re-running overlapping date ranges skips already-downloaded videos and cleanly resumes partially downloaded albums.
- Continue past individual post failures (deleted posts, removed external media, transient network errors) and print a clear end-of-run summary.

### Non-Goals
- Downloading static images, Reddit image galleries, text/self posts, or comments.
- Parsing arbitrary Markdown links out of text/self-post bodies in v1.
- Probing arbitrary unallowlisted third-party websites (promo links, social posts, tube sites) by default.
- Building a GUI, web interface, or custom media player.
- Supporting user profiles, multireddits, or keyword search in v1 (subreddit URLs only).
- Running as a background daemon or scheduled service (invoked manually on demand).
- Re-implementing DASH/HLS/RedGifs download protocols from scratch when `yt-dlp` already maintains them.

### Anti-Goals (Failure Conditions Even If It "Works")
- **Silent downloads when audio exists:** Downloading Reddit's muted mirror of a RedGifs post or leaving `v.redd.it` video unmuxed from its audio track.
- **Risking the user's personal Reddit account:** Requiring personal browser cookies or making unthrottled scraped requests against a personal account.
- **Silent truncation:** Stopping at Reddit's ~1,000-post listing cap without warning the user that older dates in their range were missed.
- **Fragile batch execution:** Aborting an entire run because a single post is deleted, 404/410, or temporarily unreachable.
- **Unplayable or broken files on Windows:** Leaving unmerged `.part` / separate stream files behind, producing codecs Windows players struggle with, or failing on illegal Windows filename characters / long paths.

---

## 3. Constraints

- **Platform:** Windows (PowerShell). Filenames must sanitize illegal Windows characters (`<>:"/\|?*` and control characters), handle reserved Windows names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`), strip trailing dots/spaces, and cap title lengths so full paths stay well within Windows path limits.
- **Local Toolchain Available:**
  - Python 3.11 + `uv` (installed).
  - `ffmpeg` and `ffprobe` already installed at `C:\ffmpeg\bin\` and on `PATH`.
- **Downloader Dependency:** `yt-dlp` is not currently installed globally; it will be managed as a Python dependency inside the project's `uv` environment so it stays isolated and easy to update (`uv lock --upgrade-package yt-dlp`).
- **Reddit & External Hosting Realities:**
  - On many subreddits, audio-bearing videos are hosted externally (such as RedGifs, Streamable, or Imgur) rather than natively on `v.redd.it`. Passing the parent Reddit post URL to `yt-dlp` can fall back to Reddit's lower-quality silent preview, so media URL extraction must prefer the direct external video URL when present.
  - Native `v.redd.it` videos split video and audio into separate DASH streams and require `ffmpeg` to mux into a single `.mp4`. Arctic Shift preserves `media.reddit_video.dash_url` / `hls_url`, which `yt-dlp` can download directly from `v.redd.it` without hitting `reddit.com` or authenticating.
  - Reddit's live `/new` feed only returns roughly the latest ~1,000 posts and aggressively blocks unauthenticated automated traffic (403/429). App-only OAuth (`client_credentials`) also cannot reliably list restricted subreddits; authenticated live-Reddit access requires a user-scoped grant (such as a dedicated throwaway Reddit `script` app).
  - **Arctic Shift** (`https://arctic-shift.photon-reddit.com/api/posts/search`) offers free, unauthenticated post search by `subreddit`, `after`, and `before` without the 1,000-post ceiling, though brand-new posts from the last few hours/days may experience indexing lag.

---

## 4. Approaches Considered

### Approach 1: Python CLI (`uv`) + Arctic Shift + `yt-dlp` *(Selected)*
A Python console app managed with `uv` that queries Arctic Shift for subreddit posts across the exact requested date range, resolves each post's true media URL (handling crossposts, curated external video hosts, and `v.redd.it` DASH manifests), and invokes `yt-dlp` natively via its Python API (using the system `ffmpeg`) to download and merge video + audio into `.mp4`. Includes an optional live-Reddit fallback/supplement (unauthenticated best-effort or authenticated via a dedicated throwaway Reddit `script` app) for very recent posts not yet indexed by Arctic Shift or when Arctic Shift is unavailable.

- **Pros:** Zero Reddit account needed for typical runs (zero ban risk); handles multi-month ranges past 1,000 posts; single Python/`uv` runtime keeps `yt-dlp` native and easy to update; full control over media URL selection, album naming, deduplication, and console reporting.
- **Cons:** Primary index depends on Arctic Shift (community archive), which can lag brand-new posts slightly.

### Approach 2: Thin Wrapper Around `gallery-dl` + `yt-dlp` (Dedicated Reddit Account)
A CLI wrapper translating URL + date range into `gallery-dl` configuration/flags using a throwaway Reddit account's OAuth credentials, with `gallery-dl` invoking `yt-dlp` for `v.redd.it`.

- **Pros:** Least custom code; `gallery-dl` already handles Reddit pagination, crossposts, RedGifs, and download archives.
- **Cons:** Still bounded by Reddit's ~1,000-post listing cap (multi-month ranges on active subreddits stop early); requires creating a Reddit account and OAuth app upfront; less clean control over console progress and error summaries.

### Approach 3: C# / .NET Console App + Arctic Shift + `yt-dlp` Subprocess
Same Arctic Shift + optional live-Reddit architecture as Approach 1, implemented in C#/.NET and shelling out to an externally installed `yt-dlp.exe` and `ffmpeg`.

- **Pros:** Familiar .NET ecosystem; can publish a single `.exe`.
- **Cons:** Splits tooling across two ecosystems (.NET + separately managed `yt-dlp.exe`); integrates with `yt-dlp` through CLI stdout/stderr parsing rather than its Python API.

**Decision:** The user selected **Approach 1** for its single-runtime simplicity (`uv` + `yt-dlp`), zero Reddit account requirement for typical multi-month runs, and freedom from the 1,000-post listing ceiling.

---

## 5. Design Details

### 5.1 CLI Interface
Runnable via `uv run redditrip ...` (and installable via `uv tool install .`).

- **Inputs (user-requested):**
  - Subreddit URL or identifier (positional): accepts full URLs (`https://www.reddit.com/r/flicks/`, `https://old.reddit.com/r/flicks/new/`), `r/flicks`, or `flicks`.
  - Date range: `--from YYYY-MM-DD` (required) and `--to YYYY-MM-DD` (optional; defaults to today).
- **Timezone & date interpretation *(agent call)*:**
  - `--from`, `--to`, default "today", and filename `YYYY-MM-DD` prefixes all use the **machine's local timezone** (inclusive of the full calendar day: `00:00:00` local on `--from` through `23:59:59` local on `--to`), converting to UTC epoch timestamps under the hood when querying Arctic Shift and Reddit. Full ISO-8601 timestamps with explicit offsets are also accepted if provided.
- **Additional options *(agent calls)*:**
  - `-o, --output PATH`: Base download directory (default: `./downloads`). Files go into `<output>/<subreddit>/`.
  - `--source auto|arctic-shift|reddit`: Post discovery source (default: `auto`).
  - `--allow-domain DOMAIN`: Repeatable flag to add extra external domains to the curated video-host allowlist for a run.
  - `--cookies PATH`: Optional Netscape-format cookie file (for a dedicated throwaway account if ever needed by `yt-dlp`). Never reads personal browser cookie stores automatically.
  - `--ffmpeg-location PATH`: Optional override if `ffmpeg` is not on `PATH`.
  - `--dry-run`: Fetch and classify posts locally against the allowlist and print what would be downloaded without making outbound calls to media hosts or downloading files.
  - `--skip-silent`: Skip videos that have no audio stream (default: off — silent video clips are downloaded).
  - `--limit N`: Cap the number of **matched video posts** processed in a single run (useful for quick testing; multi-video albums count as 1 post).
  - `--verbose`: Print underlying `yt-dlp` and HTTP diagnostic details.

### 5.2 Post Discovery & Authentication
- **Primary (`arctic-shift`):**
  - Query `GET https://arctic-shift.photon-reddit.com/api/posts/search` with `subreddit`, `after`, `before`, `limit=100`, `sort=asc`.
  - Paginate using the last returned post's `created_utc` (deduplicating boundary posts by Reddit post `id` so multiple posts sharing the same second are never dropped or duplicated).
  - Apply polite request spacing and exponential backoff on HTTP 429 / 5xx.
- **Live-Reddit Supplement / Fallback (`reddit` or `auto`) *(agent call for auth mechanics)*:**
  - In `auto` mode, query Arctic Shift across the full range. If `--to` falls within the last 48 hours (where archive ingest lag may apply) *or* Arctic Shift is unreachable, supplement/fallback using Reddit's `/r/<subreddit>/new` listing, deduplicating by post `id`.
  - **Authentication:** Optional dedicated throwaway Reddit `script`-app OAuth credentials via environment variables (or `.env`): `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USERNAME`, `REDDIT_PASSWORD`, and `REDDIT_USER_AGENT` (using Reddit's password grant for `script` apps so age-restricted subreddits are accessible with a user identity). When these credentials are not configured, fall back to politely throttled unauthenticated `.json` requests with a descriptive `User-Agent`. Never access personal browser cookies.
  - If live Reddit reaches the end of its ~1,000-post listing window before covering `--from`, emit an explicit warning noting the earliest date reached.
  - In `auto` mode, if `--to` is within 48 hours and the live-Reddit supplement fails (e.g., 403/429 without credentials), warn the user clearly and continue with the posts Arctic Shift returned rather than aborting.

### 5.3 Post Classification, Allowlist & Media URL Resolution
Each discovered post is classified purely from post metadata (keeping `--dry-run` instant with zero third-party probes):

1. **Unwrap crossposts:** If `crosspost_parent_list` is non-empty, inspect media fields on the root original post while retaining the target subreddit post's `id`, `title`, and `created_utc` for date filtering, naming, and deduplication.
2. **Exclude non-videos:**
   - All self/text posts (`is_self == True`) *(agent call: skipped cleanly in v1 rather than scraping links from Markdown bodies)*.
   - Reddit image galleries (`is_gallery == True`).
   - Static image links (`.jpg`, `.jpeg`, `.png`, `.webp` on `i.redd.it`, `i.imgur.com`, etc.).
   - Removed/deleted posts with empty or `[deleted]`/`[removed]` URLs.
3. **Curated video-host allowlist *(user-confirmed)*:**
   - Accept only posts whose resolved media target matches one of:
     - **RedGifs:** `redgifs.com`, `*.redgifs.com` (e.g., `v3.redgifs.com`, `www.redgifs.com`)
     - **Native Reddit video:** `v.redd.it` or `is_video == True` / `media.reddit_video` present
     - **Imgur video / gifv / albums:** `i.imgur.com/*.gifv`, `i.imgur.com/*.mp4`, `imgur.com/a/...`, `imgur.com/gallery/...` (non-video image items inside Imgur albums are skipped during extraction)
     - **Streamable:** `streamable.com`, `*.streamable.com`
     - **Erome:** `erome.com`, `*.erome.com`
     - **Direct video files:** any URL whose path ends in `.mp4`, `.webm`, `.mov`, or `.m4v`
     - **User extensions:** any extra domains passed via `--allow-domain`
   - Posts whose domain is not on this allowlist are counted as `skipped (non-video / unsupported host)` with the domain recorded in verbose output and the summary.
4. **Select the audio-preserving download target (priority order):**
   - **External allowlisted host first:** Pass the **direct external URL** (`url_overridden_by_dest` / `url`) to `yt-dlp` — never the parent Reddit thread URL — so `yt-dlp` fetches the full-quality original with audio rather than Reddit's silent preview.
   - **Native Reddit video (`v.redd.it`) *(agent call)*:** Prefer `media.reddit_video.dash_url` (or `secure_media.reddit_video.dash_url`), then `hls_url`, from the post metadata so `yt-dlp` downloads and muxes video + audio directly from `v.redd.it` without hitting `reddit.com` or requiring Reddit auth. Fall back to `https://www.reddit.com<permalink>` only if neither manifest URL is present in metadata.

### 5.4 Downloading, Albums, Muxing & Output Organization
- **Startup check:** Verify `ffmpeg` is discoverable on `PATH` (or via `--ffmpeg-location`); fail fast with a clear message if missing.
- **Single videos vs. multi-video albums *(user-confirmed: download all)*:**
  - Extract metadata via `yt-dlp` (`extract_info(..., download=False)`) to detect whether the URL resolves to a single video or a multi-entry playlist/album (e.g., Erome or Imgur album).
  - For a **single video**, save as:
    `YYYY-MM-DD - <sanitized_title> [<post_id>].mp4`
  - For a **multi-video album** (2+ video entries), download every video entry sequentially and save as:
    `YYYY-MM-DD - <sanitized_title> [<post_id> - 01].mp4`, `[<post_id> - 02].mp4`, etc. (zero-padded to at least 2 digits, or wider if ≥100 entries). Skip non-video entries (e.g., static images inside an Imgur album).
- **`yt-dlp` format & muxing:**
  - Prefer universally playable `.mp4` output: best H.264/MP4 video + best M4A/AAC audio, falling back to `bestvideo+bestaudio/best`, with `merge_output_format="mp4"` (remuxing or transcoding audio to AAC only if required for `.mp4` compatibility).
  - Polite delay between downloads to avoid tripping RedGifs, Erome, or Reddit rate limits.
  - Use temporary staging filenames / clean up leftover `.part` and intermediate stream files on failure or `Ctrl+C` so `<output>/<subreddit>/` stays clean.
  - When `--skip-silent` is enabled, check extracted format/stream metadata (or `ffprobe` on the staged file) and skip saving if no audio track is present.
- **Output layout & Windows filename safety:**
  - Folder: `<output>/<subreddit>/` (normalized lowercase subreddit name).
  - Sanitize `<title>` for Windows (replace illegal chars `<>:"/\|?*` and control chars, collapse whitespace, strip trailing dots/spaces, avoid reserved device names, cap title length e.g. 100 chars).

### 5.5 Deduplication & Partial-Album Resume
- Maintain a per-subreddit archive file inside `<output>/<subreddit>/` (e.g., `.redditrip-archive.json` or `.redditrip-archive.jsonl`) storing per-post records: `post_id`, `status` (`complete` or `partial`), `source_url`, and the list of completed item keys + filenames (for albums, keyed by entry index/ID).
- **Skip & resume rules:**
  - If a post is recorded as `complete` in the archive — *or* a single-video file matching `* [<post_id>].mp4` already exists on disk and no partial-album record exists — skip the post immediately without hitting `yt-dlp` or external hosts.
  - If an album post was interrupted mid-download (`partial` in archive, e.g., items 1–2 finished before `Ctrl+C` or item 3 failed), re-running downloads only the remaining unfinished album items and marks the post `complete` once all items succeed.
- Persist each completed file immediately (crash-safe / atomic write) so interrupting with `Ctrl+C` never loses completed work.

### 5.6 Console Feedback & Error Handling
- Display run parameters at startup (subreddit, local date range, source mode, output path, `ffmpeg` location).
- Show clear per-post (and per-album-item) progress during fetching and downloading (`[12/45] Downloading: 2026-11-10 - ... [abc123]` and `[12/45] (2/4) ... [abc123 - 02]`).
- Handle `Ctrl+C` cleanly: roll back any in-flight temp file, keep archive state for already-completed items, and print a partial summary.
- At completion, print a concise summary:
  - Total posts in date range
  - Video posts matched (allowlisted)
  - Videos downloaded (file count + post count)
  - Skipped — already downloaded
  - Skipped — non-video / unallowlisted host (and silent if `--skip-silent`)
  - Failed (count + brief list of `[post_id]` and reason; write detailed failure log to `<output>/<subreddit>/failed-YYYYMMDD-HHMMSS.log` when failures > 0).

---

## 6. What's Left to the Builder

The builder is free to decide the following without coming back to the user:
- Exact Python package layout under `src/redditrip/` and project metadata in `pyproject.toml`.
- Choice of CLI parser (`typer`, `click`, or `argparse`) and terminal formatting library (`rich` vs standard output).
- Choice of HTTP client (`httpx` vs `requests`) and exact retry/backoff/throttle intervals.
- Exact archive storage format (JSON, JSONL, or SQLite) provided it is crash-safe, supports per-item album resume, and lives per-subreddit in the output folder.
- Exact `yt-dlp` format selector string and audio-stream detection mechanics, provided output is `.mp4` with preserved audio for `v.redd.it` and allowlisted external hosts.
- Unit and integration test architecture (mocked API/`yt-dlp` tests covering pagination, local-to-UTC date bounds, crossposts, allowlist classification, multi-video albums, filename sanitization, partial-album resume, deduplication, and error resilience).
