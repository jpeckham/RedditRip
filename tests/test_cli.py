import json
from pathlib import Path
import pytest
from typer.testing import CliRunner

from redditrip.archive import ARCHIVE_FILENAME
from redditrip.cli import InputValidationError, SourceMode, app, run_download
from redditrip.downloader import FfmpegNotFoundError
from redditrip.models import DownloadOutcome, RedditPost
from redditrip.sources import DiscoveryResult

runner = CliRunner()


def _post(pid: str, url: str, *, created_utc: int = 1763164800) -> RedditPost:
    return RedditPost(
        pid,
        "flicks",
        f"Title {pid}",
        created_utc,
        f"/r/flicks/comments/{pid}/t/",
        {"url": url},
    )


def test_cli_dry_run_does_not_download_and_respects_allowlist(tmp_path: Path, monkeypatch):
    posts = [
        _post("p1", "https://www.redgifs.com/watch/a"),
        _post("p2", "https://i.redd.it/pic.jpg"),
        _post("p3", "https://promo.example.com/x"),
    ]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    class BoomDownloader:
        def __init__(self, *a, **kw):
            raise AssertionError("VideoDownloader must not be instantiated during --dry-run")

    monkeypatch.setattr("redditrip.cli.VideoDownloader", BoomDownloader)

    result = runner.invoke(
        app,
        [
            "https://www.reddit.com/r/flicks/",
            "--from",
            "2026-11-01",
            "--to",
            "2026-11-28",
            "--output",
            str(tmp_path),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0
    assert "p1" in result.stdout
    sub_dir = tmp_path / "flicks"
    assert not list(sub_dir.glob("*.mp4")) if sub_dir.exists() else True
    assert not (sub_dir / ARCHIVE_FILENAME).exists()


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
        def __init__(self, *a, **kw):
            pass

        def download_target(self, target, output_dir, archive, **kw):
            seen_ids.append(target.post.post_id)
            return outcomes[target.post.post_id]

    monkeypatch.setattr("redditrip.cli.VideoDownloader", FakeDownloader)

    result = runner.invoke(
        app,
        [
            "flicks",
            "--from",
            "2026-11-01",
            "--to",
            "2026-11-28",
            "--output",
            str(tmp_path),
            "--limit",
            "2",
        ],
    )
    assert result.exit_code == 0
    assert seen_ids == ["p1", "p2"]
    fail_logs = list((tmp_path / "flicks").glob("failed-*.log"))
    assert len(fail_logs) == 1
    log_text = fail_logs[0].read_text(encoding="utf-8")
    assert "p2" in log_text
    assert "https://www.redgifs.com/watch/b" in log_text
    assert "HTTP 410 Gone" in log_text


def test_cli_fails_fast_when_ffmpeg_missing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "redditrip.cli.find_ffmpeg",
        lambda *a, **kw: (_ for _ in ()).throw(FfmpegNotFoundError("ffmpeg not found")),
    )
    result = runner.invoke(app, ["flicks", "--from", "2026-11-01", "--output", str(tmp_path)])
    assert result.exit_code == 1
    assert "ffmpeg" in result.output.lower()


def test_cli_invalid_inputs_exit_with_code_2(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "redditrip.cli.find_ffmpeg",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("find_ffmpeg should not run on invalid input")),
    )
    bad_sub = runner.invoke(app, ["https://example.com/r/foo", "--from", "2026-11-01", "--output", str(tmp_path)])
    assert bad_sub.exit_code == 2

    bad_range = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-28", "--to", "2026-11-01", "--output", str(tmp_path)],
    )
    assert bad_range.exit_code == 2

    bad_cookies = runner.invoke(
        app,
        [
            "flicks",
            "--from",
            "2026-11-01",
            "--cookies",
            str(tmp_path / "missing-cookies.txt"),
            "--output",
            str(tmp_path),
        ],
    )
    assert bad_cookies.exit_code == 2
    assert "invalid input:" in bad_cookies.output.lower()

    bad_limit = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--limit", "0", "--output", str(tmp_path)],
    )
    assert bad_limit.exit_code == 2

    with pytest.raises(InputValidationError):
        run_download("flicks", "2026-11-01", output=tmp_path, source="bogus")


