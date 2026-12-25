import datetime as dt
import json

import pytest

import utils.cache_store as cache_store
from utils.cache_store import _merge_metadata_dicts, _metadata_to_dict, metadata_list_key, router_last_build_time_key
from utils.feed_item_object import Metadata


def test_metadata_keys_are_namespaced_by_suffix():
    assert metadata_list_key("router_cache:test") == "router_cache:test:metadata-list"
    assert router_last_build_time_key("router_cache:test") == "router_cache:test:last-build-time"


def test_merge_metadata_prefers_incoming_and_appends_existing_items():
    existing = [
        {"cache_key": "old-1", "title": "old one"},
        {"cache_key": "shared", "title": "stale title"},
    ]
    incoming = [
        {"cache_key": "shared", "title": "fresh title"},
        {"cache_key": "new-1", "title": "new one"},
    ]

    assert _merge_metadata_dicts(existing, incoming) == [
        {"cache_key": "shared", "title": "fresh title"},
        {"cache_key": "new-1", "title": "new one"},
        {"cache_key": "old-1", "title": "old one"},
    ]


def test_metadata_to_dict_serializes_datetime():
    created_time = dt.datetime(2026, 5, 13, 10, 30, tzinfo=dt.timezone.utc)
    metadata = Metadata(title="Title", link="https://example.com", guid="guid", created_time=created_time)

    payload = _metadata_to_dict(metadata)

    assert payload["created_time"] == created_time.isoformat()
    json.dumps(payload)


def test_redis_client_preserves_resp2_and_decoded_responses(monkeypatch):
    calls = []

    def fake_from_url(url, **options):
        calls.append((url, options))
        return object()

    monkeypatch.setattr(cache_store.redis, "from_url", fake_from_url)

    client = cache_store._create_redis_client("redis://cache.example/0")

    assert client is not None
    assert calls == [(
        "redis://cache.example/0",
        {"decode_responses": True, "protocol": 2, "socket_connect_timeout": 5, "socket_timeout": 5},
    )]


def test_article_batch_preserves_order_and_missing_slots(monkeypatch):
    calls = []

    class Client:
        def mget(self, keys):
            calls.append(keys)
            return [None if key == "missing" else json.dumps({"description": key}) for key in keys]

    monkeypatch.setattr(cache_store, "_redis_client", Client())
    monkeypatch.setattr(cache_store, "_ARTICLE_READ_BATCH_SIZE", 2)
    assert cache_store.read_feed_items_from_cache(["one", "missing", "two"]) == [
        {"description": "one"}, None, {"description": "two"},
    ]
    assert calls == [["one", "missing"], ["two"]]


def test_blank_body_never_replaces_existing_payload(monkeypatch):
    saved = {"old": {"description": "<p>Existing</p>"}}

    class Client:
        def set(self, key, payload):
            saved[key] = json.loads(payload)
            return True

    monkeypatch.setattr(cache_store, "_redis_client", Client())
    assert cache_store.write_feed_item_to_cache("old", {"description": None}) is False
    assert cache_store.write_feed_item_to_cache("new", {"description": " 	"}) is False
    assert saved == {"old": {"description": "<p>Existing</p>"}}


def test_metadata_merge_retries_and_only_publishes_rows_with_bodies(monkeypatch):
    index = cache_store.metadata_list_key("feed")
    stored = {
        index: json.dumps([{"cache_key": "old", "title": "Old"}]),
        "good": json.dumps({"description": "<p>Good</p>"}),
        "blank": json.dumps({"description": ""}),
    }
    watches = []

    class Pipeline:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def watch(self, *keys):
            watches.append(keys)

        def get(self, key):
            return stored.get(key)

        def mget(self, keys):
            return [stored.get(key) for key in keys]

        def multi(self):
            pass

        def set(self, key, payload):
            self.write = key, payload

        def execute(self):
            if len(watches) == 1:
                stored[index] = json.dumps([
                    {"cache_key": "other", "title": "Concurrent"},
                    {"cache_key": "old", "title": "Old"},
                ])
                raise cache_store.redis.WatchError
            key, payload = self.write
            stored[key] = payload
            return [True]

    class Client:
        def pipeline(self):
            return Pipeline()

    monkeypatch.setattr(cache_store, "_redis_client", Client())
    rows = [Metadata(title=key, cache_key=key) for key in ("good", "blank", "missing")]
    assert cache_store.write_metadata_list("feed", rows) == 1
    assert watches == [(index, "good", "blank", "missing")] * 2
    assert [row["cache_key"] for row in json.loads(stored[index])] == ["good", "other", "old"]


@pytest.mark.parametrize("current_generation, accepted", [("3", True), ("4", False)])
def test_failed_access_record_resets_observation_and_checks_for_concurrent_cleanup(
    monkeypatch, current_generation, accepted,
):
    writes = []

    class Client:
        def eval(self, *args):
            raise cache_store.redis.ConnectionError("lost reply")

        def time(self):
            return 1800000000, 0

        def set(self, key, value):
            writes.append((key, value))
            return True

        def get(self, key):
            assert writes == [(cache_store.TRACKING_SINCE_KEY, 1800000000)]
            assert key == cache_store.generation_key("router_cache:sar")
            return current_generation

    monkeypatch.setattr(cache_store, "_redis_client", Client())
    monkeypatch.setattr(cache_store, "_tracking_gap", False)
    assert cache_store.record_feed_access("router_cache:sar", 3, ("story",)) is accepted
    assert writes == [(cache_store.TRACKING_SINCE_KEY, 1800000000)]
    assert cache_store._tracking_reliable()


def test_unavailable_tracking_and_observation_reset_require_a_retry(monkeypatch):
    class Client:
        def eval(self, *args):
            raise cache_store.redis.ConnectionError("disconnected")

        def time(self):
            return 1800000000, 0

        def set(self, key, value):
            raise cache_store.redis.ConnectionError("disconnected")

    monkeypatch.setattr(cache_store, "_redis_client", Client())
    monkeypatch.setattr(cache_store, "_tracking_gap", False)
    assert not cache_store.record_feed_access("router_cache:sar", 3, ("story",))
    assert not cache_store._tracking_reliable()
