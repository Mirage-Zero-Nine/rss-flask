"""Renewable Redis ownership shared by crawler and cleaner mutations."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Event, Thread
from typing import Any
from uuid import uuid4

import redis
from redis.client import Pipeline


lease_seconds = 120
_active_lease: ContextVar["ScopeLease | None"] = ContextVar("worker_scope_lease", default=None)

_renew = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return 0
"""

_release = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


@dataclass
class ScopeLease:
    client: redis.Redis
    key: str
    token: str
    changed: bool = False

    def watch(self, pipe: Pipeline) -> None:
        pipe.watch(self.key)
        if pipe.get(self.key) != self.token:
            raise redis.WatchError("RSS worker lost ownership of the source scope")

    def set(self, key: str, value: str, **options: Any) -> bool:
        with self.client.pipeline() as pipe:
            self.watch(pipe)
            pipe.multi()
            pipe.set(key, value, **options)
            return bool(pipe.execute()[0])


def current_lease() -> ScopeLease | None:
    return _active_lease.get()


@contextmanager
def scope_lease(client: redis.Redis, prefix: str) -> Iterator[ScopeLease | None]:
    lease = ScopeLease(client, f"rss_flask:worker:lease:{prefix}", uuid4().hex)
    if not client.set(lease.key, lease.token, nx=True, ex=lease_seconds):
        yield None
        return

    stopped = Event()

    def renew() -> None:
        while not stopped.wait(lease_seconds / 3):
            try:
                if not client.eval(_renew, 1, lease.key, lease.token, lease_seconds):
                    return
            except redis.RedisError:
                # Every write still checks ownership, including after a Redis interruption.
                return

    thread = Thread(target=renew, name=f"lease-{prefix}", daemon=True)
    token = _active_lease.set(lease)
    thread.start()
    try:
        yield lease
    finally:
        _active_lease.reset(token)
        stopped.set()
        thread.join()
        try:
            client.eval(_release, 1, lease.key, lease.token)
        except redis.RedisError:
            # The expiry releases ownership if Redis is unavailable.
            pass