def test_cli_keyboard_interrupt_prints_partial_summary_and_exits_130(tmp_path: Path, monkeypatch):
    posts = [
        _post("p1", "https://www.redgifs.com/watch/a"),
        _post("p2", "https://www.redgifs.com/watch/b"),
        _post("p3", "https://www.redgifs.com/watch/c"),
    ]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    class InterruptingDownloader:
        def __init__(self, *a, **kw):
            pass

        def download_target(self, target, output_dir, archive, **kw):
            if target.post.post_id == "p1":
                return DownloadOutcome("p1", "downloaded", ["2026-11-15 - Title p1 [p1].mp4"])
            raise KeyboardInterrupt()

    monkeypatch.setattr("redditrip.cli.VideoDownloader", InterruptingDownloader)

    result = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--to", "2026-11-28", "--output", str(tmp_path)],
    )
    assert result.exit_code == 130
    assert "interrupt" in result.output.lower() or "ctrl+c" in result.output.lower()
    assert "Summary" in result.output
    assert not list((tmp_path / "flicks").glob("failed-*.log"))


def test_cli_wires_allow_domain_source_cookies_skip_silent_and_dotenv(tmp_path: Path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "REDDIT_CLIENT_ID=cid\n"
        "REDDIT_CLIENT_SECRET=csec\n"
        "REDDIT_USERNAME=throwaway\n"
        "REDDIT_PASSWORD=secret\n"
        "REDDIT_USER_AGENT=python:redditrip:0.1.0\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    for key in (
        "REDDIT_CLIENT_ID",
        "REDDIT_CLIENT_SECRET",
        "REDDIT_USERNAME",
        "REDDIT_PASSWORD",
        "REDDIT_USER_AGENT",
    ):
        monkeypatch.delenv(key, raising=False)

    captured_discover: dict = {}
    captured_dl_init: dict = {}
    captured_dl_calls: list[dict] = []

    posts = [
        _post("p1", "https://custom.video.example/clip/1"),
        _post("p2", "https://www.redgifs.com/watch/muted"),
        _post("p3", "https://www.redgifs.com/watch/old"),
        _post("p4", "https://other.blocked.example/item"),
    ]

    def fake_discover(subreddit, date_range, *, source="auto", reddit_client=None, **kw):
        captured_discover["subreddit"] = subreddit
        captured_discover["source"] = source
        captured_discover["reddit_client"] = reddit_client
        return DiscoveryResult(posts=posts, warnings=["Discovery warning example"])

    class FakeDownloader:
        def __init__(self, ffmpeg_path, **kw):
            captured_dl_init["ffmpeg_path"] = ffmpeg_path
            captured_dl_init.update(kw)

        def download_target(self, target, output_dir, archive, *, skip_silent=False, on_item_progress=None):
            captured_dl_calls.append({"post_id": target.post.post_id, "skip_silent": skip_silent})
            if target.post.post_id == "p1":
                if on_item_progress is not None:
                    on_item_progress(1, 2, "2026-11-15 - Title p1 [p1 - 01].mp4")
                    on_item_progress(2, 2, "2026-11-15 - Title p1 [p1 - 02].mp4")
                return DownloadOutcome(
                    "p1",
                    "downloaded",
                    [
                        "2026-11-15 - Title p1 [p1 - 01].mp4",
                        "2026-11-15 - Title p1 [p1 - 02].mp4",
                    ],
                )
            if target.post.post_id == "p2":
                return DownloadOutcome("p2", "skipped_silent", [])
            return DownloadOutcome("p3", "skipped_existing", [])

    monkeypatch.setattr("redditrip.cli.discover_posts", fake_discover)
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda loc=None: Path("C:/ffmpeg/bin/ffmpeg.exe"))
    monkeypatch.setattr("redditrip.cli.VideoDownloader", FakeDownloader)

    cookies_file = tmp_path / "cookies.txt"
    cookies_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    summary = run_download(
        subreddit="r/Flicks",
        from_date="2026-11-01",
        to_date="2026-11-28",
        output=tmp_path / "out",
        source=SourceMode.reddit,
        allow_domains=["custom.video.example"],
        cookies=cookies_file,
        skip_silent=True,
        verbose=True,
    )

    assert captured_discover["subreddit"] == "flicks"
    assert captured_discover["source"] == "reddit"
    assert captured_discover["reddit_client"].credentials is not None
    assert captured_discover["reddit_client"].credentials.username == "throwaway"
    assert captured_dl_init["cookies_path"] == cookies_file
    assert captured_dl_init["verbose"] is True
    assert [c["post_id"] for c in captured_dl_calls] == ["p1", "p2", "p3"]
    assert all(c["skip_silent"] is True for c in captured_dl_calls)

    assert summary.total_posts == 4
    assert summary.matched_posts == 3
    assert summary.downloaded_posts == 1
    assert summary.downloaded_files == 2
    assert summary.skipped_silent == 1
    assert summary.skipped_existing == 1
    assert summary.skipped_non_video == 1
    assert summary.failed == []
    assert "Discovery warning example" in summary.warnings


