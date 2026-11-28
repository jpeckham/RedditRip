"""Command-line interface and orchestration for RedditRip."""

from collections.abc import Iterable
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Optional

from dotenv import find_dotenv, load_dotenv
from rich.console import Console
from rich.markup import escape as escape_markup
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
import typer

from redditrip.archive import DownloadArchive
from redditrip.classifier import classify_post
from redditrip.downloader import FfmpegNotFoundError, VideoDownloader, find_ffmpeg
from redditrip.models import DateRange, MediaTarget, RedditPost, RunSummary
from redditrip.parsing import parse_date_range, parse_subreddit
from redditrip.sources import RedditLiveClient, discover_posts, load_reddit_credentials

app = typer.Typer(
    add_completion=False,
    help="Download audio-bearing videos from a subreddit across a date range.",
)


class SourceMode(str, Enum):
    """Post discovery source mode."""

    auto = "auto"
    arctic_shift = "arctic-shift"
    reddit = "reddit"


class InputValidationError(ValueError):
    """Raised when CLI arguments or flags fail upfront input validation."""


def _normalize_extra_domains(allow_domains: Iterable[str] | None) -> set[str]:
    """Normalize repeatable --allow-domain values into lowercase hostnames."""
    if not allow_domains:
        return set()
    return {
        domain.strip().lower().lstrip(".")
        for domain in allow_domains
        if isinstance(domain, str) and domain.strip().lstrip(".")
    }


def _format_local_date(created_utc: int) -> str:
    """Format a UTC epoch timestamp as a local YYYY-MM-DD string."""
    return datetime.fromtimestamp(created_utc).astimezone().strftime("%Y-%m-%d")


def _format_post_label(post: RedditPost) -> str:
    """Format a compact human-readable identifier for progress lines."""
    date_str = _format_local_date(post.created_utc)
    title = " ".join(post.title.split())
    if len(title) > 60:
        title = f"{title[:57].rstrip()}..."
    return f"{date_str} - {title or 'untitled'} [{post.post_id}]"


def _print_startup_banner(
    console: Console,
    *,
    subreddit: str,
    date_range: DateRange,
    source: SourceMode,
    subreddit_dir: Path,
    ffmpeg_path: Path,
    dry_run: bool,
    skip_silent: bool,
    limit: int | None,
    extra_domains: set[str],
) -> None:
    """Print run configuration parameters at startup."""
    lines = [
        f"Subreddit : r/{subreddit}",
        f"Date range: {date_range.start_label} .. {date_range.end_label} (local)",
        f"Source    : {source.value}",
        f"Output    : {subreddit_dir}",
        f"FFmpeg    : {ffmpeg_path}",
    ]
    flags: list[str] = []
    if dry_run:
        flags.append("dry-run")
    if skip_silent:
        flags.append("skip-silent")
    if limit is not None:
        flags.append(f"limit={limit}")
    if extra_domains:
        flags.append(f"allow-domain={', '.join(sorted(extra_domains))}")
    if flags:
        lines.append(f"Options   : {', '.join(flags)}")

    console.print(Panel(Text("\n".join(lines)), title="RedditRip", border_style="cyan"))


def _print_warnings(console: Console, warnings: Iterable[str]) -> None:
    """Render non-fatal warnings in yellow."""
    for warning in warnings:
        console.print(f"[yellow]Warning: {escape_markup(warning)}[/yellow]")


