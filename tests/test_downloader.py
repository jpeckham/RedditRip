"""Tests for yt-dlp video & multi-video album downloader."""

from datetime import timezone
from pathlib import Path
import subprocess

import pytest

from redditrip.archive import DownloadArchive
from redditrip.downloader import (
    FfmpegNotFoundError,
    VideoDownloader,
    _ensure_mp4,
    _probe_file_has_audio,
    find_ffmpeg,
)
from redditrip.models import MediaTarget, RedditPost


class FakeYDL:
    def __init__(self, opts, responses, fail_urls=None):
        self.opts = opts
        self.responses = responses
        self.fail_urls = fail_urls or set()
        self.seen_calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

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


def _target(
    url: str,
    post_id: str = "p1",
    fallback: str | None = None,
    native: bool = False,
) -> MediaTarget:
    post = RedditPost(
        post_id,
        "flicks",
        "Great Clip",
        1763164800,
        f"/r/flicks/comments/{post_id}/x/",
        {},
    )
    return MediaTarget(
        post=post,
        url=url,
        fallback_url=fallback,
        host="redgifs.com",
        is_native_video=native,
    )


def test_find_ffmpeg_missing_raises(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(FfmpegNotFoundError):
        find_ffmpeg(None)

    fake_exe = tmp_path / "ffmpeg.exe"
    fake_exe.write_bytes(b"")
    assert find_ffmpeg(fake_exe) == fake_exe
    assert find_ffmpeg(tmp_path) == fake_exe

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(FfmpegNotFoundError):
        find_ffmpeg(empty_dir)

    with pytest.raises(FfmpegNotFoundError):
        find_ffmpeg(tmp_path / "missing.exe")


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
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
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
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses, fail_urls={dash}),
    )
    arc = DownloadArchive(tmp_path)
    out = dl.download_target(
        _target(dash, post_id="p9", fallback=perma, native=True),
        tmp_path,
        arc,
        skip_silent=True,
    )
    assert out.status == "skipped_silent"
    assert out.files == []
    assert not list(tmp_path.glob("*.mp4"))
    assert not arc.is_post_complete("p9")


def test_native_vreddit_does_not_retry_when_fallback_equals_url(tmp_path: Path):
    perma = "https://www.reddit.com/r/flicks/comments/p10/x/"
    seen_ydls = []

    def factory(opts):
        ydl = FakeYDL(opts, {}, fail_urls={perma})
        seen_ydls.append(ydl)
        return ydl

    dl = VideoDownloader(Path("ffmpeg"), download_delay=0, tz=timezone.utc, ydl_factory=factory)
    arc = DownloadArchive(tmp_path)
    out = dl.download_target(
        _target(perma, post_id="p10", fallback=perma, native=True),
        tmp_path,
        arc,
    )
    assert out.status == "failed"
    assert out.error is not None and "boom" in out.error
    all_calls = [c[0] for y in seen_ydls for c in y.seen_calls]
    assert all_calls == [perma]


def test_skip_silent_does_not_mark_complete_and_allows_future_download(tmp_path: Path):
    url = "https://www.redgifs.com/watch/silent1"
    responses = {url: {"id": "silent1", "ext": "mp4", "acodec": "none", "vcodec": "h264"}}
    dl = VideoDownloader(
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses),
    )
    arc = DownloadArchive(tmp_path)

    out1 = dl.download_target(_target(url, post_id="sil1"), tmp_path, arc, skip_silent=True)
    assert out1.status == "skipped_silent"
    assert out1.files == []
    assert not arc.is_post_complete("sil1")

    # Future run without --skip-silent still downloads it
    out2 = dl.download_target(_target(url, post_id="sil1"), tmp_path, arc, skip_silent=False)
    assert out2.status == "downloaded"
    assert len(out2.files) == 1
    assert (tmp_path / out2.files[0]).exists()
    assert arc.is_post_complete("sil1")