def test_cli_verbose_preserves_bracketed_post_id_and_dry_run_checks_existing(tmp_path: Path, monkeypatch):
    sub_dir = tmp_path / "flicks"
    sub_dir.mkdir(parents=True)
    (sub_dir / "2026-11-15 - Already [p1].mp4").write_bytes(b"mp4")

    posts = [
        _post("p1", "https://www.redgifs.com/watch/a"),
        _post("p4", "https://promo.example.com/x"),
    ]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    result = runner.invoke(
        app,
        [
            "flicks",
            "--from",
            "2026-11-01",
            "--to",
            "2026-11-28",
            "--output",
            str(tmp_path),
            "--dry-run",
            "--verbose",
        ],
    )
    assert result.exit_code == 0
    assert "[p4]" in result.stdout
    assert "Already downloaded" in result.stdout
    assert not (sub_dir / ARCHIVE_FILENAME).exists()


def test_cli_keyboard_interrupt_after_failure_writes_failure_log(tmp_path: Path, monkeypatch):
    posts = [
        _post("p1", "https://www.redgifs.com/watch/a"),
        _post("p2", "https://www.redgifs.com/watch/b"),
    ]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    class FailThenInterruptDownloader:
        def __init__(self, *a, **kw):
            pass

        def download_target(self, target, output_dir, archive, **kw):
            if target.post.post_id == "p1":
                return DownloadOutcome("p1", "failed", [], error="HTTP 500")
            raise KeyboardInterrupt()

    monkeypatch.setattr("redditrip.cli.VideoDownloader", FailThenInterruptDownloader)

    result = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--to", "2026-11-28", "--output", str(tmp_path)],
    )
    assert result.exit_code == 130
    fail_logs = list((tmp_path / "flicks").glob("failed-*.log"))
    assert len(fail_logs) == 1
    assert "HTTP 500" in fail_logs[0].read_text(encoding="utf-8")


