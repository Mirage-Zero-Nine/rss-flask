"""Worker-only bindings and publication of the Redis RSS documents."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
import json

import redis
from redis.client import Pipeline

from application import router_objects
from application.feed_catalog import FEEDS, FeedDefinition, snapshot_key
from router.base_router import BaseRouter
from utils.cache_retention import RetentionScope
from utils.cache_store import read_article_payloads, router_last_build_time_key
from utils.feed_item_object import convert_router_path_to_cache_prefix
from utils.retention_keys import generation_key
from utils.worker_lease import ScopeLease


@dataclass(frozen=True)
class FeedBinding:
    definition: FeedDefinition
    router: BaseRouter

    @property
    def index(self) -> str:
        return self.router.cache_index_key(self.definition.parameter)

    @property
    def key(self) -> str:
        return snapshot_key(self.definition.path)


@dataclass(frozen=True)
class FeedGroup:
    scope: RetentionScope
    feeds: tuple[FeedBinding, ...]

    @property
    def pending_key(self) -> str:
        return f"rss_flask:worker:pending:{self.scope.prefix}"


def feed_groups() -> tuple[FeedGroup, ...]:
    groups: dict[str, list[FeedBinding]] = {}
    for definition in FEEDS:
        groups.setdefault(definition.router_name, []).append(
            FeedBinding(definition, getattr(router_objects, definition.router_name))
        )
    return tuple(
        FeedGroup(
            scope=RetentionScope(
                prefix=convert_router_path_to_cache_prefix(feeds[0].router.router_path),
                indexes=tuple(feed.index for feed in feeds),
                lock_keys=router_objects.reuters_news.metadata_lock_keys() if name == "reuters_news" else (),
            ),
            feeds=tuple(feeds),
        )
        for name, feeds in groups.items()
    )


def render_documents(
    pipe: Pipeline,
    feeds: Iterable[FeedBinding],
    rows_by_index: dict[str, list[dict]],
) -> dict[str, bytes]:
    now = datetime.now(timezone.utc)
    documents = {}
    for feed in feeds:
        rows = rows_by_index[feed.index]
        raw_build = pipe.get(router_last_build_time_key(feed.definition.path))
        try:
            built = datetime.fromisoformat(raw_build) if raw_build else now
        except ValueError:
            built = now
        documents[feed.key] = feed.router.render_cached_rss(
            rows,
            parameter=feed.definition.parameter,
            last_build_time=built,
            read_items=lambda keys: read_article_payloads(pipe, keys),
        )
    return documents


def publish_documents(
    client: redis.Redis,
    group: FeedGroup,
    lease: ScopeLease,
    *,
    expected: dict[str, str] | None = None,
    updates: dict[str, list[dict]] | None = None,
) -> int:
    """Publish complete XML, alongside any retention changes to the indexes."""
    with client.pipeline() as pipe:
        pipe.watch(*group.scope.indexes, *group.scope.lock_keys, group.pending_key)
        if group.scope.lock_keys and pipe.exists(*group.scope.lock_keys):
            raise redis.WatchError("A Reuters writer holds a metadata lock")
        indexes = dict(zip(group.scope.indexes, pipe.mget(group.scope.indexes), strict=True))
        if expected is not None and indexes != expected:
            raise redis.WatchError("Feed indexes changed after age planning")

        rows_by_index = {}
        for key, raw in indexes.items():
            if raw is None:
                continue
            rows = json.loads(raw)
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError(f"Invalid RSS index {key}")
            rows_by_index[key] = rows
        changes = updates or {}
        rows_by_index.update(changes)
        feeds = [feed for feed in group.feeds if feed.index in rows_by_index]
        documents = render_documents(pipe, feeds, rows_by_index)

        lease.watch(pipe)
        pipe.multi()
        for key, rows in changes.items():
            pipe.set(key, json.dumps(rows, ensure_ascii=False), keepttl=True)
        if changes:
            pipe.incr(generation_key(group.scope.prefix))
        for key, xml in documents.items():
            pipe.set(key, xml)
        pipe.delete(group.pending_key)
        pipe.execute()
        return len(documents)
