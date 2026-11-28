import httpx
import pytest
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
def test_arctic_shift_filters_strict_bounds_and_retries_transport_and_5xx():
    dr = DateRange(1000, 2000, "start", "end")
    respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        side_effect=[
            httpx.ConnectError("transient"),
            httpx.Response(503),
            httpx.Response(
                200,
                json={
                    "data": [
                        _raw_post("too_early", 999),
                        _raw_post("at_start", 1000),
                        _raw_post("at_end", 2000.0),
                        _raw_post("too_late", 2001),
                    ]
                },
            ),
        ]
    )
    posts = ArcticShiftClient(delay_seconds=0, max_retries=2).fetch_posts("flicks", dr)
    assert [p.post_id for p in posts] == ["at_start", "at_end"]
    assert all(isinstance(p.created_utc, int) for p in posts)


@respx.mock
def test_arctic_shift_does_not_retry_404():
    dr = DateRange(1000, 2000, "start", "end")
    route = respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        return_value=httpx.Response(404)
    )
    with pytest.raises(httpx.HTTPStatusError):
        ArcticShiftClient(delay_seconds=0, max_retries=3).fetch_posts("flicks", dr)
    assert route.call_count == 1


@respx.mock
def test_reddit_live_ignores_stickied_old_post_and_warns_if_capped():
    dr = DateRange(1000, 2000, "start", "end")
    respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "data": {
                        "after": None,
                        "children": [
                            {"data": _raw_post("sticky_old", 500, stickied=True)},
                            {"data": _raw_post("in_range", 1800)},
                            {"data": _raw_post("still_newer_than_start", 1500)},
                        ],
                    }
                },
            ),
        ]
    )
    res = RedditLiveClient(delay_seconds=0).fetch_posts("flicks", dr)
    assert [p.post_id for p in res.posts] == ["still_newer_than_start", "in_range"]
    assert any("1,000" in w or "cap" in w.lower() or "earliest" in w.lower() for w in res.warnings)


@respx.mock
def test_reddit_live_paginates_until_past_start_without_cap_warning():
    dr = DateRange(1000, 2000, "start", "end")
    route = respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "data": {
                        "after": "t3_p2",
                        "children": [
                            {"data": _raw_post("too_new", 2200)},
                            {"data": _raw_post("p2", 1800)},
                        ],
                    }
                },
            ),
            httpx.Response(
                200,
                json={
                    "data": {
                        "after": "t3_older",
                        "children": [
                            {"data": _raw_post("p1", 1200)},
                            {"data": _raw_post("older", 900)},
                        ],
                    }
                },
            ),
        ]
    )
    res = RedditLiveClient(delay_seconds=0).fetch_posts("flicks", dr)
    assert [p.post_id for p in res.posts] == ["p1", "p2"]
    assert res.warnings == []
    assert route.call_count == 2
    assert route.calls[1].request.url.params["after"] == "t3_p2"


@respx.mock
def test_reddit_live_oauth_script_password_grant():
    creds = RedditCredentials("cid", "csec", "botuser", "botpass", "redditrip/0.1 by botuser")
    respx.post("https://www.reddit.com/api/v1/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "tok123", "token_type": "bearer"})
    )
    oauth_route = respx.get("https://oauth.reddit.com/r/flicks/new").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "after": None,
                    "children": [
                        {"data": _raw_post("p2", 1500)},
                        {"data": _raw_post("p_before", 900)},
                    ],
                }
            },
        )
    )
    res = RedditLiveClient(credentials=creds, delay_seconds=0).fetch_posts(
        "flicks", DateRange(1000, 2000, "s", "e")
    )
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


