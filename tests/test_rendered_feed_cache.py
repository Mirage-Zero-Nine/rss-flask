from datetime import datetime, timezone
from threading import Barrier, Event, Thread

import pytest

from utils.rendered_feed_cache import RenderedFeed, RenderedFeedCache


VERSION = (datetime(2026, 12, 23, tzinfo=timezone.utc), 0)
FEED = RenderedFeed(b"feed", ("article:one", "article:two"))


def test_rendered_feed_is_immutable_and_cache_hit_preserves_article_keys():
    cache = RenderedFeedCache()
    assert cache.get_or_render("/feed", VERSION, lambda: (FEED, True)) is FEED
    assert cache.get_or_render("/feed", VERSION, lambda: pytest.fail("cache miss")) is FEED
    with pytest.raises((AttributeError, TypeError)):
        FEED.article_keys += ("article:three",)  # type: ignore[misc]


def test_same_key_and_version_coalesces_parallel_renders():
    cache = RenderedFeedCache()
    started = Barrier(2, timeout=5)
    release = Barrier(2, timeout=5)
    calls = 0
    results = []

    def render():
        nonlocal calls
        calls += 1
        started.wait()
        release.wait()
        return FEED, True

    def request():
        results.append(cache.get_or_render("/feed", VERSION, render))

    first = Thread(target=request)
    second = Thread(target=request)
    first.start()
    started.wait()
    second.start()
    release.wait()
    first.join(timeout=6)
    second.join(timeout=6)

    assert calls == 1
    assert results == [FEED, FEED]


def test_unrelated_keys_render_concurrently():
    cache = RenderedFeedCache()
    started = Barrier(2, timeout=5)
    release = Barrier(2, timeout=5)
    results = []

    def render():
        started.wait()
        release.wait()
        return FEED, True

    threads = [
        Thread(target=lambda key=key: results.append(cache.get_or_render(key, VERSION, render)))
        for key in ("/one", "/two")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=6)

    assert results == [FEED, FEED]


def test_renderer_failure_reaches_waiter_and_allows_retry():
    cache = RenderedFeedCache()
    started = Event()
    release = Event()
    errors = []

    def fail():
        started.set()
        assert release.wait(timeout=5)
        raise RuntimeError("broken")

    def request():
        try:
            cache.get_or_render("/feed", VERSION, fail)
        except RuntimeError as exc:
            errors.append(str(exc))

    first = Thread(target=request)
    first.start()
    assert started.wait(timeout=5)
    second = Thread(target=request)
    second.start()
    release.set()
    first.join(timeout=6)
    second.join(timeout=6)

    assert errors == ["broken", "broken"]
    assert cache.get_or_render("/feed", VERSION, lambda: (FEED, True)) is FEED


def test_false_retention_still_delivers_but_does_not_cache():
    cache = RenderedFeedCache()
    calls = 0

    def render():
        nonlocal calls
        calls += 1
        return FEED, False

    assert cache.get_or_render("/feed", VERSION, render) is FEED
    assert cache.get_or_render("/feed", VERSION, render) is FEED
    assert calls == 2


def test_ttl_and_prune_version_expire_or_separate_entries():
    now = [100.0]
    cache = RenderedFeedCache(clock=lambda: now[0], ttl_seconds=15)
    calls = 0
    other_version = (VERSION[0], 1)

    def render():
        nonlocal calls
        calls += 1
        return RenderedFeed(f"feed-{calls}".encode(), (f"article:{calls}",)), True

    assert cache.get_or_render("/feed", VERSION, render).body == b"feed-1"
    assert cache.get_or_render("/feed", VERSION, render).body == b"feed-1"
    assert cache.get_or_render("/feed", other_version, render).body == b"feed-2"
    now[0] = 115.0
    assert cache.get_or_render("/feed", VERSION, render).body == b"feed-3"
    assert calls == 3


def test_byte_bound_includes_attached_article_keys():
    cache = RenderedFeedCache(max_bytes=250, max_entries=24)
    first = RenderedFeed(b"123", ("a" * 20,))
    second = RenderedFeed(b"456", ("b" * 20,))
    assert cache.get_or_render("/one", VERSION, lambda: (first, True)) is first
    assert cache.get_or_render("/two", VERSION, lambda: (second, True)) is second

    calls = 0

    def rerender():
        nonlocal calls
        calls += 1
        return FEED, True

    assert cache.get_or_render("/one", VERSION, rerender) is FEED
    assert calls == 1


def test_invalid_render_snapshot_is_not_left_in_flight():
    cache = RenderedFeedCache()
    with pytest.raises(TypeError):
        cache.get_or_render("/feed", VERSION, lambda: (b"not-snapshot", True))  # type: ignore[return-value]
    assert cache.get_or_render("/feed", VERSION, lambda: (FEED, True)) is FEED
