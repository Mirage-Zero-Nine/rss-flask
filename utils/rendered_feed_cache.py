"""A bounded process-local cache for already-rendered RSS responses."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from sys import getsizeof
from typing import Callable, Hashable


@dataclass(frozen=True, slots=True)
class RenderedFeed:
    """Immutable rendered XML and the article cache keys it contains."""

    body: bytes
    article_keys: tuple[str, ...]


Render = Callable[[], tuple[RenderedFeed, bool]]
CacheKey = tuple[str, Hashable]


@dataclass
class _Entry:
    rendered: RenderedFeed
    stored_at: float
    weight: int


class RenderedFeedCache:
    """Byte-bounded, expiring LRU cache with per-feed single-flight renders."""

    def __init__(
        self,
        *,
        max_bytes: int = 64 * 1024 * 1024,
        max_entries: int = 24,
        ttl_seconds: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_bytes < 0:
            raise ValueError("max_bytes must be non-negative")
        if max_entries < 0:
            raise ValueError("max_entries must be non-negative")
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be non-negative")
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[CacheKey, _Entry] = OrderedDict()
        self._inflight: dict[CacheKey, Future[RenderedFeed]] = {}
        self._total_bytes = 0

    def get_or_render(self, feed_key: str, version: Hashable, render: Render) -> RenderedFeed:
        key = (feed_key, version)
        with self._lock:
            self._purge_expired_locked(self._clock())
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached.rendered

            flight = self._inflight.get(key)
            owner = flight is None
            if flight is None:
                flight = self._inflight[key] = Future()

        if not owner:
            return flight.result()

        try:
            rendered, retain = render()
            if not isinstance(rendered, RenderedFeed):
                raise TypeError("render must return RenderedFeed")
            if retain:
                self._retain(key, rendered)
            flight.set_result(rendered)
            return rendered
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)

    def _weight(self, rendered: RenderedFeed) -> int:
        # Include the tuple and string storage conservatively. This keeps a
        # large key list within the same byte budget as the XML body.
        return (
            getsizeof(rendered) + getsizeof(rendered.body) + getsizeof(rendered.article_keys)
            + sum(getsizeof(key) for key in rendered.article_keys)
        )

    def _retain(self, key: CacheKey, rendered: RenderedFeed) -> None:
        weight = self._weight(rendered)
        if self.max_entries == 0 or weight > self.max_bytes:
            return

        with self._lock:
            self._purge_expired_locked(self._clock())
            old = self._entries.pop(key, None)
            if old is not None:
                self._total_bytes -= old.weight
            self._entries[key] = _Entry(
                rendered=rendered,
                stored_at=self._clock(),
                weight=weight,
            )
            self._total_bytes += weight
            while len(self._entries) > self.max_entries or self._total_bytes > self.max_bytes:
                _old_key, evicted = self._entries.popitem(last=False)
                self._total_bytes -= evicted.weight

    def _purge_expired_locked(self, now: float) -> None:
        expired = [
            key for key, entry in self._entries.items()
            if now - entry.stored_at >= self.ttl_seconds
        ]
        for key in expired:
            entry = self._entries.pop(key)
            self._total_bytes -= entry.weight