@respx.mock
def test_discover_posts_auto_merges_and_skips_live_for_old_ranges():
    now = 1_000_000
    old_dr = DateRange(100_000, now - 48 * 3600 - 10, "s", "e")
    respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        return_value=httpx.Response(200, json={"data": [_raw_post("old1", 150_000)]})
    )
    live_route = respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        return_value=httpx.Response(500)
    )
    res_old = discover_posts(
        "flicks",
        old_dr,
        source="auto",
        now_utc=now,
        arctic_client=ArcticShiftClient(delay_seconds=0),
        reddit_client=RedditLiveClient(delay_seconds=0, max_retries=0),
    )
    assert [p.post_id for p in res_old.posts] == ["old1"]
    assert res_old.warnings == []
    assert live_route.call_count == 0

    # Recent range merges + deduplicates by post_id and sorts ascending
    recent_dr = DateRange(now - 3600, now, "s", "e")
    respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        return_value=httpx.Response(200, json={"data": [_raw_post("p1", now - 2000)]})
    )
    respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "after": None,
                    "children": [
                        {"data": _raw_post("p2", now - 500)},
                        {"data": _raw_post("p1", now - 2000)},
                        {"data": _raw_post("p_before", now - 5000)},
                    ],
                }
            },
        )
    )
    res_recent = discover_posts(
        "flicks",
        recent_dr,
        source="auto",
        now_utc=now,
        arctic_client=ArcticShiftClient(delay_seconds=0),
        reddit_client=RedditLiveClient(delay_seconds=0, max_retries=0),
    )
    assert [p.post_id for p in res_recent.posts] == ["p1", "p2"]
    assert res_recent.warnings == []


@respx.mock
def test_discover_posts_auto_falls_back_to_live_when_arctic_shift_fails():
    now = 200_000
    dr = DateRange(100_000, 150_000, "s", "e")
    respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        return_value=httpx.Response(502)
    )
    respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "after": None,
                    "children": [
                        {"data": _raw_post("live1", 120_000)},
                        {"data": _raw_post("older", 90_000)},
                    ],
                }
            },
        )
    )
    res = discover_posts(
        "flicks",
        dr,
        source="auto",
        now_utc=now,
        arctic_client=ArcticShiftClient(delay_seconds=0, max_retries=0),
        reddit_client=RedditLiveClient(delay_seconds=0, max_retries=0),
    )
    assert [p.post_id for p in res.posts] == ["live1"]
    assert len(res.warnings) == 1
    assert "arctic shift" in res.warnings[0].lower()


@respx.mock
def test_arctic_shift_retries_transient_422():
    dr = DateRange(1000, 2000, "start", "end")
    route = respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        side_effect=[
            httpx.Response(422, json={"error": "query timed out"}),
            httpx.Response(200, json={"data": [_raw_post("p1", 1200)]}),
        ]
    )
    posts = ArcticShiftClient(delay_seconds=0, max_retries=2).fetch_posts("flicks", dr)
    assert [p.post_id for p in posts] == ["p1"]
    assert route.call_count == 2


@respx.mock
def test_discover_posts_explicit_sources():
    dr = DateRange(1000, 2000, "s", "e")
    as_route = respx.get("https://arctic-shift.photon-reddit.com/api/posts/search").mock(
        return_value=httpx.Response(200, json={"data": [_raw_post("a1", 1200)]})
    )
    rd_route = respx.get("https://www.reddit.com/r/flicks/new.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "after": None,
                    "children": [
                        {"data": _raw_post("r1", 1300)},
                        {"data": _raw_post("r0", 900)},
                    ],
                }
            },
        )
    )

    as_res = discover_posts(
        "flicks",
        dr,
        source="arctic-shift",
        arctic_client=ArcticShiftClient(delay_seconds=0),
        reddit_client=RedditLiveClient(delay_seconds=0),
    )
    assert [p.post_id for p in as_res.posts] == ["a1"]
    assert as_route.call_count == 1
    assert rd_route.call_count == 0

    rd_res = discover_posts(
        "flicks",
        dr,
        source="reddit",
        arctic_client=ArcticShiftClient(delay_seconds=0),
        reddit_client=RedditLiveClient(delay_seconds=0),
    )
    assert [p.post_id for p in rd_res.posts] == ["r1"]
    assert as_route.call_count == 1
    assert rd_route.call_count == 1


def test_load_reddit_credentials_requires_all_fields():
    assert load_reddit_credentials({}) is None
    assert load_reddit_credentials(
        {
            "REDDIT_CLIENT_ID": "id",
            "REDDIT_CLIENT_SECRET": "sec",
            "REDDIT_USERNAME": "u",
            "REDDIT_PASSWORD": "  ",
            "REDDIT_USER_AGENT": "ua",
        }
    ) is None
    creds = load_reddit_credentials(
        {
            "REDDIT_CLIENT_ID": "id",
            "REDDIT_CLIENT_SECRET": "sec",
            "REDDIT_USERNAME": "u",
            "REDDIT_PASSWORD": "p",
            "REDDIT_USER_AGENT": "ua",
        }
    )
    assert creds is not None and creds.username == "u"
