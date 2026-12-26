import json
import logging
import os
import uuid
from collections import OrderedDict
from datetime import datetime
from threading import Lock
from typing import TYPE_CHECKING, Any, cast

import redis

from utils.config import load_config
from utils.retention_keys import TRACKING_SINCE_KEY, access_key, generation_key
from utils.router_constants import (
    last_build_time_ttl_seconds,
    warm_lock_ttl_seconds,
)
from utils.worker_lease import current_lease

if TYPE_CHECKING:
    from collections.abc import Iterable

    from utils.cache_retention import RetentionScope

config_data = load_config()

DEFAULT_REDIS_URL = os.environ.get("RSS_REDIS_URL") or config_data.get("rss_redis_url") or "redis://localhost:6379/0"
MetadataDict = dict[str, Any]
FeedItemPayload = dict[str, Any]
_NO_REDIS_LOCK_TOKEN = "no-redis-cache-lock"
_ARTICLE_READ_BATCH_SIZE = 128
_METADATA_WRITE_ATTEMPTS = 3
_tracking_lock = Lock()
_tracking_gap = False
FeedRenderVersion = tuple[datetime | None, int]

_RECORD_FEED_ACCESS = """
if (redis.call("GET", KEYS[2]) or "0") ~= ARGV[1] then
    return 0
end
local now = redis.call("TIME")[1]
redis.call("SET", KEYS[3], now, "NX")
for first = 2, #ARGV, 128 do
    local updates = {}
    for i = first, math.min(first + 127, #ARGV) do
        updates[#updates + 1] = now
        updates[#updates + 1] = ARGV[i]
    end
    redis.call("ZADD", KEYS[1], "GT", unpack(updates))
end
return 1
"""


def _create_redis_client(redis_url: str) -> redis.Redis:
    """Create the cache client with the application's legacy RESP2 wire protocol."""
    return redis.from_url(
        redis_url, decode_responses=True, protocol=2,
        socket_connect_timeout=5, socket_timeout=5,
    )


_redis_client: redis.Redis | None = _create_redis_client(DEFAULT_REDIS_URL)


def worker_redis_client() -> redis.Redis:
    if _redis_client is None or not _redis_client.ping():
        raise redis.ConnectionError("The RSS worker cannot reach Redis")
    return _redis_client


def _set_cache_value(key: str, value: str, **options: Any) -> bool:
    if _redis_client is None:
        return False
    lease = current_lease()
    if lease is None:
        return bool(_redis_client.set(key, value, **options))
    written = lease.set(key, value, **options)
    lease.changed |= written
    return written

def _has_client() -> bool:
    return _redis_client is not None


def cache_is_ready() -> bool:
    """Read-only readiness check; never expose connection details to clients."""
    if _redis_client is None:
        return False
    try:
        return bool(_redis_client.ping())
    except redis.RedisError:
        return False


def _log_error(action: str, exc: Exception) -> None:
    logging.error(f"Redis {action} failed: {exc}")


def metadata_list_key(cache_key: str) -> str:
    return f"{cache_key}:metadata-list"


def router_last_build_time_key(cache_key: str) -> str:
    return f"{cache_key}:last-build-time"


def read_metadata_list(cache_key: str) -> list[MetadataDict] | None:
    if not _has_client():
        return None

    try:
        raw = _redis_client.get(metadata_list_key(cache_key))
        if raw is None:
            return None

        return _decode_metadata_list(raw)
    except (redis.RedisError, ValueError) as exc:
        _log_error("read metadata list", exc)
        return None


def _decode_metadata_list(raw: str) -> list[MetadataDict]:
    metadata = json.loads(raw)
    if not isinstance(metadata, list) or not all(isinstance(item, dict) for item in metadata):
        raise ValueError("metadata list must contain only objects")
    return cast(list[MetadataDict], metadata)


def _metadata_identity(metadata_dict: MetadataDict) -> Any:
    return (
        metadata_dict.get("cache_key")
        or metadata_dict.get("guid")
        or metadata_dict.get("link")
        or metadata_dict.get("title")
    )


def _merge_metadata_dicts(existing_metadata: list[MetadataDict], incoming_metadata: list[MetadataDict]) -> list[MetadataDict]:
    merged: OrderedDict[Any, MetadataDict] = OrderedDict()

    for metadata_dict in incoming_metadata:
        identity = _metadata_identity(metadata_dict)
        if identity is None:
            identity = json.dumps(metadata_dict, sort_keys=True, ensure_ascii=False)
        merged[identity] = metadata_dict

    for metadata_dict in existing_metadata:
        identity = _metadata_identity(metadata_dict)
        if identity is None:
            identity = json.dumps(metadata_dict, sort_keys=True, ensure_ascii=False)
        if identity not in merged:
            merged[identity] = metadata_dict

    return list(merged.values())