def _print_dry_run_table(
    console: Console,
    targets: list[MediaTarget],
    archive: DownloadArchive | None,
    *,
    verbose: bool = False,
) -> int:
    """Display matched video posts in dry-run mode and return count already on disk."""
    table = Table(title="Dry Run — Matched Video Posts", show_lines=False)
    table.add_column("#", justify="right", no_wrap=True)
    table.add_column("Date", no_wrap=True)
    table.add_column("Post ID", style="cyan", no_wrap=True)
    table.add_column("Host", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Title", overflow="ellipsis", no_wrap=True)

    already_downloaded = 0
    for idx, target in enumerate(targets, start=1):
        post = target.post
        is_complete = archive.is_post_complete(post.post_id) if archive is not None else False
        if is_complete:
            already_downloaded += 1
            status = "Already downloaded"
        else:
            status = "Would download"
        title = " ".join(post.title.split()) or "untitled"
        if len(title) > 50:
            title = f"{title[:47].rstrip()}..."
        table.add_row(
            str(idx),
            _format_local_date(post.created_utc),
            Text(post.post_id),
            Text(target.host),
            status,
            Text(title),
        )

    if targets:
        console.print(table)
        if verbose:
            for idx, target in enumerate(targets, start=1):
                console.print(
                    f"  [{idx}] {target.post.post_id} -> {target.url}",
                    markup=False,
                    soft_wrap=True,
                )
    else:
        console.print("[yellow]No allowlisted video posts matched in the requested range.[/yellow]")
    return already_downloaded


def _write_failure_log(
    subreddit_dir: Path,
    subreddit: str,
    date_range: DateRange,
    failures: list[tuple[str, str, str]],
) -> Path:
    """Write detailed failure records to <output>/<subreddit>/failed-YYYYMMDD-HHMMSS.log."""
    subreddit_dir.mkdir(parents=True, exist_ok=True)
    now_local = datetime.now().astimezone()
    log_path = subreddit_dir / f"failed-{now_local.strftime('%Y%m%d-%H%M%S')}.log"
    lines = [
        f"RedditRip Failure Log — r/{subreddit}",
        f"Generated : {now_local.isoformat()}",
        f"Date range: {date_range.start_label} .. {date_range.end_label}",
        f"Failures  : {len(failures)}",
        "",
    ]
    for post_id, url, error in failures:
        lines.append(f"[{post_id}] {url}")
        lines.append(f"  Error: {error}")
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log_path


def _print_summary(
    console: Console,
    summary: RunSummary,
    *,
    title: str = "Summary",
    dry_run: bool = False,
    failure_log_path: Path | None = None,
) -> None:
    """Render the end-of-run summary table and any failure details."""
    table = Table(title=title, show_header=True)
    table.add_column("Metric", style="bold")
    table.add_column("Count", justify="right", no_wrap=True)

    table.add_row("Total posts in date range", str(summary.total_posts))
    table.add_row("Video posts matched (allowlisted)", str(summary.matched_posts))
    if not dry_run:
        table.add_row(
            "Videos downloaded",
            f"{summary.downloaded_files} file(s) ({summary.downloaded_posts} post(s))",
        )
    table.add_row("Skipped — already downloaded", str(summary.skipped_existing))
    table.add_row("Skipped — non-video / unallowlisted", str(summary.skipped_non_video))
    if not dry_run:
        table.add_row("Skipped — silent (no audio)", str(summary.skipped_silent))
        table.add_row("Failed", str(len(summary.failed)))

    console.print(table)

    if summary.failed:
        console.print("[red]Failed posts:[/red]")
        for post_id, error in summary.failed:
            detail = escape_markup(f"[{post_id}] {error}")
            console.print(f"  [red]-[/red] {detail}")
        if failure_log_path is not None:
            console.print(f"[yellow]Failure log written to: {escape_markup(str(failure_log_path))}[/yellow]")


def _classify_posts(
    posts: list[RedditPost],
    *,
    extra_domains: set[str],
    console: Console,
    verbose: bool,
) -> tuple[list[MediaTarget], int]:
    """Classify discovered posts into allowlisted MediaTargets and skipped non-video count."""
    matched: list[MediaTarget] = []
    skipped_non_video = 0
    for post in posts:
        classification = classify_post(post, extra_domains=extra_domains or None)
        if classification.target is not None:
            matched.append(classification.target)
        else:
            skipped_non_video += 1
            if verbose:
                domain_info = f" ({classification.domain})" if classification.domain else ""
                reason = classification.skip_reason or "skipped"
                msg = f"Skipped non-video [{post.post_id}] ({reason}{domain_info})"
                console.print(f"[dim]{escape_markup(msg)}[/dim]")
    return matched, skipped_non_video


def _emit_final_report(
    console: Console,
    summary: RunSummary,
    *,
    subreddit_dir: Path,
    subreddit: str,
    date_range: DateRange,
    failures: list[tuple[str, str, str]],
    title: str,
    dry_run: bool,
) -> None:
    """Write failure log if needed and render the final or partial summary table."""
    failure_log = (
        _write_failure_log(subreddit_dir, subreddit, date_range, failures)
        if failures and not dry_run
        else None
    )
    _print_summary(
        console,
        summary,
        title=title,
        dry_run=dry_run,
        failure_log_path=failure_log,
    )


def run_download(
    subreddit: str,
    from_date: str,
    to_date: str | None = None,
    *,
    output: Path = Path("./downloads"),
    source: SourceMode | str = SourceMode.auto,
    allow_domains: Iterable[str] | None = None,
    cookies: Path | None = None,
    cookies_from_browser: str | None = None,
    ffmpeg_location: Path | None = None,
    dry_run: bool = False,
    skip_silent: bool = False,
    limit: int | None = None,
    verbose: bool = False,
    console: Console | None = None,
) -> RunSummary:
    """Execute a full RedditRip discovery and download run and return its RunSummary."""
    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path:
        load_dotenv(dotenv_path=dotenv_path)

    try:
        normalized_sub = parse_subreddit(subreddit)
        date_range = parse_date_range(from_date, to_date)
        source_mode = source if isinstance(source, SourceMode) else SourceMode(source)
    except ValueError as exc:
        raise InputValidationError(str(exc)) from exc

    if limit is not None and limit <= 0:
        raise InputValidationError("--limit must be a positive integer.")
    if cookies is not None and not Path(cookies).is_file():
        raise InputValidationError(f"Cookies file not found: {cookies}")

    ffmpeg_path = find_ffmpeg(ffmpeg_location)

    active_console = console or Console()
    subreddit_dir = output / normalized_sub
    extra_domains = _normalize_extra_domains(allow_domains)

    _print_startup_banner(
        active_console,
        subreddit=normalized_sub,
        date_range=date_range,
        source=source_mode,
        subreddit_dir=subreddit_dir,
        ffmpeg_path=ffmpeg_path,
        dry_run=dry_run,
        skip_silent=skip_silent,
        limit=limit,
        extra_domains=extra_domains,
    )

    warnings: list[str] = []
    total_posts = 0
    matched_targets: list[MediaTarget] = []
    downloaded_posts = 0
    downloaded_files = 0
    skipped_existing = 0
    skipped_non_video = 0
    skipped_silent = 0
    failures: list[tuple[str, str, str]] = []

    def _build_summary() -> RunSummary:
        return RunSummary(
            total_posts=total_posts,
            matched_posts=len(matched_targets),
            downloaded_posts=downloaded_posts,
            downloaded_files=downloaded_files,
            skipped_existing=skipped_existing,
            skipped_non_video=skipped_non_video,
            skipped_silent=skipped_silent,
            failed=[(post_id, error) for post_id, _, error in failures],
            warnings=list(warnings),
        )

    try:
        reddit_client = RedditLiveClient(credentials=load_reddit_credentials())
        discovery = discover_posts(
            normalized_sub,
            date_range,
            source=source_mode.value,
            reddit_client=reddit_client,
        )
        warnings.extend(discovery.warnings)
        _print_warnings(active_console, discovery.warnings)

        total_posts = len(discovery.posts)
        matched_targets, skipped_non_video = _classify_posts(
            discovery.posts,
            extra_domains=extra_domains,
            console=active_console,
            verbose=verbose,
        )

        targets_to_process = matched_targets[:limit] if limit is not None else matched_targets
        if limit is not None and len(matched_targets) > limit:
            active_console.print(
                f"[cyan]Applying --limit {limit}: processing {len(targets_to_process)} "
                f"of {len(matched_targets)} matched video posts.[/cyan]"
            )

        if dry_run:
            dry_archive: DownloadArchive | None = None
            if subreddit_dir.is_dir():
                dry_archive = DownloadArchive(subreddit_dir)
                warnings.extend(dry_archive.warnings)
                _print_warnings(active_console, dry_archive.warnings)
            skipped_existing = _print_dry_run_table(
                active_console,
                targets_to_process,
                dry_archive,
                verbose=verbose,
            )
            summary = _build_summary()
            _emit_final_report(
                active_console,
                summary,
                subreddit_dir=subreddit_dir,
                subreddit=normalized_sub,
                date_range=date_range,
                failures=failures,
                title="Dry Run Summary",
                dry_run=True,
            )
            return summary

        archive = DownloadArchive(subreddit_dir)
        if archive.warnings:
            warnings.extend(archive.warnings)
            _print_warnings(active_console, archive.warnings)

        downloader = VideoDownloader(
            ffmpeg_path,
            cookies_path=cookies,
            cookies_from_browser=cookies_from_browser,
            verbose=verbose,
        )
        total_to_process = len(targets_to_process)

        for index, target in enumerate(targets_to_process, start=1):
            post_label = _format_post_label(target.post)
            if verbose:
                checking_msg = f"[{index}/{total_to_process}] Checking: {post_label} -> {target.url}"
                active_console.print(f"[dim]{escape_markup(checking_msg)}[/dim]")

            def _on_item(
                item_idx: int,
                album_total: int,
                filename: str,
                *,
                _idx: int = index,
                _total: int = total_to_process,
            ) -> None:
                if album_total > 1:
                    active_console.print(
                        f"[{_idx}/{_total}] ({item_idx}/{album_total}) Downloading: {filename}",
                        markup=False,
                    )
                else:
                    active_console.print(
                        f"[{_idx}/{_total}] Downloading: {filename}",
                        markup=False,
                    )

            outcome = downloader.download_target(
                target,
                subreddit_dir,
                archive,
                skip_silent=skip_silent,
                on_item_progress=_on_item,
            )

            if outcome.status == "downloaded":
                downloaded_posts += 1
                downloaded_files += len(outcome.files)
                dl_msg = f"[{index}/{total_to_process}] Downloaded ({len(outcome.files)} file(s)): {post_label}"
                active_console.print(f"[green]{escape_markup(dl_msg)}[/green]")
            elif outcome.status == "skipped_existing":
                skipped_existing += 1
                skip_msg = f"[{index}/{total_to_process}] Skipped (already downloaded): {post_label}"
                active_console.print(f"[dim]{escape_markup(skip_msg)}[/dim]")
            elif outcome.status == "skipped_silent":
                skipped_silent += 1
                silent_msg = f"[{index}/{total_to_process}] Skipped (silent / no audio): {post_label}"
                active_console.print(f"[dim]{escape_markup(silent_msg)}[/dim]")
            else:
                downloaded_files += len(outcome.files)
                err_msg = outcome.error or "Unknown error"
                fail_msg = f"[{index}/{total_to_process}] Failed [{target.post.post_id}]: {err_msg}"
                failures.append((target.post.post_id, target.url, err_msg))
                active_console.print(f"[red]{escape_markup(fail_msg)}[/red]")

    except KeyboardInterrupt:
        active_console.print("\n[yellow]Interrupted by user (Ctrl+C). Printing partial summary...[/yellow]")
        partial_summary = _build_summary()
        _emit_final_report(
            active_console,
            partial_summary,
            subreddit_dir=subreddit_dir,
            subreddit=normalized_sub,
            date_range=date_range,
            failures=failures,
            title="Summary (Interrupted)",
            dry_run=dry_run,
        )
        raise

    summary = _build_summary()
    _emit_final_report(
        active_console,
        summary,
        subreddit_dir=subreddit_dir,
        subreddit=normalized_sub,
        date_range=date_range,
        failures=failures,
        title="Summary",
        dry_run=False,
    )
    return summary


@app.command()
def main(
    subreddit: str = typer.Argument(
        ...,
        help="Subreddit URL (e.g. https://www.reddit.com/r/flicks/), r/<name>, or name.",
    ),
    from_date: str = typer.Option(
        ...,
        "--from",
        help="Inclusive start date (YYYY-MM-DD or ISO-8601) in local timezone.",
    ),
    to_date: Optional[str] = typer.Option(
        None,
        "--to",
        help="Inclusive end date (YYYY-MM-DD or ISO-8601) in local timezone; defaults to today.",
    ),
    output: Path = typer.Option(
        Path("./downloads"),
        "-o",
        "--output",
        help="Base output directory; videos are saved into <output>/<subreddit>/.",
    ),
    source: SourceMode = typer.Option(
        SourceMode.auto,
        "--source",
        help="Post discovery source: auto, arctic-shift, or reddit.",
    ),
    allow_domain: Optional[list[str]] = typer.Option(
        None,
        "--allow-domain",
        help="Additional external video host domain to allow (repeatable).",
    ),
    cookies: Optional[Path] = typer.Option(
        None,
        "--cookies",
        help="Optional Netscape-format cookie file passed to yt-dlp.",
    ),
    cookies_from_browser: Optional[str] = typer.Option(
        None,
        "--cookies-from-browser",
        help="Optional browser name (e.g. firefox, edge, chrome, or firefox:profile) to load yt-dlp cookies from.",
    ),
    ffmpeg_location: Optional[Path] = typer.Option(
        None,
        "--ffmpeg-location",
        help="Path to ffmpeg executable or its containing directory.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Discover and classify posts without downloading media files.",
    ),
    skip_silent: bool = typer.Option(
        False,
        "--skip-silent",
        help="Skip videos that contain no audio stream.",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="Maximum number of matched video posts to process.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="Print detailed yt-dlp and diagnostic output.",
    ),
) -> None:
    """Discover and download audio-bearing videos from a subreddit."""
    err_console = Console(stderr=True)
    try:
        run_download(
            subreddit=subreddit,
            from_date=from_date,
            to_date=to_date,
            output=output,
            source=source,
            allow_domains=allow_domain,
            cookies=cookies,
            cookies_from_browser=cookies_from_browser,
            ffmpeg_location=ffmpeg_location,
            dry_run=dry_run,
            skip_silent=skip_silent,
            limit=limit,
            verbose=verbose,
        )
    except typer.Exit:
        raise
    except InputValidationError as exc:
        err_console.print(f"[red]Invalid input: {escape_markup(str(exc))}[/red]")
        raise typer.Exit(code=2) from exc
    except FfmpegNotFoundError as exc:
        err_console.print(f"[red]Error: {escape_markup(str(exc))}[/red]")
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt as exc:
        raise typer.Exit(code=130) from exc
    except Exception as exc:
        err_console.print(f"[red]Error: {escape_markup(str(exc))}[/red]")
        raise typer.Exit(code=1) from exc
