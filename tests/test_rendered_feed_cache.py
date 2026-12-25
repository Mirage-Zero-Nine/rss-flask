from datetime import datetime, timezone
from threading import Barrier, Event, Thread

import pytest

from utils.rendered_feed_cache import RenderedFeedCache


VERSION = datetime(2026, 12, 23, tzinfo=timezone.utc)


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
        return b"feed", True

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
    assert results == [b"feed", b"feed"]


def test_unrelated_keys_render_concurrently():
    cache = RenderedFeedCache()
    started = Barrier(2, timeout=5)
    release = Barrier(2, timeout=5)
    results = []

    def render():
        started.wait()
        release.wait()
        return b"feed", True

    threads = [
        Thread(target=lambda key=key: results.append(cache.get_or_render(key, VERSION, render)))
        for key in ("/one", "/two")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=6)

    assert results == [b"feed", b"feed"]


def test_renderer_failure_reaches_waiter_and_allows_retry(monkeypatch):
    cache = RenderedFeedCache()
    started = Event()
    waiting = Event()
    calls = 0

    def fail():
        nonlocal calls
        calls += 1
        started.set()
        assert waiting.wait(timeout=5)
        raise RuntimeError("broken")

    errors = []

    def request():
        try:
            cache.get_or_render("/feed", VERSION, fail)
        except RuntimeError as exc:
            errors.append(str(exc))

    first = Thread(target=request)
    first.start()
    assert started.wait(timeout=5)
    flight = cache._inflight[("/feed", VERSION)]
    result = flight.result

    def observe_wait():
        waiting.set()
        return result(timeout=5)

    monkeypatch.setattr(flight, "result", observe_wait)
    second = Thread(target=request)
    second.start()
    first.join(timeout=6)
    second.join(timeout=6)

    assert errors == ["broken", "broken"]
    assert cache.get_or_render("/feed", VERSION, lambda: (b"retry", True)) == b"retry"
    assert calls == 1


def test_false_retention_still_delivers_but_does_not_cache():
    cache = RenderedFeedCache()
    calls = 0

    def render():
        nonlocal calls
        calls += 1
        return b"uncached", False

    assert cache.get_or_render("/feed", VERSION, render) == b"uncached"
    assert cache.get_or_render("/feed", VERSION, render) == b"uncached"
    assert calls == 2


def test_ttl_and_version_expire_entries():
    now = [100.0]
    cache = RenderedFeedCache(clock=lambda: now[0], ttl_seconds=15)
    calls = 0

    def render():
        nonlocal calls
        calls += 1
        return f"feed-{calls}".encode(), True

    assert cache.get_or_render("/feed", VERSION, render) == b"feed-1"
    assert cache.get_or_render("/feed", VERSION, render) == b"feed-1"
    assert cache.get_or_render("/feed", VERSION.replace(day=22), render) == b"feed-2"
    now[0] = 115.0
    assert cache.get_or_render("/feed", VERSION, render) == b"feed-3"
    assert calls == 3


def test_byte_bound_evicts_oldest_entry():
    cache = RenderedFeedCache(max_bytes=5, max_entries=24)
    assert cache.get_or_render("/one", VERSION, lambda: (b"123", True)) == b"123"
    assert cache.get_or_render("/two", VERSION, lambda: (b"456", True)) == b"456"

    calls = 0

    def rerender():
        nonlocal calls
        calls += 1
        return b"new", True

    assert cache.get_or_render("/one", VERSION, rerender) == b"new"
    assert calls == 1


def test_invalid_render_body_is_not_left_in_flight():
    cache = RenderedFeedCache()
    with pytest.raises(TypeError):
        cache.get_or_render("/feed", VERSION, lambda: ("not-bytes", True))  # type: ignore[return-value]
    assert cache.get_or_render("/feed", VERSION, lambda: (b"ok", True)) == b"ok"