def write_metadata_list(cache_key: str, metadata_list: list[Any]) -> int:
    """Merge only rows with usable bodies, while preserving previous rows."""
    if _redis_client is None or not metadata_list:
        return 0

    incoming = [_metadata_to_dict(metadata) for metadata in metadata_list if metadata.cache_key]
    article_keys = list(dict.fromkeys(row["cache_key"] for row in incoming))
    if not article_keys:
        return 0

    index_key = metadata_list_key(cache_key)
    lease = current_lease()
    for _ in range(_METADATA_WRITE_ATTEMPTS):
        try:
            with _redis_client.pipeline() as pipe:
                # A refresh or retention cleanup may change the index or a
                # body between verification and publication. Retry the merge.
                pipe.watch(index_key, *article_keys)
                if lease is not None:
                    lease.watch(pipe)
                raw_index = pipe.get(index_key)
                existing = _decode_metadata_list(raw_index) if raw_index is not None else []
                payloads = read_article_payloads(pipe, article_keys)
                available_keys = {
                    key for key, payload in zip(article_keys, payloads, strict=True)
                    if payload is not None and has_article_body(payload.get("description"))
                }
                publishable = [row for row in incoming if row["cache_key"] in available_keys]
                if not publishable:
                    return 0
                pipe.multi()
                pipe.set(index_key, json.dumps(_merge_metadata_dicts(existing, publishable)))
                pipe.execute()
                if lease is not None:
                    lease.changed = True
                return len(publishable)
        except redis.WatchError:
            continue
        except (redis.RedisError, TypeError, ValueError) as exc:
            if lease is not None:
                raise
            _log_error("write metadata list", exc)
            return 0
    if lease is not None:
        raise redis.WatchError(f"RSS index changed during publication for {index_key}")
    logging.warning("Redis metadata changed during publication for key=%s; will retry on refresh", cache_key)
    return 0


def replace_metadata_list(cache_key: str, metadata_list: list[Any]) -> bool:
    if _redis_client is None:
        return False

    try:
        payload = json.dumps([_metadata_to_dict(metadata) for metadata in metadata_list])
        return _set_cache_value(metadata_list_key(cache_key), payload)
    except (redis.RedisError, TypeError) as exc:
        if current_lease() is not None:
            raise
        _log_error("replace metadata list", exc)
        return False


def cache_lock_key(lock_name: str) -> str:
    return f"cache_lock:{lock_name}"


def acquire_cache_lock(lock_name: str, ttl_seconds: int = 120) -> str | None:
    if not _has_client():
        return _NO_REDIS_LOCK_TOKEN

    token = uuid.uuid4().hex
    lock_key = cache_lock_key(lock_name)
    lease = current_lease()
    try:
        result = (
            lease.set(lock_key, token, nx=True, ex=ttl_seconds)
            if lease is not None
            else _redis_client.set(lock_key, token, nx=True, ex=ttl_seconds)
        )
        if result is True or result == 1:
            return token
        return None
    except redis.RedisError as exc:
        if lease is not None:
            raise
        logging.warning("Failed to acquire cache lock for %s: %s. Allowing local execution.", lock_name, exc)
        return _NO_REDIS_LOCK_TOKEN


def release_cache_lock(lock_name: str, token: str) -> None:
    if not _has_client() or token == _NO_REDIS_LOCK_TOKEN:
        return

    lock_key = cache_lock_key(lock_name)
    script = """
    if redis.call("get", KEYS[1]) == ARGV[1] then
        return redis.call("del", KEYS[1])
    end
    return 0
    """
    try:
        _redis_client.eval(script, 1, lock_key, token)
    except redis.RedisError as exc:
        logging.warning("Failed to release cache lock for %s: %s", lock_name, exc)


def acquire_warm_lock(job_name: str) -> bool:
    if not _has_client():
        return True

    lock_key = f"warm_lock:{job_name}"
    try:
        result = _redis_client.set(lock_key, "1", nx=True, ex=warm_lock_ttl_seconds)
        return result is True or result == 1
    except redis.RedisError as exc:
        logging.warning("Failed to acquire warm lock for %s: %s. Allowing warm to proceed.", job_name, exc)
        return True


def release_warm_lock(job_name: str) -> None:
    if not _has_client():
        return

    lock_key = f"warm_lock:{job_name}"
    try:
        _redis_client.delete(lock_key)
    except redis.RedisError:
        pass


def _metadata_to_dict(metadata: Any) -> MetadataDict:
    metadata_dict = dict(metadata.__dict__)
    created_time = metadata_dict.get("created_time")
    if isinstance(created_time, datetime):
        metadata_dict["created_time"] = created_time.isoformat()
    return metadata_dict


def read_last_build_time(cache_key: str) -> datetime | None:
    if not _has_client():
        return None

    try:
        raw = _redis_client.get(router_last_build_time_key(cache_key))
        if raw is None:
            return None

        return datetime.fromisoformat(raw)
    except (redis.RedisError, ValueError) as exc:
        _log_error("read last build time", exc)
        return None


def read_feed_render_version(cache_key: str, article_prefix: str) -> FeedRenderVersion | None:
    """Obtain the refresh timestamp and prune generation in one Redis read."""
    if _redis_client is None:
        return None
    try:
        raw_time, raw_generation = _redis_client.mget([
            router_last_build_time_key(cache_key), generation_key(article_prefix),
        ])
        try:
            last_build = datetime.fromisoformat(raw_time) if raw_time is not None else None
        except ValueError as exc:
            _log_error("decode last build time", exc)
            last_build = None
        return last_build, int(raw_generation or 0)
    except (redis.RedisError, ValueError) as exc:
        _log_error("read feed version", exc)
        return None


