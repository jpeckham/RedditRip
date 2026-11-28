from redditrip.classifier import DEFAULT_ALLOWLIST_DOMAINS, classify_post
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


def test_skips_additional_deleted_and_static_image_variants():
    assert classify_post(_post({"url": "[deleted]"})).skip_reason == "deleted"
    assert classify_post(_post({"url": ""})).skip_reason == "deleted"
    assert classify_post(_post({})).skip_reason == "deleted"
    for url in [
        "https://i.redd.it/pic.JPEG?width=640",
        "https://i.redd.it/pic.webp",
        "https://example.com/img.bmp",
    ]:
        res = classify_post(_post({"url": url}))
        assert res.target is None
        assert res.skip_reason == "static_image", url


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
    res_hls = classify_post(p_hls)
    assert res_hls.target is not None
    assert res_hls.target.url == "https://v.redd.it/vid456/HLSPlaylist.m3u8?x=1&y=2"
    assert res_hls.target.fallback_url == "https://www.reddit.com/r/flicks/comments/p1/title/"

    p_no_manifest = _post({"is_video": True, "url": "https://v.redd.it/vid789"})
    res_no_manifest = classify_post(p_no_manifest)
    assert res_no_manifest.target is not None
    assert res_no_manifest.target.url == "https://www.reddit.com/r/flicks/comments/p1/title/"
    assert res_no_manifest.target.fallback_url is None


def test_allowlisted_hosts_direct_video_and_extra_domains():
    for url in [
        "https://i.imgur.com/clip.gifv",
        "https://i.imgur.com/clip.mp4",
        "https://imgur.com/a/album123",
        "https://imgur.com/gallery/gal456",
        "https://streamable.com/abcde",
        "https://www.erome.com/a/xyz987",
        "https://cdn.example.org/files/movie.mp4",
        "https://cdn.example.org/files/movie.webm?token=1",
        "https://cdn.example.org/files/movie.mov",
        "https://cdn.example.org/files/movie.m4v",
    ]:
        assert classify_post(_post({"url": url})).target is not None, url

    assert {"redgifs.com", "streamable.com", "erome.com"}.issubset(DEFAULT_ALLOWLIST_DOMAINS)

    blocked = classify_post(_post({"url": "https://promo.example.com/creator"}))
    assert blocked.target is None
    assert blocked.skip_reason == "unsupported_host"
    assert blocked.domain == "promo.example.com"

    allowed = classify_post(_post({"url": "https://customhost.tv/watch/1"}), extra_domains={"customhost.tv"})
    assert allowed.target is not None

    allowed_sub = classify_post(_post({"url": "https://cdn.customhost.tv/watch/2"}), extra_domains={"customhost.tv"})
    assert allowed_sub.target is not None

    suffix_trap = classify_post(_post({"url": "https://notcustomhost.tv/watch/3"}), extra_domains={"customhost.tv"})
    assert suffix_trap.target is None
    assert suffix_trap.skip_reason == "unsupported_host"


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


def test_unwraps_nested_crosspost_and_guards_against_cycles():
    cyclic_parent: dict = {
        "id": "orig1",
        "url": "https://www.reddit.com/r/orig/comments/orig1/t/",
        "is_self": False,
    }
    cyclic_parent["crosspost_parent_list"] = [cyclic_parent]
    res = classify_post(_post({"crosspost_parent_list": [cyclic_parent]}))
    assert res.target is None
    assert res.skip_reason == "unsupported_host"
    assert res.domain == "www.reddit.com"


def test_native_reddit_gif_uses_fallback_url_before_permalink():
    post = _post({
        "is_video": True,
        "url": "https://i.redd.it/samplegif01.gif",
        "media": {
            "reddit_video": {
                "dash_url": None,
                "hls_url": None,
                "fallback_url": "https://cf.preview.redd.it/samplegif01.gif?width=800&amp;format=mp4&amp;s=abc",
            }
        },
    })
    res = classify_post(post)
    assert res.target is not None
    assert res.target.is_native_video is True
    assert res.target.url == "https://cf.preview.redd.it/samplegif01.gif?width=800&format=mp4&s=abc"
    assert res.target.fallback_url == "https://www.reddit.com/r/flicks/comments/p1/title/"