def test_cli_prints_archive_and_discovery_warnings_and_album_progress(tmp_path: Path, monkeypatch):
    sub_dir = tmp_path / "flicks"
    sub_dir.mkdir(parents=True)
    (sub_dir / ARCHIVE_FILENAME).write_text("{corrupt", encoding="utf-8")

    posts = [_post("alb1", "https://erome.com/a/xyz")]
    monkeypatch.setattr(
        "redditrip.cli.discover_posts",
        lambda *a, **kw: DiscoveryResult(posts=posts, warnings=["Live supplement hit 1,000-post cap."]),
    )
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    class FakeDownloader:
        def __init__(self, *a, **kw):
            pass

        def download_target(self, target, output_dir, archive, *, skip_silent=False, on_item_progress=None):
            if on_item_progress is not None:
                on_item_progress(1, 2, "2026-11-15 - Title alb1 [alb1 - 01].mp4")
                on_item_progress(2, 2, "2026-11-15 - Title alb1 [alb1 - 02].mp4")
            return DownloadOutcome(
                "alb1",
                "downloaded",
                [
                    "2026-11-15 - Title alb1 [alb1 - 01].mp4",
                    "2026-11-15 - Title alb1 [alb1 - 02].mp4",
                ],
            )

    monkeypatch.setattr("redditrip.cli.VideoDownloader", FakeDownloader)

    result = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--to", "2026-11-28", "--output", str(tmp_path)],
    )
    assert result.exit_code == 0
    assert "Live supplement hit 1,000-post cap." in result.output
    assert "Could not load archive" in result.output
    assert "(1/2)" in result.output
    assert "(2/2)" in result.output


def test_cli_discovery_failure_exits_cleanly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))
    monkeypatch.setattr(
        "redditrip.cli.discover_posts",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Arctic Shift unreachable")),
    )
    result = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--output", str(tmp_path)],
    )
    assert result.exit_code == 1
    assert "arctic shift unreachable" in result.output.lower()


@pytest.mark.parametrize(
    "exc",
    [
        json.JSONDecodeError("Expecting value", "", 0),
        ValueError("malformed payload value"),
    ],
)
def test_cli_runtime_value_error_and_json_decode_error_exit_with_code_1(tmp_path: Path, monkeypatch, exc):
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))
    monkeypatch.setattr(
        "redditrip.cli.discover_posts",
        lambda *a, **kw: (_ for _ in ()).throw(exc),
    )
    result = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--output", str(tmp_path)],
    )
    assert result.exit_code == 1
    assert "Error:" in result.output
    assert "Invalid input:" not in result.output


def test_cli_dry_run_hides_target_url_unless_verbose(tmp_path: Path, monkeypatch):
    posts = [_post("p1", "https://www.redgifs.com/watch/uniqueclipname")]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    compact = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--to", "2026-11-28", "--output", str(tmp_path), "--dry-run"],
    )
    assert compact.exit_code == 0
    assert "uniqueclipname" not in compact.output

    verbose = runner.invoke(
        app,
        ["flicks", "--from", "2026-11-01", "--to", "2026-11-28", "--output", str(tmp_path), "--dry-run", "--verbose"],
    )
    assert verbose.exit_code == 0
    assert "https://www.redgifs.com/watch/uniqueclipname" in verbose.output


def test_cli_wires_cookies_from_browser(tmp_path: Path, monkeypatch):
    posts = [_post("p1", "https://www.redgifs.com/watch/a")]
    monkeypatch.setattr("redditrip.cli.discover_posts", lambda *a, **kw: DiscoveryResult(posts=posts, warnings=[]))
    monkeypatch.setattr("redditrip.cli.find_ffmpeg", lambda *a, **kw: Path("C:/ffmpeg/bin/ffmpeg.exe"))

    captured = {}

    class CapturingDownloader:
        def __init__(self, ffmpeg_path, **kw):
            captured.update(kw)

        def download_target(self, target, output_dir, archive, **kw):
            return DownloadOutcome(target.post.post_id, "downloaded", ["2026-11-15 - Title p1 [p1].mp4"])

    monkeypatch.setattr("redditrip.cli.VideoDownloader", CapturingDownloader)
    result = runner.invoke(
        app,
        [
            "flicks",
            "--from", "2026-11-01",
            "--to", "2026-11-28",
            "--output", str(tmp_path),
            "--cookies-from-browser", "firefox",
        ],
    )
    assert result.exit_code == 0
    assert captured["cookies_from_browser"] == "firefox"


def test_cli_help_lists_expected_flags():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for flag in (
        "--from",
        "--to",
        "--output",
        "--source",
        "--allow-domain",
        "--cookies",
        "--ffmpeg-location",
        "--dry-run",
        "--skip-silent",
        "--limit",
        "--verbose",
    ):
        assert flag in result.stdout
