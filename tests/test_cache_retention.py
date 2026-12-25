"""Focused safety checks for scheduled Redis retention."""

import fnmatch
import json
from datetime import datetime, timezone

import pytest
import redis

from utils import cache_retention as retention
from utils.retention_keys import RETENTION_SECONDS, TRACKING_SINCE_KEY, access_key, generation_key


class FakePipeline:
    def __init__(self, client):
        self.client = client
        self.watched_version = None
        self.operations = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def watch(self, *_keys):
        self.watched_version = self.client.version

    def get(self, key):
        return self.client.get(key)

    def mget(self, keys):
        return self.client.mget(keys)

    def exists(self, *keys):
        return sum(self.client.exists(key) for key in keys)

    def zmscore(self, key, members):
        return [self.client.zscore(key, member) for member in members]

    def multi(self):
        return None

    def set(self, key, value, **kwargs):
        self.operations.append(("set", (key, value), kwargs))

    def unlink(self, *keys):
        self.operations.append(("unlink", keys, {}))

    def zrem(self, key, *members):
        self.operations.append(("zrem", (key, *members), {}))

    def incr(self, key):
        self.operations.append(("incr", (key,), {}))

    def execute(self):
        if self.client.before_execute is not None:
            callback = self.client.before_execute
            self.client.before_execute = None
            callback(self.client)
        if self.watched_version != self.client.version:
            raise redis.WatchError("fake watched key changed")
        for name, args, kwargs in self.operations:
            getattr(self.client, name)(*args, **kwargs)
        return [True] * len(self.operations)


class FakeRedis:
    def __init__(self, now):
        self.data = {}
        self.sorted_sets = {}
        self.now = now
        self.version = 0
        self.before_execute = None

    def time(self):
        return int(self.now.timestamp()), self.now.microsecond

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, nx=False, **_kwargs):
        if nx and key in self.data:
            return False
        self.data[key] = str(value)
        self.version += 1
        return True

    def mget(self, keys):
        return [self.data.get(key) for key in keys]

    def exists(self, key):
        return int(key in self.data)

    def unlink(self, *keys):
        removed = 0
        for key in keys:
            if key in self.data:
                del self.data[key]
                removed += 1
        if removed:
            self.version += 1
        return removed

    def incr(self, key):
        value = int(self.data.get(key, 0)) + 1
        self.data[key] = str(value)
        self.version += 1
        return value

    def zadd(self, key, mapping):
        self.sorted_sets.setdefault(key, {}).update(mapping)
        self.version += 1

    def zscore(self, key, member):
        return self.sorted_sets.get(key, {}).get(member)

    def zrem(self, key, *members):
        values = self.sorted_sets.get(key, {})
        for member in members:
            values.pop(member, None)
        self.version += 1

    def zremrangebyscore(self, key, minimum, maximum):
        del minimum
        values = self.sorted_sets.get(key, {})
        upper = float(str(maximum).lstrip("("))
        removed = [member for member, score in values.items() if score < upper]
        for member in removed:
            del values[member]
        if removed:
            self.version += 1
        return len(removed)

    def scan_iter(self, match=None, count=None):
        del count
        return (key for key in self.data if fnmatch.fnmatch(key, match or "*"))

    def pipeline(self):
        return FakePipeline(self)


def scope(*indexes):
    return retention.RetentionScope("router_cache:reuters", indexes)


def seed(client, now):
    client.data[TRACKING_SINCE_KEY] = str(int(now.timestamp()) - RETENTION_SECONDS - 1)


def body(key, created_time):
    return json.dumps({
        "cache_key": key, "created_time": created_time, "title": "test",
        "link": "https://fixture.example/story", "description": "<p>fixture</p>",
    })


def put_index(client, index, rows):
    client.data[index] = json.dumps(rows)


def test_first_run_seeds_grace_epoch_without_deleting():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    index = "router_cache:reuters:feed:metadata-list"
    put_index(client, index, [])

    result = retention.prune_cache(client, [scope(index)])

    assert result.seeded_tracking
    assert int(client.data[TRACKING_SINCE_KEY]) == int(now.timestamp())


def test_legacy_seconds_and_recent_access_obey_strict_cutoff():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    index = "router_cache:reuters:feed:metadata-list"
    old = int(now.timestamp()) - RETENTION_SECONDS - 2
    exact = int(now.timestamp()) - RETENTION_SECONDS
    old_key = "router_cache:reuters:old"
    exact_key = "router_cache:reuters:exact"
    put_index(client, index, [
        {"cache_key": old_key, "created_time": str(old)},
        {"cache_key": exact_key, "created_time": str(exact)},
    ])
    client.data[old_key] = body(old_key, str(old))
    client.data[exact_key] = body(exact_key, str(exact))
    client.zadd(access_key(scope(index).prefix), {exact_key: float(old)})

    result = retention.prune_cache(client, [scope(index)])

    assert result.removed_rows == 1
    assert old_key not in client.data
    assert exact_key in client.data


def test_batch_size_one_completes_multiple_batches_and_increments_generation():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    index = "router_cache:reuters:feed:metadata-list"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    keys = [f"router_cache:reuters:old-{number}" for number in range(2)]
    put_index(client, index, [{"cache_key": key, "created_time": old} for key in keys])
    for key in keys:
        client.data[key] = body(key, old)

    result = retention.prune_cache(client, [scope(index)], batch_size=1)

    assert result.removed_rows == 2
    assert result.removed_bodies == 2
    assert client.data[index] == "[]"
    assert client.data[generation_key(scope(index).prefix)] == "2"