def test_album_mixed_audio_and_silent_under_skip_silent(tmp_path: Path):
    album_url = "https://www.erome.com/a/mix1"
    v1_url = "https://www.erome.com/v/audio1"
    v2_url = "https://www.erome.com/v/silent2"
    responses = {
        album_url: {
            "_type": "playlist",
            "entries": [
                {"id": "v1", "webpage_url": v1_url, "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
                {"id": "v2", "webpage_url": v2_url, "ext": "mp4", "acodec": "none", "vcodec": "h264"},
            ],
        },
        v1_url: {"id": "v1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
        v2_url: {"id": "v2", "ext": "mp4", "acodec": "none", "vcodec": "h264"},
    }
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses),
    )

    out1 = dl.download_target(_target(album_url, post_id="mix1"), tmp_path, arc, skip_silent=True)
    assert out1.status == "downloaded"
    assert out1.files == ["2025-11-15 - Great Clip [mix1 - 01].mp4"]
    assert (tmp_path / out1.files[0]).exists()
    assert not (tmp_path / "2025-11-15 - Great Clip [mix1 - 02].mp4").exists()
    assert not arc.is_post_complete("mix1")

    # Follow-up run without --skip-silent downloads only the remaining silent item and completes post
    out2 = dl.download_target(_target(album_url, post_id="mix1"), tmp_path, arc, skip_silent=False)
    assert out2.status == "downloaded"
    assert out2.files == ["2025-11-15 - Great Clip [mix1 - 02].mp4"]
    assert (tmp_path / out2.files[0]).exists()
    assert arc.is_post_complete("mix1")


def test_album_with_single_filtered_video_uses_single_filename(tmp_path: Path):
    album_url = "https://imgur.com/a/singlevid"
    v1_url = "https://imgur.com/v1"
    responses = {
        album_url: {
            "_type": "playlist",
            "entries": [
                {"id": "img1", "url": "https://i.imgur.com/1.png", "ext": "png", "vcodec": "none"},
                {"id": "v1", "webpage_url": v1_url, "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
            ],
        },
        v1_url: {"id": "v1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
    }
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses),
    )
    out = dl.download_target(_target(album_url, post_id="sv1"), tmp_path, arc)
    assert out.status == "downloaded"
    assert out.files == ["2025-11-15 - Great Clip [sv1].mp4"]
    assert (tmp_path / out.files[0]).exists()


def test_skip_silent_probes_with_ffprobe_when_metadata_indeterminate(tmp_path: Path, monkeypatch):
    url = "https://www.redgifs.com/watch/unknown_audio"
    responses = {url: {"id": "u1", "ext": "mp4", "vcodec": "h264"}}

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_ffmpeg = fake_bin / "ffmpeg.exe"
    fake_ffprobe = fake_bin / "ffprobe.exe"
    fake_ffmpeg.write_bytes(b"")
    fake_ffprobe.write_bytes(b"")

    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="", stderr=""),
    )
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        fake_ffmpeg,
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses),
    )
    out_silent = dl.download_target(_target(url, post_id="u1"), tmp_path, arc, skip_silent=True)
    assert out_silent.status == "skipped_silent"
    assert out_silent.files == []
    assert not list(tmp_path.glob("*.mp4"))
    assert not arc.is_post_complete("u1")

    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="audio\n", stderr=""),
    )
    out_audio = dl.download_target(_target(url, post_id="u1"), tmp_path, arc, skip_silent=True)
    assert out_audio.status == "downloaded"
    assert len(out_audio.files) == 1
    assert (tmp_path / out_audio.files[0]).exists()
    assert arc.is_post_complete("u1")


