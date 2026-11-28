from datetime import datetime, timedelta, timezone

import pytest

from redditrip.parsing import (
    build_video_filename,
    parse_date_range,
    parse_subreddit,
    sanitize_filename_title,
)

CST = timezone(timedelta(hours=-6))


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://www.reddit.com/r/flicks/", "flicks"),
        ("https://old.reddit.com/r/Flicks/new/?sort=new", "flicks"),
        ("http://reddit.com/r/Test_Sub_123/top", "test_sub_123"),
        ("r/flicks", "flicks"),
        ("/r/flicks/", "flicks"),
        ("flicks", "flicks"),
    ],
)
def test_parse_subreddit_valid(raw, expected):
    assert parse_subreddit(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "https://example.com/r/flicks",
        "https://www.reddit.com/u/someuser/",
        "https://www.reddit.com/",
        "a",
        "bad/name/here",
    ],
)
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
    sanitized = sanitize_filename_title('A: B/C\\D*E? "F"<G>|H\x01\t\n')
    assert all(c not in sanitized for c in '<>:"/\\|?*\x01\t\n')
    assert sanitized == "A_ B_C_D_E_ _F__G__H_"
    assert not sanitize_filename_title("check this out...   ").endswith((".", " "))
    assert sanitize_filename_title("CON") == "_CON"
    assert sanitize_filename_title("nul") == "_nul"
    assert sanitize_filename_title("COM1") == "_COM1"
    assert sanitize_filename_title("lpt9") == "_lpt9"
    assert sanitize_filename_title("   ...   ") == "untitled"
    assert len(sanitize_filename_title("x" * 200, max_length=100)) <= 100


def test_build_video_filename_single_and_album_local_tz():
    # 2026-11-16 01:30 UTC is 2026-11-15 19:30 CST -> filename prefix must be local date 2026-11-15
    ts = int(datetime(2026, 11, 16, 1, 30, 0, tzinfo=timezone.utc).timestamp())
    assert build_video_filename(ts, "My Video!", "abc123", tz=CST) == "2026-11-15 - My Video! [abc123].mp4"
    assert build_video_filename(ts, "Album", "abc123", item_index=2, total_items=5, tz=CST) == "2026-11-15 - Album [abc123 - 02].mp4"
    assert build_video_filename(ts, "Big", "abc123", item_index=7, total_items=105, tz=CST) == "2026-11-15 - Big [abc123 - 007].mp4"


def test_dst_local_timezone_matches_astimezone_across_summer_and_winter():
    from redditrip.cli import _format_local_date

    summer_utc = int(datetime(2026, 7, 1, 5, 30, 0, tzinfo=timezone.utc).timestamp())
    winter_utc = int(datetime(2026, 1, 15, 5, 30, 0, tzinfo=timezone.utc).timestamp())

    summer_name = build_video_filename(summer_utc, "Summer", "s1", tz=None)
    winter_name = build_video_filename(winter_utc, "Winter", "w1", tz=None)
    assert summer_name.split(" - ", 1)[0] == _format_local_date(summer_utc)
    assert winter_name.split(" - ", 1)[0] == _format_local_date(winter_utc)

    summer_dr = parse_date_range("2026-07-01", "2026-07-01", tz=None)
    assert summer_dr.start_utc == int(datetime(2026, 7, 1, 0, 0, 0).astimezone().timestamp())
    assert summer_dr.end_utc == int(datetime(2026, 7, 1, 23, 59, 59).astimezone().timestamp())

    winter_dr = parse_date_range("2026-01-15", "2026-01-15", tz=None)
    assert winter_dr.start_utc == int(datetime(2026, 1, 15, 0, 0, 0).astimezone().timestamp())
    assert winter_dr.end_utc == int(datetime(2026, 1, 15, 23, 59, 59).astimezone().timestamp())

    naive_iso_dr = parse_date_range("2026-07-01T12:00:00", "2026-07-01T13:00:00", tz=None)
    assert naive_iso_dr.start_utc == int(datetime(2026, 7, 1, 12, 0, 0).astimezone().timestamp())
    assert naive_iso_dr.end_utc == int(datetime(2026, 7, 1, 13, 0, 0).astimezone().timestamp())

    default_to_dr = parse_date_range("2026-07-01", None, tz=None, now=datetime(2026, 7, 2, 12, 0, 0))
    assert default_to_dr.end_utc == int(datetime(2026, 7, 2, 23, 59, 59).astimezone().timestamp())
