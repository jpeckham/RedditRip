"""yt-dlp video & multi-video album downloader with ffmpeg muxing and staging."""

from collections.abc import Callable, Iterable
from datetime import tzinfo
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import urlparse

import yt_dlp

from redditrip.archive import DownloadArchive
from redditrip.models import DownloadOutcome, MediaTarget
from redditrip.parsing import build_video_filename

_TMP_DIR_NAME = ".redditrip-tmp"
_DEFAULT_FORMAT = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
_IMAGE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "webp", "bmp"})
_PARTIAL_SUFFIXES = (".part", ".ytdl", ".temp", ".tmp")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _clean_error(exc: BaseException) -> str:
    """Return a plain-text error string with ANSI color escape sequences stripped."""
    return _ANSI_ESCAPE_RE.sub("", str(exc)).strip()


def _url_extra_headers(url: str) -> dict[str, str] | None:
    """Return host-specific HTTP headers needed to avoid HTML redirects on direct media URLs."""
    host = (urlparse(url).hostname or "").lower()
    if host == "preview.redd.it" or host.endswith(".preview.redd.it"):
        # Reddit's preview CDN redirects browsers (Accept: text/html) to www.reddit.com/media?...
        # Sending Accept: */* serves the raw video/mp4 stream directly without authentication.
        return {"Accept": "*/*"}
    return None


def _merge_headers(
    base: dict[str, str] | None,
    override: dict[str, str] | None,
) -> dict[str, str] | None:
    """Merge two optional header dicts without mutating inputs."""
    merged: dict[str, str] = {}
    if base:
        merged.update(base)
    if override:
        merged.update(override)
    return merged or None


def _parse_cookies_from_browser(spec: str) -> tuple[str, ...]:
    """Parse a browser cookie spec like 'firefox' or 'firefox:profile' for yt-dlp."""
    cleaned = spec.strip()
    if ":" in cleaned:
        browser, profile = cleaned.split(":", 1)
        browser = browser.strip()
        profile = profile.strip()
        if profile:
            return (browser, profile)
        return (browser,)
    return (cleaned,)


class FfmpegNotFoundError(RuntimeError):
    """Raised when the ffmpeg executable cannot be located."""


def _executable_names(stem: str) -> tuple[str, ...]:
    """Return platform-ordered candidate executable filenames for stem."""
    if os.name == "nt":
        return (f"{stem}.exe", stem)
    return (stem, f"{stem}.exe")


def find_ffmpeg(ffmpeg_location: Path | None = None) -> Path:
    """Locate the ffmpeg executable from an explicit path/dir or system PATH."""
    if ffmpeg_location is not None:
        loc = Path(ffmpeg_location)
        if loc.is_file():
            return loc
        if loc.is_dir():
            for name in _executable_names("ffmpeg"):
                candidate = loc / name
                if candidate.is_file():
                    return candidate
        raise FfmpegNotFoundError(
            f"ffmpeg executable was not found at {loc}. "
            "Pass --ffmpeg-location pointing to ffmpeg or its containing directory."
        )

    found = shutil.which("ffmpeg")
    if found:
        return Path(found)

    raise FfmpegNotFoundError(
        "ffmpeg executable was not found on PATH. "
        "Install ffmpeg or pass --ffmpeg-location."
    )


def _find_ffprobe(ffmpeg_path: Path) -> Path | None:
    """Locate ffprobe alongside ffmpeg_path or on system PATH."""
    parent = ffmpeg_path.parent
    for name in _executable_names("ffprobe"):
        candidate = parent / name
        if candidate.is_file():
            return candidate
    found = shutil.which("ffprobe")
    return Path(found) if found else None