def test_ydl_options_and_progress_callback(tmp_path: Path):
    album_url = "https://www.erome.com/a/prog"
    v1_url = "https://www.erome.com/v/p1"
    v2_url = "https://www.erome.com/v/p2"
    responses = {
        album_url: {
            "_type": "playlist",
            "entries": [
                {"id": "v1", "webpage_url": v1_url, "ext": "mp4", "requested_formats": [{"vcodec": "h264", "acodec": "none"}, {"vcodec": "none", "acodec": "aac"}]},
                {"id": "v2", "webpage_url": v2_url, "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
            ],
        },
        v1_url: {"id": "v1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
        v2_url: {"id": "v2", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
    }
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    seen = []

    def factory(opts):
        ydl = FakeYDL(opts, responses)
        seen.append(ydl)
        return ydl

    progress = []
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("C:/ffmpeg/bin/ffmpeg.exe"),
        cookies_path=cookies,
        download_delay=0,
        verbose=False,
        tz=timezone.utc,
        ydl_factory=factory,
    )
    out = dl.download_target(
        _target(album_url, post_id="prog1"),
        tmp_path,
        arc,
        on_item_progress=lambda i, n, name: progress.append((i, n, name)),
    )
    assert out.status == "downloaded"
    assert progress == [
        (1, 2, "2025-11-15 - Great Clip [prog1 - 01].mp4"),
        (2, 2, "2025-11-15 - Great Clip [prog1 - 02].mp4"),
    ]
    opts = seen[0].seen_calls[0][2]
    assert opts["format"] == "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
    assert opts["merge_output_format"] == "mp4"
    assert opts["ffmpeg_location"] == str(Path("C:/ffmpeg/bin"))
    assert opts["quiet"] is True
    assert opts["no_warnings"] is True
    assert opts["noprogress"] is True
    assert opts["cookiefile"] == str(cookies)


def test_keyboard_interrupt_cleans_staging_dir(tmp_path: Path):
    url = "https://www.redgifs.com/watch/interrupted"

    class InterruptingYDL(FakeYDL):
        def extract_info(self, u, download=True):
            if download:
                outtmpl = self.opts["outtmpl"]
                p = Path(
                    (outtmpl["default"] if isinstance(outtmpl, dict) else outtmpl).replace(
                        "%(ext)s", "mp4.part"
                    )
                )
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"partial")
                raise KeyboardInterrupt()
            return {"id": "int1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"}

    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: InterruptingYDL(opts, {}),
    )
    with pytest.raises(KeyboardInterrupt):
        dl.download_target(_target(url, post_id="int1"), tmp_path, arc)
    assert not (tmp_path / ".redditrip-tmp" / "int1").exists()
    assert not list(tmp_path.glob("*.part"))


def test_album_with_no_videos_returns_failed(tmp_path: Path):
    album_url = "https://imgur.com/a/onlyimages"
    responses = {
        album_url: {
            "_type": "playlist",
            "entries": [
                {"id": "img1", "url": "https://i.imgur.com/1.jpg", "ext": "jpg", "vcodec": "none"},
                {"id": "img2", "url": "https://i.imgur.com/2.png"},
            ],
        }
    }
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses),
    )
    out = dl.download_target(_target(album_url, post_id="imgonly"), tmp_path, arc)
    assert out.status == "failed"
    assert out.files == []
    assert out.error is not None and "no downloadable video" in out.error.lower()


def test_non_mp4_staged_output_remuxes_to_mp4(tmp_path: Path, monkeypatch):
    url = "https://cdn.example.org/clip.webm"
    responses = {url: {"id": "w1", "ext": "webm", "acodec": "opus", "vcodec": "vp9"}}

    class WebmYDL(FakeYDL):
        def extract_info(self, u, download=True):
            self.seen_calls.append((u, download, dict(self.opts)))
            info = self.responses[u]
            if download:
                outtmpl = self.opts["outtmpl"]
                out_path = Path(outtmpl.replace("%(ext)s", "webm"))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"fake-webm-data")
            return info

    ffmpeg_calls = []

    def fake_run(cmd, **kwargs):
        ffmpeg_calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"converted-mp4-data")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("C:/ffmpeg/bin/ffmpeg.exe"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: WebmYDL(opts, responses),
    )
    out = dl.download_target(_target(url, post_id="webm1"), tmp_path, arc)
    assert out.status == "downloaded"
    assert len(ffmpeg_calls) == 1
    assert (tmp_path / out.files[0]).read_bytes() == b"converted-mp4-data"


