"""Read-only Redis access for the RSS gateway."""

from __future__ import annotations

import logging
import os
from threading import Lock

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from application.feed_catalog import snapshot_key
from utils.config import load_config

_client: redis.Redis | None = None
_client_lock = Lock()


def _redis_url() -> str:
    config = load_config()
    return (os.environ.get("RSS_GATEWAY_REDIS_URL")
            or os.environ.get("RSS_REDIS_URL")
            or config.get("rss_redis_url", "redis://localhost:6379/0"))


def _get_client() -> redis.Redis:
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = redis.Redis.from_url(
                    _redis_url(), decode_responses=False, protocol=2,
                    socket_connect_timeout=1, socket_timeout=1, max_connections=8,
                    retry=Retry(NoBackoff(), 0),
                )
    return _client


def redis_is_ready() -> bool:
    try:
        return bool(_get_client().ping())
    except redis.RedisError:
        return False


def read_snapshot(path: str) -> bytes | None:
    try:
        value = _get_client().get(snapshot_key(path))
    except redis.RedisError:
        logging.exception("Redis snapshot read failed for %s", path)
        raise
    if value is None:
        return None
    return value if isinstance(value, bytes) else str(value).encode("utf-8")