def note_access_tracking_gap() -> None:
    global _tracking_gap
    with _tracking_lock:
        _tracking_gap = True


def _tracking_reliable() -> bool:
    with _tracking_lock:
        return not _tracking_gap


def _restore_tracking_observation(client: redis.Redis) -> None:
    global _tracking_gap
    with _tracking_lock:
        if _tracking_gap:
            client.set(TRACKING_SINCE_KEY, client.time()[0])
            _tracking_gap = False


def record_feed_access(article_prefix: str, generation: int, article_keys: tuple[str, ...]) -> bool:
    """Protect articles in a GET. Return false if the caller must retry."""
    if not article_keys:
        return True
    if _redis_client is None:
        note_access_tracking_gap()
        return False
    try:
        if not _tracking_reliable():
            _restore_tracking_observation(_redis_client)
        return bool(_redis_client.eval(
            _RECORD_FEED_ACCESS, 3, access_key(article_prefix), generation_key(article_prefix),
            TRACKING_SINCE_KEY, generation, *article_keys,
        ))
    except redis.RedisError as exc:
        note_access_tracking_gap()
        logging.warning("Redis feed access tracking failed (%s); cleanup observation will restart",
                        type(exc).__name__)
        # Persist a new observation window before serving an untracked GET.
        # This invalidates a cleaner's WATCH even if it already checked the
        # local flag. If cleanup committed first, discard the old render.
        try:
            _restore_tracking_observation(_redis_client)
            return int(_redis_client.get(generation_key(article_prefix)) or 0) == generation
        except (redis.RedisError, ValueError):
            return False


def run_cache_retention(scopes: "Iterable[RetentionScope]") -> None:
    """Run the scheduler's cleanup with the application's existing Redis connection."""
    from utils.cache_retention import prune_cache

    if _redis_client is None:
        logging.warning("Scheduled cache retention skipped because Redis is unavailable")
        return
    try:
        _restore_tracking_observation(_redis_client)
        summary = prune_cache(_redis_client, scopes, tracking_reliable=_tracking_reliable)
    except (redis.RedisError, ValueError) as exc:
        logging.warning("Scheduled cache retention stopped (%s)", type(exc).__name__)
        return
    logging.info("Scheduled cache retention: %s", summary)


def write_last_build_time(cache_key: str, last_build_time: datetime, ttl_seconds: int | None = None) -> None:
    if ttl_seconds is None:
        ttl_seconds = last_build_time_ttl_seconds

    if not _has_client():
        return

    try:
        value = last_build_time.isoformat() if isinstance(last_build_time, datetime) else str(last_build_time)
        _set_cache_value(router_last_build_time_key(cache_key), value, ex=ttl_seconds)
    except redis.RedisError as exc:
        if current_lease() is not None:
            raise
        _log_error("write last build time", exc)


def has_article_body(description: Any) -> bool:
    return isinstance(description, str) and bool(description.strip())


def write_feed_item_to_cache(key: str, payload: FeedItemPayload) -> bool:
    if not has_article_body(payload.get("description")):
        return False
    if _redis_client is None:
        logging.error("Redis client unavailable; feed item write skipped for key=%s", key)
        return False

    try:
        return _set_cache_value(key, json.dumps(payload))
    except (redis.RedisError, TypeError) as exc:
        if current_lease() is not None:
            raise
        _log_error("write feed item", exc)
        return False


def _decode_article(key: str, raw: str | None) -> FeedItemPayload | None:
    if raw is None:
        return None
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        _log_error("decode feed item", exc)
        return None
    if not isinstance(payload, dict):
        logging.error("Redis feed item for key=%s is not an object", key)
        return None
    return cast(FeedItemPayload, payload)


def read_article_payloads(
    client: redis.Redis, keys: list[str],
) -> list[FeedItemPayload | None]:
    """Read ordered batches and let Redis failures reach the publisher."""
    payloads = []
    for start in range(0, len(keys), _ARTICLE_READ_BATCH_SIZE):
        batch = keys[start:start + _ARTICLE_READ_BATCH_SIZE]
        payloads.extend(
            _decode_article(key, raw) for key, raw in zip(batch, client.mget(batch), strict=True)
        )
    return payloads


def read_feed_items_from_cache(keys: list[str]) -> list[FeedItemPayload | None] | None:
    """Read in order, including missing keys. Return None for a Redis error."""
    if _redis_client is None:
        return None
    try:
        return read_article_payloads(_redis_client, keys)
    except redis.RedisError as exc:
        _log_error("read feed item batch", exc)
        return None


def read_feed_item_from_cache(key: str | None) -> FeedItemPayload | None:
    if not key or _redis_client is None:
        return None
    try:
        return _decode_article(key, _redis_client.get(key))
    except redis.RedisError as exc:
        _log_error("read feed item", exc)
        return None
