# RedditRip

`RedditRip` is a local Python CLI tool that discovers video posts in a subreddit over a date range and downloads playable `.mp4` files **with audio** into `<output>/<subreddit>/`.

## Features

- **Full date-range discovery (`auto`, `arctic-shift`, `reddit`):** Uses [Arctic Shift](https://arctic-shift.photon-reddit.com) to search multi-month ranges beyond Reddit's ~1,000-post live listing cap, automatically supplementing or falling back to live Reddit for recent posts.
- **Audio-preserving downloads:** Prefers direct external allowlisted URLs (`redgifs.com`, `streamable.com`, `erome.com`, Imgur video/gifv/albums, direct `.mp4`/`.webm`/`.mov`/`.m4v`) and muxes native `v.redd.it` DASH/HLS streams via `ffmpeg`.
- **Crossposts & multi-video albums:** Unwraps crossposts to the underlying media source and downloads all video clips from albums sequentially (`[post_id - 01].mp4`, `[post_id - 02].mp4`, ...).
- **Windows-safe naming & crash-safe resume:** Saves files as `YYYY-MM-DD - <sanitized_title> [<post_id>].mp4`, tracks completed posts and partial albums in `<output>/<subreddit>/.redditrip-archive.json`, and cleans up temporary `.part` staging files on failure or `Ctrl+C`.

## Requirements

- Python `>= 3.11`
- [`uv`](https://docs.astral.sh/uv/)
- `ffmpeg` (and `ffprobe` for `--skip-silent` probing when metadata lacks stream audio info) on `PATH`, or passed via `--ffmpeg-location`

## Installation

```powershell
uv sync
```

Verify the CLI is ready:

```powershell
uv run redditrip --help
```

Optional global install via `uv tool`:

```powershell
uv tool install .
```

## Common Usage Examples

### 1. Preview with `--dry-run`

Discover and classify posts against the allowlist without downloading files or contacting media hosts:

```powershell
uv run redditrip https://www.reddit.com/r/flicks/ --from 2026-11-01 --to 2026-11-28 --dry-run
```

### 2. Download a Date Range (`--from` / `--to`)

Dates use your machine's **local timezone** (`00:00:00` on `--from` through `23:59:59` on `--to`; `--to` defaults to today). Full ISO-8601 timestamps with offsets are also accepted.

```powershell
uv run redditrip flicks --from 2026-11-01 --to 2026-11-28 -o .\downloads
```

### 3. Allow Additional External Domains (`--allow-domain`)

Repeatable flag to extend the default allowlist for a run:

```powershell
uv run redditrip r/flicks --from 2026-11-01 --allow-domain examplevideo.com --allow-domain cdn.example.net
```

### 4. Skip Silent / Audio-less Clips (`--skip-silent`)

By default, silent GIFs/clips are kept. Pass `--skip-silent` to skip videos without an audio track (and leave them unmarked in the archive so a later run without `--skip-silent` can still fetch them):

```powershell
uv run redditrip flicks --from 2026-11-01 --skip-silent
```

### 5. Test a Small Batch (`--limit`) or Override Source / FFmpeg / Cookies

```powershell
uv run redditrip flicks --from 2026-11-01 --limit 5 --verbose
uv run redditrip flicks --from 2026-11-26 --source reddit --cookies .\cookies.txt
uv run redditrip flicks --from 2026-11-01 --ffmpeg-location C:\ffmpeg\bin
```

## CLI Options Reference

| Flag | Default | Description |
|---|---|---|
| `SUBREDDIT` | *(required)* | Subreddit URL, `r/<name>`, or bare subreddit name |
| `--from` | *(required)* | Inclusive local start date (`YYYY-MM-DD` or ISO-8601) |
| `--to` | Today (local) | Inclusive local end date (`YYYY-MM-DD` or ISO-8601) |
| `-o, --output` | `./downloads` | Base output directory (`<output>/<subreddit>/`) |
| `--source` | `auto` | Discovery backend: `auto`, `arctic-shift`, or `reddit` |
| `--allow-domain` | `[]` | Extra external video host domain (repeatable) |
| `--cookies` | `None` | Optional Netscape-format cookie file for `yt-dlp` |
| `--cookies-from-browser` | `None` | Optional opt-in browser name (`firefox`, `edge`, `chrome`, or `browser:profile`) for `yt-dlp` cookies |
| `--ffmpeg-location` | `PATH` | Path to `ffmpeg` executable or its directory |
| `--dry-run` | `False` | Classify and list matched videos without downloading |
| `--skip-silent` | `False` | Skip videos with no audio track |
| `--limit` | `None` | Cap matched video posts processed in the run |
| `--verbose` | `False` | Show `yt-dlp` and skipped-post diagnostics |

## Output Layout

- `<output>/<subreddit>/YYYY-MM-DD - <title> [<post_id>].mp4` — Single video
- `<output>/<subreddit>/YYYY-MM-DD - <title> [<post_id> - 01].mp4` — Multi-video album items
- `<output>/<subreddit>/.redditrip-archive.json` — Per-subreddit deduplication and partial-album resume state
- `<output>/<subreddit>/failed-YYYYMMDD-HHMMSS.log` — Written whenever one or more posts fail

## Optional Throwaway Reddit `.env` Setup

Typical runs use Arctic Shift and `v.redd.it` / external hosts without any Reddit account. If you want authenticated live-Reddit fallback or `--source reddit` (especially for age-restricted subreddits), use a **dedicated throwaway Reddit account** (never your personal account) with a Reddit `script` app and create a `.env` file in the project root:

```dotenv
REDDIT_CLIENT_ID=your_script_app_client_id
REDDIT_CLIENT_SECRET=your_script_app_client_secret
REDDIT_USERNAME=your_throwaway_username
REDDIT_PASSWORD=your_throwaway_password
REDDIT_USER_AGENT=python:redditrip:0.1.0 (by /u/your_throwaway_username)
```

`.env` is gitignored and loaded automatically on startup.

## Updating `yt-dlp`

Because video host extractors change frequently, update `yt-dlp` inside the `uv` environment with:

```powershell
uv lock --upgrade-package yt-dlp
uv sync
```