def test_download_delay_sleeps_between_album_items(tmp_path: Path, monkeypatch):
    album_url = "https://www.erome.com/a/delay1"
    v1_url = "https://www.erome.com/v/1"
    v2_url = "https://www.erome.com/v/2"
    responses = {
        album_url: {
            "_type": "playlist",
            "entries": [
                {"id": "v1", "webpage_url": v1_url, "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
                {"id": "v2", "webpage_url": v2_url, "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
            ],
        },
        v1_url: {"id": "v1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
        v2_url: {"id": "v2", "ext": "mp4", "acodec": "aac", "vcodec": "h264"},
    }
    sleeps = []
    monkeypatch.setattr("redditrip.downloader.time.sleep", lambda s: sleeps.append(s))

    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("ffmpeg"),
        download_delay=0.25,
        tz=timezone.utc,
        ydl_factory=lambda opts: FakeYDL(opts, responses),
    )
    out = dl.download_target(_target(album_url, post_id="d1"), tmp_path, arc)
    assert out.status == "downloaded"
    assert sleeps == [0.25]


def test_subprocess_run_uses_utf8_replace_in_probe_and_ensure_mp4(tmp_path: Path, monkeypatch):
    seen_kwargs: list[dict] = []

    def fake_run(cmd, **kwargs):
        seen_kwargs.append((cmd, kwargs))
        if "ffprobe" in Path(cmd[0]).name.lower():
            return subprocess.CompletedProcess(cmd, 0, stdout="audio\n", stderr="")
        if "-c" in cmd and "copy" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="remux fail")
        Path(cmd[-1]).write_bytes(b"mp4")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)

    webm_path = tmp_path / "clip.webm"
    webm_path.write_bytes(b"webm")
    assert _probe_file_has_audio(webm_path, Path("C:/ffmpeg/bin/ffprobe.exe")) is True

    mp4_path = _ensure_mp4(webm_path, Path("C:/ffmpeg/bin/ffmpeg.exe"))
    assert mp4_path == tmp_path / "clip.mp4"
    assert len(seen_kwargs) == 3
    for _, kw in seen_kwargs:
        assert kw.get("encoding") == "utf-8"
        assert kw.get("errors") == "replace"


def test_skip_silent_non_mp4_skips_before_ffmpeg_remux(tmp_path: Path, monkeypatch):
    url_probe = "https://cdn.example.org/silent_unknown.webm"
    url_info = "https://cdn.example.org/silent_known.webm"
    responses = {
        url_probe: {"id": "w1", "ext": "webm", "vcodec": "vp9"},
        url_info: {"id": "w2", "ext": "webm", "vcodec": "vp9"},
    }

    class WebmSilentYDL(FakeYDL):
        def extract_info(self, u, download=True):
            self.seen_calls.append((u, download, dict(self.opts)))
            info = dict(self.responses[u])
            if download:
                outtmpl = self.opts["outtmpl"]
                out_path = Path(outtmpl.replace("%(ext)s", "webm"))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"fake-webm-data")
                if u == url_info:
                    info["acodec"] = "none"
            return info

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_ffmpeg = fake_bin / "ffmpeg.exe"
    fake_ffprobe = fake_bin / "ffprobe.exe"
    fake_ffmpeg.write_bytes(b"")
    fake_ffprobe.write_bytes(b"")

    run_calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        run_calls.append(cmd)
        if Path(cmd[0]).name.lower().startswith("ffmpeg"):
            raise AssertionError("ffmpeg remux must not run on silent non-MP4 clips")
        assert Path(cmd[-1]).suffix.lower() == ".webm"
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        fake_ffmpeg,
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: WebmSilentYDL(opts, responses),
    )

    out_probe = dl.download_target(_target(url_probe, post_id="sp1"), tmp_path, arc, skip_silent=True)
    assert out_probe.status == "skipped_silent"
    assert len(run_calls) == 1
    assert Path(run_calls[0][0]).name.lower().startswith("ffprobe")

    out_info = dl.download_target(_target(url_info, post_id="sp2"), tmp_path, arc, skip_silent=True)
    assert out_info.status == "skipped_silent"
    assert len(run_calls) == 1
    assert not list(tmp_path.glob("*.mp4"))