def _probe_file_has_audio(file_path: Path, ffprobe_path: Path) -> bool | None:
    """Probe a media file with ffprobe; return True/False if decisive, else None."""
    try:
        proc = subprocess.run(
            [
                str(ffprobe_path),
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "csv=p=0",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return bool(proc.stdout.strip())


def _has_audio_from_info(info: dict[str, Any]) -> bool | None:
    """Determine from yt-dlp metadata whether a video has audio, or None if unknown."""
    req_formats = info.get("requested_formats")
    if isinstance(req_formats, list) and req_formats:
        fmt_dicts = [fmt for fmt in req_formats if isinstance(fmt, dict)]
        if fmt_dicts:
            for fmt in fmt_dicts:
                acodec = fmt.get("acodec")
                vcodec = fmt.get("vcodec")
                if isinstance(acodec, str) and acodec.strip() and acodec.strip().lower() != "none":
                    return True
                if (
                    isinstance(vcodec, str)
                    and vcodec.strip().lower() == "none"
                    and acodec is not None
                    and not (isinstance(acodec, str) and acodec.strip().lower() == "none")
                ):
                    return True
            if all(
                isinstance(fmt.get("acodec"), str) and fmt["acodec"].strip().lower() == "none"
                for fmt in fmt_dicts
            ):
                return False

    acodec = info.get("acodec")
    if isinstance(acodec, str) and acodec.strip():
        return acodec.strip().lower() != "none"

    req_downloads = info.get("requested_downloads")
    if isinstance(req_downloads, list) and req_downloads:
        dl_dicts = [dl for dl in req_downloads if isinstance(dl, dict)]
        if dl_dicts:
            sub_results = [_has_audio_from_info(dl) for dl in dl_dicts]
            if any(result is True for result in sub_results):
                return True
            if all(result is False for result in sub_results):
                return False

    formats = info.get("formats")
    if isinstance(formats, list) and formats:
        fmt_dicts = [fmt for fmt in formats if isinstance(fmt, dict)]
        if fmt_dicts and all(
            isinstance(fmt.get("acodec"), str) and fmt["acodec"].strip().lower() == "none"
            for fmt in fmt_dicts
        ):
            return False

    return None


def _has_video_formats(entry: dict[str, Any]) -> bool:
    """Return True when entry['formats'] contains at least one video stream."""
    formats = entry.get("formats")
    if not isinstance(formats, list):
        return False
    return any(
        isinstance(fmt, dict)
        and isinstance(fmt.get("vcodec"), str)
        and fmt["vcodec"].strip().lower() != "none"
        for fmt in formats
    )


def _url_has_image_extension(url: Any) -> bool:
    """Return True if url points to a known static image file extension."""
    if not isinstance(url, str) or not url.strip():
        return False
    path = urlparse(url.strip()).path.lower()
    return any(path.endswith(f".{ext}") for ext in _IMAGE_EXTENSIONS)


def _is_video_entry(entry: dict[str, Any]) -> bool:
    """Filter out non-video album items (static images or audio-only entries)."""
    ext = entry.get("ext")
    norm_ext = ext.strip().lstrip(".").lower() if isinstance(ext, str) else ""
    if norm_ext in _IMAGE_EXTENSIONS:
        return False

    vcodec = entry.get("vcodec")
    if isinstance(vcodec, str) and vcodec.strip().lower() == "none" and not _has_video_formats(entry):
        return False

    if not norm_ext and not _has_video_formats(entry):
        if _url_has_image_extension(entry.get("url")):
            return False

    return True


def _extract_entries(info: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Return normalized playlist entries if info represents a playlist/album, else None."""
    if "entries" not in info:
        return None
    raw_entries = info["entries"]
    if raw_entries is None:
        return None
    if isinstance(raw_entries, (str, bytes, dict)) or not isinstance(raw_entries, Iterable):
        return None
    return [entry for entry in raw_entries if isinstance(entry, dict)]


def _entry_download_url(entry: dict[str, Any], parent_url: str) -> str:
    """Select the best yt-dlp target URL for an album entry."""
    if entry.get("_type") in ("url", "url_transparent"):
        for key in ("url", "webpage_url", "original_url"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

    for key in ("webpage_url", "original_url", "url"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip() and value.strip() != parent_url:
            return value.strip()

    for key in ("webpage_url", "url", "original_url"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    return parent_url


def _extract_extra_headers(entry: dict[str, Any], item_url: str) -> dict[str, str] | None:
    """Preserve per-entry HTTP headers when downloading a direct URL instead of webpage_url."""
    headers = entry.get("http_headers")
    if item_url != entry.get("webpage_url") and isinstance(headers, dict):
        return headers
    return None


def _is_partial_file(path: Path) -> bool:
    """Return True if path has a temporary/partial download suffix."""
    lower_name = path.name.lower()
    return any(lower_name.endswith(suffix) for suffix in _PARTIAL_SUFFIXES)


def _find_staged_media(item_stage_dir: Path, stem: str, dl_info: Any) -> Path:
    """Locate the downloaded media file inside item_stage_dir."""
    expected_mp4 = item_stage_dir / f"{stem}.mp4"
    if expected_mp4.is_file():
        return expected_mp4

    resolved_stage = item_stage_dir.resolve()
    candidates_from_info: list[Path] = []
    if isinstance(dl_info, dict):
        req_downloads = dl_info.get("requested_downloads")
        if isinstance(req_downloads, list):
            for dl in req_downloads:
                if isinstance(dl, dict):
                    for key in ("filepath", "filename"):
                        raw = dl.get(key)
                        if isinstance(raw, str) and raw:
                            candidates_from_info.append(Path(raw))
        for key in ("filepath", "_filename"):
            raw = dl_info.get(key)
            if isinstance(raw, str) and raw:
                candidates_from_info.append(Path(raw))

    for candidate in candidates_from_info:
        try:
            if (
                candidate.is_file()
                and candidate.resolve().is_relative_to(resolved_stage)
                and not _is_partial_file(candidate)
            ):
                return candidate
        except OSError:
            continue

    if item_stage_dir.is_dir():
        files = [p for p in item_stage_dir.iterdir() if p.is_file() and not _is_partial_file(p)]
        for preferred in files:
            if preferred.suffix.lower() == ".mp4":
                return preferred
        for matching_stem in files:
            if matching_stem.stem == stem:
                return matching_stem
        if files:
            return files[0]

    raise RuntimeError("yt-dlp completed without producing an output media file.")


def _ensure_mp4(staged_path: Path, ffmpeg_path: Path) -> Path:
    """Convert/remux a non-MP4 staged file into an MP4 container via ffmpeg."""
    if staged_path.suffix.lower() == ".mp4":
        return staged_path

    mp4_path = staged_path.with_suffix(".mp4")
    remux_cmd = [
        str(ffmpeg_path),
        "-y",
        "-i",
        str(staged_path),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(mp4_path),
    ]
    proc = subprocess.run(
        remux_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0 or not mp4_path.is_file():
        mp4_path.unlink(missing_ok=True)
        transcode_cmd = [
            str(ffmpeg_path),
            "-y",
            "-i",
            str(staged_path),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
        proc2 = subprocess.run(
            transcode_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc2.returncode != 0 or not mp4_path.is_file():
            mp4_path.unlink(missing_ok=True)
            err = (proc2.stderr or proc.stderr or "ffmpeg failed").strip()
            raise RuntimeError(f"Failed to convert {staged_path.name} to MP4: {err}")

    staged_path.unlink(missing_ok=True)
    return mp4_path


def _clean_stage_dir(stage_dir: Path, tmp_root: Path) -> None:
    """Remove per-post staging directory and prune empty parent temp root."""
    shutil.rmtree(stage_dir, ignore_errors=True)
    if tmp_root.is_dir():
        try:
            tmp_root.rmdir()
        except OSError:
            pass


def _default_ydl_factory(opts: dict[str, Any]) -> Any:
    """Instantiate a real yt_dlp.YoutubeDL instance with the given options."""
    return yt_dlp.YoutubeDL(opts)


class VideoDownloader:
    """Download single videos and multi-video albums via yt-dlp and ffmpeg."""

    def __init__(
        self,
        ffmpeg_path: Path,
        *,
        cookies_path: Path | None = None,
        cookies_from_browser: str | None = None,
        download_delay: float = 0.5,
        verbose: bool = False,
        tz: tzinfo | None = None,
        ydl_factory: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self.ffmpeg_path = Path(ffmpeg_path)
        self.cookies_path = Path(cookies_path) if cookies_path is not None else None
        self.cookies_from_browser = (
            cookies_from_browser.strip() if isinstance(cookies_from_browser, str) and cookies_from_browser.strip() else None
        )
        self.download_delay = download_delay
        self.verbose = verbose
        self.tz = tz
        self._ydl_factory = ydl_factory or _default_ydl_factory
        self._has_requested_host = False

    def _throttle(self) -> None:
        """Sleep between outbound yt-dlp requests when download_delay > 0."""
        if self._has_requested_host and self.download_delay > 0:
            time.sleep(self.download_delay)
        self._has_requested_host = True

    def _build_ydl_opts(
        self,
        *,
        outtmpl: str | None = None,
        single_item: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Build a fresh yt-dlp option dict."""
        opts: dict[str, Any] = {
            "format": _DEFAULT_FORMAT,
            "merge_output_format": "mp4",
            "ffmpeg_location": str(self.ffmpeg_path.parent),
            "quiet": not self.verbose,
            "no_warnings": not self.verbose,
            "noprogress": True,
        }
        if outtmpl is not None:
            opts["outtmpl"] = outtmpl
        if single_item:
            opts["noplaylist"] = True
        if self.cookies_path is not None:
            opts["cookiefile"] = str(self.cookies_path)
        if self.cookies_from_browser is not None:
            opts["cookiesfrombrowser"] = _parse_cookies_from_browser(self.cookies_from_browser)
        if extra_headers:
            opts["http_headers"] = dict(extra_headers)
        return opts

    def _extract_url_metadata(self, url: str) -> dict[str, Any]:
        """Run non-downloading metadata extraction for url."""
        self._throttle()
        headers = _url_extra_headers(url)
        with self._ydl_factory(self._build_ydl_opts(extra_headers=headers)) as ydl:
            info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict):
            raise RuntimeError(f"yt-dlp returned no metadata for {url}")
        return info

    def _extract_metadata(self, target: MediaTarget) -> tuple[str, dict[str, Any]]:
        """Extract metadata for target, falling back on v.redd.it when appropriate."""
        try:
            return target.url, self._extract_url_metadata(target.url)
        except Exception:
            if target.is_native_video and target.fallback_url and target.fallback_url != target.url:
                return target.fallback_url, self._extract_url_metadata(target.fallback_url)
            raise

    def _download_item(
        self,
        *,
        item_url: str,
        item_key: str,
        target_filename: str,
        item_index: int,
        total_items: int,
        pre_info: dict[str, Any],
        output_dir: Path,
        item_stage_dir: Path,
        skip_silent: bool,
        on_item_progress: Callable[[int, int, str], None] | None,
        extra_headers: dict[str, str] | None = None,
        throttle_before_download: bool = False,
    ) -> tuple[str, str | None]:
        """Download a single video item to staging, verify audio if needed, and move to output_dir."""
        if skip_silent and _has_audio_from_info(pre_info) is False:
            return "skipped_silent", None

        if throttle_before_download:
            self._throttle()

        if on_item_progress is not None:
            on_item_progress(item_index, total_items, target_filename)

        stage_stem = f"item_{item_key}"
        outtmpl = str(item_stage_dir / f"{stage_stem}.%(ext)s")
        merged_headers = _merge_headers(_url_extra_headers(item_url), extra_headers)
        opts = self._build_ydl_opts(
            outtmpl=outtmpl,
            single_item=True,
            extra_headers=merged_headers,
        )

        with self._ydl_factory(opts) as ydl:
            dl_info = ydl.extract_info(item_url, download=True)

        staged_media = _find_staged_media(item_stage_dir, stage_stem, dl_info)
        if skip_silent:
            post_audio = _has_audio_from_info(dl_info) if isinstance(dl_info, dict) else None
            if post_audio is None:
                ffprobe_path = _find_ffprobe(self.ffmpeg_path)
                if ffprobe_path is not None:
                    post_audio = _probe_file_has_audio(staged_media, ffprobe_path)
            if post_audio is False:
                return "skipped_silent", None

        staged_mp4 = _ensure_mp4(staged_media, self.ffmpeg_path)

        output_dir.mkdir(parents=True, exist_ok=True)
        os.replace(staged_mp4, output_dir / target_filename)
        return "downloaded", target_filename

    def _download_single_target(
        self,
        *,
        target: MediaTarget,
        active_url: str,
        entry: dict[str, Any],
        from_playlist: bool,
        output_dir: Path,
        stage_dir: Path,
        archive: DownloadArchive,
        skip_silent: bool,
        on_item_progress: Callable[[int, int, str], None] | None,
    ) -> DownloadOutcome:
        """Download a post that resolved to a single video."""
        post = target.post
        post_id = post.post_id
        item_url = _entry_download_url(entry, active_url) if from_playlist else active_url
        extra_headers = _extract_extra_headers(entry, item_url) if from_playlist else None
        filename = build_video_filename(post.created_utc, post.title, post_id, tz=self.tz)
        item_stage = stage_dir / "0"

        try:
            status, saved = self._download_item(
                item_url=item_url,
                item_key="0",
                target_filename=filename,
                item_index=1,
                total_items=1,
                pre_info=entry,
                output_dir=output_dir,
                item_stage_dir=item_stage,
                skip_silent=skip_silent,
                on_item_progress=on_item_progress,
                extra_headers=extra_headers,
            )
        except Exception as exc:
            if not (
                target.is_native_video
                and target.fallback_url
                and target.fallback_url != item_url
                and active_url != target.fallback_url
            ):
                return DownloadOutcome(post_id=post_id, status="failed", files=[], error=_clean_error(exc))

            shutil.rmtree(item_stage, ignore_errors=True)
            try:
                fb_info = self._extract_url_metadata(target.fallback_url)
                status, saved = self._download_item(
                    item_url=target.fallback_url,
                    item_key="0",
                    target_filename=filename,
                    item_index=1,
                    total_items=1,
                    pre_info=fb_info,
                    output_dir=output_dir,
                    item_stage_dir=item_stage,
                    skip_silent=skip_silent,
                    on_item_progress=on_item_progress,
                )
            except Exception as fb_exc:
                return DownloadOutcome(post_id=post_id, status="failed", files=[], error=_clean_error(fb_exc))

        if status == "skipped_silent" or saved is None:
            return DownloadOutcome(post_id=post_id, status="skipped_silent", files=[])

        archive.record_item(post_id, target.url, "0", saved, complete=True)
        return DownloadOutcome(post_id=post_id, status="downloaded", files=[saved])

    def _download_album_target(
        self,
        *,
        target: MediaTarget,
        active_url: str,
        video_entries: list[dict[str, Any]],
        output_dir: Path,
        stage_dir: Path,
        archive: DownloadArchive,
        skip_silent: bool,
        on_item_progress: Callable[[int, int, str], None] | None,
    ) -> DownloadOutcome:
        """Download all video entries in a multi-video album with per-item resume."""
        post = target.post
        post_id = post.post_id
        total_items = len(video_entries)
        completed_keys = archive.completed_item_keys(post_id)

        saved_files: list[str] = []
        errors: list[str] = []
        already_existing = 0
        skipped_silent_items = 0
        attempted_download = False

        for idx, entry in enumerate(video_entries, start=1):
            item_key = str(idx)
            filename = build_video_filename(
                post.created_utc,
                post.title,
                post_id,
                item_index=idx,
                total_items=total_items,
                tz=self.tz,
            )
            if item_key in completed_keys:
                already_existing += 1
                continue

            item_url = _entry_download_url(entry, active_url)
            extra_headers = _extract_extra_headers(entry, item_url)
            item_stage = stage_dir / item_key
            will_download = not (skip_silent and _has_audio_from_info(entry) is False)

            try:
                status, saved = self._download_item(
                    item_url=item_url,
                    item_key=item_key,
                    target_filename=filename,
                    item_index=idx,
                    total_items=total_items,
                    pre_info=entry,
                    output_dir=output_dir,
                    item_stage_dir=item_stage,
                    skip_silent=skip_silent,
                    on_item_progress=on_item_progress,
                    extra_headers=extra_headers,
                    throttle_before_download=attempted_download,
                )
                if status == "skipped_silent" or saved is None:
                    skipped_silent_items += 1
                else:
                    archive.record_item(post_id, target.url, item_key, saved, complete=False)
                    saved_files.append(saved)
            except Exception as exc:
                errors.append(f"item {idx}/{total_items} ({item_url}): {_clean_error(exc)}")
            finally:
                shutil.rmtree(item_stage, ignore_errors=True)
                if will_download:
                    attempted_download = True

        if errors:
            return DownloadOutcome(
                post_id=post_id,
                status="failed",
                files=saved_files,
                error="; ".join(errors),
            )

        if skipped_silent_items > 0:
            if saved_files:
                return DownloadOutcome(post_id=post_id, status="downloaded", files=saved_files)
            if already_existing > 0:
                return DownloadOutcome(post_id=post_id, status="skipped_existing", files=[])
            return DownloadOutcome(post_id=post_id, status="skipped_silent", files=[])

        archive.mark_complete(post_id, target.url)
        if saved_files:
            return DownloadOutcome(post_id=post_id, status="downloaded", files=saved_files)
        return DownloadOutcome(post_id=post_id, status="skipped_existing", files=[])

    def download_target(
        self,
        target: MediaTarget,
        output_dir: Path,
        archive: DownloadArchive,
        *,
        skip_silent: bool = False,
        on_item_progress: Callable[[int, int, str], None] | None = None,
    ) -> DownloadOutcome:
        """Download a single video or multi-video album target into output_dir."""
        post_id = target.post.post_id
        if archive.is_post_complete(post_id):
            return DownloadOutcome(post_id=post_id, status="skipped_existing", files=[])

        tmp_root = output_dir / _TMP_DIR_NAME
        stage_dir = tmp_root / post_id

        try:
            try:
                active_url, info = self._extract_metadata(target)
            except Exception as exc:
                return DownloadOutcome(post_id=post_id, status="failed", files=[], error=_clean_error(exc))

            raw_entries = _extract_entries(info)
            if raw_entries is not None:
                video_entries = [entry for entry in raw_entries if _is_video_entry(entry)]
                if not video_entries:
                    return DownloadOutcome(
                        post_id=post_id,
                        status="failed",
                        files=[],
                        error="Album contained no downloadable video entries.",
                    )
                if len(video_entries) == 1:
                    return self._download_single_target(
                        target=target,
                        active_url=active_url,
                        entry=video_entries[0],
                        from_playlist=True,
                        output_dir=output_dir,
                        stage_dir=stage_dir,
                        archive=archive,
                        skip_silent=skip_silent,
                        on_item_progress=on_item_progress,
                    )
                return self._download_album_target(
                    target=target,
                    active_url=active_url,
                    video_entries=video_entries,
                    output_dir=output_dir,
                    stage_dir=stage_dir,
                    archive=archive,
                    skip_silent=skip_silent,
                    on_item_progress=on_item_progress,
                )

            return self._download_single_target(
                target=target,
                active_url=active_url,
                entry=info,
                from_playlist=False,
                output_dir=output_dir,
                stage_dir=stage_dir,
                archive=archive,
                skip_silent=skip_silent,
                on_item_progress=on_item_progress,
            )
        finally:
            _clean_stage_dir(stage_dir, tmp_root)
