"""Regression coverage for the publication-age retention API."""

import json
from datetime import datetime, timedelta, timezone

from utils.cache_retention import (
    RetentionScope,
    delete_expired_bodies,
    plan_publication_retention,
)

from test_cache_retention import FakeRedis, body, put_index


def test_plan_is_read_only_and_newest_shared_row_date_wins():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    cutoff = now - timedelta(days=30)
    client = FakeRedis(now)
    index_a = "router_cache:reuters:a:metadata-list"
    index_b = "router_cache:reuters:b:metadata-list"
    key = "router_cache:reuters:shared"
    put_index(client, index_a, [{"cache_key": key, "created_time": (cutoff - timedelta(days=1)).isoformat()}])
    put_index(client, index_b, [{"cache_key": key, "created_time": (cutoff + timedelta(seconds=1)).isoformat()}])
    client.data[key] = body(key, (cutoff - timedelta(days=2)).isoformat())
    before = dict(client.data)

    plan = plan_publication_retention(client, RetentionScope("router_cache:reuters", (index_a, index_b)), cutoff)

    assert plan.updates == {}
    assert plan.eligible_bodies == frozenset()
    assert plan.index_values[index_a] == before[index_a]
    assert client.data == before


def test_delete_rechecks_current_references_after_plan():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    cutoff = now - timedelta(days=30)
    client = FakeRedis(now)
    index = "router_cache:reuters:a:metadata-list"
    key = "router_cache:reuters:old"
    put_index(client, index, [])
    client.data[key] = body(key, (cutoff - timedelta(days=1)).isoformat())
    plan = plan_publication_retention(client, RetentionScope("router_cache:reuters", (index,)), cutoff)
    put_index(client, index, [{"cache_key": key, "created_time": (cutoff - timedelta(days=1)).isoformat()}])

    removed = delete_expired_bodies(
        client, RetentionScope("router_cache:reuters", (index,)), cutoff,
        plan.eligible_bodies, guard=lambda _pipe: None,
    )

    assert removed == 0
    assert key in client.data


def test_scan_orphans_false_does_not_remove_unreferenced_body():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    cutoff = now - timedelta(days=30)
    client = FakeRedis(now)
    index = "router_cache:reuters:a:metadata-list"
    key = "router_cache:reuters:orphan"
    put_index(client, index, [])
    client.data[key] = body(key, (cutoff - timedelta(days=1)).isoformat())

    plan = plan_publication_retention(
        client, RetentionScope("router_cache:reuters", (index,)), cutoff, scan_orphans=False,
    )

    assert plan.eligible_bodies == frozenset()
    assert json.loads(client.data[index]) == []
    assert key in client.data


def test_body_date_can_expire_an_undated_row_but_undated_body_stays():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    cutoff = now - timedelta(days=30)
    client = FakeRedis(now)
    index = "router_cache:reuters:a:metadata-list"
    dated = "router_cache:reuters:dated"
    undated = "router_cache:reuters:undated"
    exact = "router_cache:reuters:boundary"
    old = (cutoff - timedelta(seconds=1)).isoformat()
    put_index(client, index, [
        {"cache_key": dated},
        {"cache_key": undated, "created_time": old},
        {"cache_key": exact, "created_time": old},
    ])
    client.data.update({
        dated: body(dated, old),
        undated: body(undated, None),
        exact: body(exact, cutoff.isoformat()),
    })

    plan = plan_publication_retention(client, RetentionScope("router_cache:reuters", (index,)), cutoff)

    assert plan.eligible_bodies == {dated}
    assert [row["cache_key"] for row in plan.remaining_items[index]] == [undated, exact]
