"""Checks for one-shot crawl progress and safe publication."""

from datetime import datetime, timezone
from xml.etree import ElementTree

import redis

from application import cleaner, crawler
from application.feed_publication import FeedBinding, FeedGroup
from application.feed_catalog import FeedDefinition
from application.scheduler_jobs import CrawlJob
from router.base_router import BaseRouter
from test_cache_retention import FakePipeline, FakeRedis, body, put_index
from utils.cache_retention import RetentionScope


class WorkerPipeline(FakePipeline):
    def delete(self, *keys):
        self.operations.append(("unlink", keys, {}))


class WorkerRedis(FakeRedis):
    def pipeline(self):
        return WorkerPipeline(self)

    def set(self, key, value, **kwargs):
        written = super().set(key, value, **kwargs)
        if written and isinstance(value, bytes):
            self.data[key] = value
        return written

    def eval(self, _script, _numkeys, key, token):
        return self.unlink(key) if self.get(key) == token else 0


def fixture_group(client, router_path="/fixture"):
    router = BaseRouter(router_path=router_path, feed_title="Fixture", original_link="https://fixture.example")
    feed = FeedBinding(FeedDefinition(router_path, "fixture"), router)
    prefix = f"router_cache:{router_path[1:]}"
    group = FeedGroup(RetentionScope(prefix, (feed.index,)), (feed,))
    article = f"{group.scope.prefix}:fixture"
    created = "2026-10-10T00:00:00Z"
    row = {"cache_key": article, "title": "From the index", "guid": "item-1",
           "link": "https://fixture.example/story", "created_time": created}
    put_index(client, feed.index, [row])
    client.data[article] = body(article, created)
    return group, feed, article


def test_seed_and_cleanup_update_the_gateway_document(monkeypatch):
    client = WorkerRedis(datetime(2026, 12, 24, tzinfo=timezone.utc))
    group, feed, article = fixture_group(client)
    monkeypatch.setattr(cleaner, "feed_groups", lambda: (group,))

    assert crawler._run_group(client, group, (), 15, True, False)
    assert ElementTree.fromstring(client.data[feed.key]).findtext("channel/item/title") == "From the index"

    before = dict(client.data)
    assert cleaner.clean(client)
    assert client.data == before

    assert cleaner.clean(client, apply=True)
    assert ElementTree.fromstring(client.data[feed.key]).find("channel/item") is None
    assert client.data[feed.index] == "[]"
    assert article not in client.data


def test_duplicate_tick_skips_refresh_and_lost_lease_keeps_last_document():
    client = WorkerRedis(datetime(2026, 12, 24, tzinfo=timezone.utc))
    group, feed, _article = fixture_group(client)
    calls = []
    job = CrawlJob("/fixture", lambda: True, lambda: not calls.append("refresh"))

    assert crawler._run_group(client, group, (job,), 15, False, False)
    assert crawler._run_group(client, group, (job,), 15, False, False)
    assert calls == ["refresh"]

    before = client.data[feed.key]
    client.data[group.pending_key] = "1"
    client.before_execute = lambda fake: fake.set(f"rss_flask:worker:lease:{group.scope.prefix}", "next")
    assert not crawler._run_group(client, group, (), 15, True, False)
    assert client.data[feed.key] == before
    assert client.data[group.pending_key] == "1"


def test_crawl_continues_after_a_source_raises():
    client = WorkerRedis(datetime(2026, 12, 24, tzinfo=timezone.utc))
    group, feed, _article = fixture_group(client)
    calls = []

    def fail():
        raise ValueError("fixture failure")

    jobs = (
        CrawlJob("/failed", lambda: True, fail),
        CrawlJob("/available", lambda: True, lambda: not calls.append("refresh")),
    )
    assert not crawler._run_group(client, group, jobs, 15, False, False)
    assert calls == ["refresh"]
    assert client.data[feed.key]