def test_native_vreddit_does_not_retry_when_active_url_already_fallback(tmp_path: Path):
    dash = "https://v.redd.it/abc/DASHPlaylist.mpd"
    perma = "https://www.reddit.com/r/flicks/comments/p11/x/"
    stream = "https://v.redd.it/abc/DASH_720.mp4"
    responses = {
        perma: {
            "_type": "playlist",
            "entries": [{"id": "p11", "url": stream, "ext": "mp4", "acodec": "aac", "vcodec": "h264"}],
        }
    }
    seen_ydls = []

    def factory(opts):
        ydl = FakeYDL(opts, responses, fail_urls={dash, stream})
        seen_ydls.append(ydl)
        return ydl

    dl = VideoDownloader(Path("ffmpeg"), download_delay=0, tz=timezone.utc, ydl_factory=factory)
    arc = DownloadArchive(tmp_path)
    out = dl.download_target(_target(dash, post_id="p11", fallback=perma, native=True), tmp_path, arc)
    assert out.status == "failed"
    all_calls = [(c[0], c[1]) for y in seen_ydls for c in y.seen_calls]
    assert all_calls == [(dash, False), (perma, False), (stream, True)]


def test_preview_redd_it_sets_accept_wildcard_header_and_strips_ansi_errors(tmp_path: Path):
    preview_url = "https://cf.preview.redd.it/samplegif02.gif?width=379&format=mp4&s=abc"
    responses = {preview_url: {"id": "gif123", "ext": "mp4", "acodec": "none", "vcodec": "h264"}}
    seen_opts = []

    def factory(opts):
        seen_opts.append(dict(opts))
        return FakeYDL(opts, responses)

    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(Path("ffmpeg"), download_delay=0, tz=timezone.utc, ydl_factory=factory)
    out = dl.download_target(_target(preview_url, post_id="gif123", native=True), tmp_path, arc)
    assert out.status == "downloaded"
    assert len(seen_opts) == 2
    assert all(o.get("http_headers", {}).get("Accept") == "*/*" for o in seen_opts)

    class AnsiErrorYDL(FakeYDL):
        def extract_info(self, url, download=True):
            raise RuntimeError("\x1b[0;31mERROR:\x1b[0m [Reddit] Account auth required")

    dl_err = VideoDownloader(
        Path("ffmpeg"),
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=lambda opts: AnsiErrorYDL(opts, {}),
    )
    out_err = dl_err.download_target(_target("https://www.redgifs.com/watch/fail", post_id="f1"), tmp_path, arc)
    assert out_err.status == "failed"
    assert out_err.error == "ERROR: [Reddit] Account auth required"


def test_cookies_from_browser_option_passed_to_ydl(tmp_path: Path):
    url = "https://www.redgifs.com/watch/c1"
    responses = {url: {"id": "c1", "ext": "mp4", "acodec": "aac", "vcodec": "h264"}}
    seen_opts = []

    def factory(opts):
        seen_opts.append(dict(opts))
        return FakeYDL(opts, responses)

    arc = DownloadArchive(tmp_path)
    dl = VideoDownloader(
        Path("ffmpeg"),
        cookies_from_browser="firefox:throwaway",
        download_delay=0,
        tz=timezone.utc,
        ydl_factory=factory,
    )
    out = dl.download_target(_target(url, post_id="c1"), tmp_path, arc)
    assert out.status == "downloaded"
    assert seen_opts[0]["cookiesfrombrowser"] == ("firefox", "throwaway")
