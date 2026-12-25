"""A small process-local cache for already-rendered RSS responses."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from typing import Callable


Render = Callable[[], tuple[bytes, bool]]
CacheKey = tuple[str, datetime | None]


@dataclass
class _Rendered:
    body: bytes
    stored_at: float


class RenderedFeedCache:
    """Byte-bounded, expiring LRU cache with per-feed single-flight renders.

    ``render`` is called outside the cache lock.  Its boolean result controls
    whether the returned bytes are retained; bytes are delivered to all callers
    even when retention is false.  A renderer exception is delivered to current
    waiters and the failed flight is removed so a later call can retry.
    """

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
        self._entries: OrderedDict[CacheKey, _Rendered] = OrderedDict()
        self._inflight: dict[CacheKey, Future[bytes]] = {}
        self._total_bytes = 0

    def get_or_render(self, feed_key: str, version: datetime | None, render: Render) -> bytes:
        key = (feed_key, version)
        with self._lock:
            now = self._clock()
            self._purge_expired_locked(now)
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached.body

            flight = self._inflight.get(key)
            owner = flight is None
            if flight is None:
                flight = self._inflight[key] = Future()

        if not owner:
            return flight.result()

        try:
            body, retain = render()
            if not isinstance(body, bytes):
                raise TypeError("render must return bytes")
            if retain:
                self._retain(key, body)
            flight.set_result(body)
            return body
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)

    def _retain(self, key: CacheKey, body: bytes) -> None:
        size = len(body)
        if self.max_entries == 0 or size > self.max_bytes:
            return

        with self._lock:
            self._purge_expired_locked(self._clock())
            old = self._entries.pop(key, None)
            if old is not None:
                self._total_bytes -= len(old.body)
            self._entries[key] = _Rendered(body=body, stored_at=self._clock())
            self._total_bytes += size
            while (
                len(self._entries) > self.max_entries
                or self._total_bytes > self.max_bytes
            ):
                _old_key, evicted = self._entries.popitem(last=False)
                self._total_bytes -= len(evicted.body)

    def _purge_expired_locked(self, now: float) -> None:
        expired = [
            key for key, entry in self._entries.items()
            if now - entry.stored_at >= self.ttl_seconds
        ]
        for key in expired:
            entry = self._entries.pop(key)
            self._total_bytes -= len(entry.body)