def test_same_body_references_are_removed_from_all_siblings():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    indexes = ("router_cache:reuters:world:metadata-list", "router_cache:reuters:business:metadata-list")
    key = "router_cache:reuters:shared"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    for index in indexes:
        put_index(client, index, [{"cache_key": key, "created_time": old, "title": index}])
    client.data[key] = body(key, old)

    result = retention.prune_cache(client, [scope(*indexes)])

    assert result.removed_rows == 2
    assert result.removed_bodies == 1


def test_newest_shared_metadata_date_protects_body_and_rows():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    indexes = ("router_cache:reuters:world:metadata-list", "router_cache:reuters:business:metadata-list")
    key = "router_cache:reuters:shared"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    recent = int(now.timestamp()) - 10
    put_index(client, indexes[0], [{"cache_key": key, "created_time": old}])
    put_index(client, indexes[1], [{"cache_key": key, "created_time": recent}])
    client.data[key] = body(key, old)

    result = retention.prune_cache(client, [scope(*indexes)])

    assert result.removed_rows == 0
    assert key in client.data


def test_orphan_and_missing_aged_rows_are_removed_but_uncertain_rows_stay():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    index = "router_cache:reuters:feed:metadata-list"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    missing = "router_cache:reuters:missing"
    orphan = "router_cache:reuters:orphan"
    uncertain = "router_cache:reuters:uncertain"
    put_index(client, index, [
        {"cache_key": missing, "created_time": old},
        {"cache_key": uncertain, "created_time": "unknown"},
    ])
    client.data[orphan] = body(orphan, old)
    client.data[uncertain] = body(uncertain, "unknown")
    nonarticle = "router_cache:reuters:state"
    client.data[nonarticle] = json.dumps({"created_time": old, "cursor": True})

    result = retention.prune_cache(client, [scope(index)])

    assert result.removed_rows == 1
    assert result.removed_orphans == 1
    assert missing not in client.data[index]
    assert orphan not in client.data
    assert uncertain in client.data
    assert nonarticle in client.data


def test_unexpected_index_makes_scope_skip_without_deleting():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    declared = "router_cache:reuters:feed:metadata-list"
    unexpected = "router_cache:reuters:retired:metadata-list"
    key = "router_cache:reuters:old"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    put_index(client, declared, [])
    put_index(client, unexpected, [{"cache_key": key, "created_time": old}])
    client.data[key] = body(key, old)

    result = retention.prune_cache(client, [scope(declared)])

    assert result.skipped_scopes == 1
    assert key in client.data


@pytest.mark.parametrize("missing_at", ["scan", "read"])
def test_incomplete_index_inventory_never_turns_a_shared_body_into_an_orphan(missing_at, monkeypatch):
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    world = "router_cache:reuters-world:feed:metadata-list"
    business = "router_cache:reuters-business:feed:metadata-list"
    key = "router_cache:reuters:shared"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    put_index(client, world, [])
    client.data[key] = body(key, old)
    if missing_at == "read":
        put_index(client, business, [{"cache_key": key, "created_time": old}])
        read = client.mget

        def lose_index(keys):
            client.data.pop(business, None)
            return read(keys)

        monkeypatch.setattr(client, "mget", lose_index)

    result = retention.prune_cache(client, [scope(world, business)])

    assert result.skipped_scopes == 1
    assert result.removed_bodies == 0
    assert key in client.data


@pytest.mark.parametrize("published", [None, "unknown"])
def test_old_metadata_alone_cannot_expire_an_undated_body(published):
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    index = "router_cache:reuters:feed:metadata-list"
    key = "router_cache:reuters:undated"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    put_index(client, index, [{"cache_key": key, "created_time": old}])
    client.data[key] = body(key, published)
    before = client.data.copy()

    result = retention.prune_cache(client, [scope(index)])

    assert result.removed_rows == result.removed_bodies == 0
    assert client.data == before


@pytest.mark.parametrize("mutation", ["access", "body"])
def test_change_after_watch_aborts_transaction_and_preserves_data(mutation):
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    index = "router_cache:reuters:feed:metadata-list"
    key = "router_cache:reuters:old"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    put_index(client, index, [{"cache_key": key, "created_time": old}])
    client.data[key] = body(key, old)

    if mutation == "access":
        client.before_execute = lambda current: current.zadd(access_key(scope(index).prefix), {key: now.timestamp()})
    else:
        def update_body(current):
            current.data[key] = body(key, now.timestamp())
            current.version += 1

        client.before_execute = update_body

    result = retention.prune_cache(client, [scope(index)])

    assert result.removed_rows == 0
    assert key in client.data


def test_reuters_writer_lock_aborts_batch():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    client = FakeRedis(now)
    seed(client, now)
    index = "router_cache:reuters:feed:metadata-list"
    key = "router_cache:reuters:old"
    old = int(now.timestamp()) - RETENTION_SECONDS - 10
    put_index(client, index, [{"cache_key": key, "created_time": old}])
    client.data[key] = body(key, old)
    lock = "cache_lock:reuters"
    client.data[lock] = "writer"

    result = retention.prune_cache(
        client,
        [retention.RetentionScope("router_cache:reuters", (index,), (lock,))],
    )

    assert result.skipped_scopes == 1
    assert key in client.data
