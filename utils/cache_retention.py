"""Prune old, unread RSS articles without leaving dangling feed references."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import redis

from utils.retention_keys import RETENTION_SECONDS, TRACKING_SINCE_KEY, access_key, generation_key


@dataclass(frozen=True)
class RetentionScope:
    prefix: str
    indexes: tuple[str, ...]
    lock_keys: tuple[str, ...] = ()


@dataclass
class RetentionResult:
    removed_rows: int = 0
    removed_bodies: int = 0
    removed_orphans: int = 0
    skipped_scopes: int = 0
    seeded_tracking: bool = False


@dataclass(frozen=True)
class PublicationRetentionPlan:
    """Read-only age-only cleanup proposal for one complete source scope.

    ``index_values`` contains the exact values read from Redis.  ``updates``
    contains only indexes whose rows would change; callers can therefore use
    it directly for a guarded publication transaction without accidentally
    rewriting an unchanged index.  No Redis mutation is performed while
    creating this object.
    """

    index_values: dict[str, str]
    updates: dict[str, list[dict[str, Any]]]
    eligible_bodies: frozenset[str]
    remaining_items: dict[str, list[dict[str, Any]]]
    removed_rows: int = 0
    removed_bodies: int = 0


def _as_text(value: Any) -> str | None:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return value if isinstance(value, str) else None


def _date(value: Any) -> datetime | None:
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    try:
        epoch = float(value)
    except ValueError:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value)
            except (TypeError, ValueError, OverflowError):
                return None
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    if epoch > 10**11:
        epoch /= 1000
    try:
        return datetime.fromtimestamp(epoch, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _row_key(row: dict[str, Any]) -> str:
    key = row.get("cache_key") or row.get("json_name")
    if not isinstance(key, str):
        raise ValueError("Feed row has no article key")
    return key


def _publication_inventory(
    client: redis.Redis, scope: RetentionScope, batch_size: int = 128,
    *, scan_orphans: bool = True,
) -> tuple[dict[str, str], dict[str, list[dict[str, Any]]], set[str]]:
    """Read and validate a scope's complete index inventory and body keys."""
    indexes = set(client.scan_iter(match=f"{scope.prefix}*:metadata-list", count=batch_size))
    indexes = {_as_text(key) for key in indexes}
    if None in indexes or indexes != set(scope.indexes):
        raise ValueError("Feed index inventory mismatch")
    raw_values = client.mget(scope.indexes)
    index_values: dict[str, str] = {}
    rows_by_index: dict[str, list[dict[str, Any]]] = {}
    body_pattern = re.compile(re.escape(scope.prefix) + r":[A-Za-z0-9_-]{1,100}\Z")
    for index, raw in zip(scope.indexes, raw_values, strict=True):
        text = _as_text(raw)
        if text is None:
            raise ValueError("Feed index disappeared or is unreadable")
        try:
            rows = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid feed index") from exc
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid feed index")
        for row in rows:
            key = _row_key(row)
            if not body_pattern.fullmatch(key):
                raise ValueError("Unexpected article reference")
        index_values[index] = text
        rows_by_index[index] = rows
    if scan_orphans:
        body_keys = {
            key for key in (_as_text(value) for value in client.scan_iter(match=f"{scope.prefix}:*", count=batch_size))
            if key is not None and body_pattern.fullmatch(key)
        }
    else:
        body_keys = {
            _row_key(row) for rows in rows_by_index.values() for row in rows
        }
    return index_values, rows_by_index, body_keys


def _publication_body_date(raw: Any) -> datetime | None:
    try:
        payload = json.loads(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not {"title", "link", "description", "created_time"} <= payload.keys():
        return None
    return _date(payload["created_time"])


def _utc(cutoff: datetime) -> datetime:
    return cutoff.replace(tzinfo=timezone.utc) if cutoff.tzinfo is None else cutoff.astimezone(timezone.utc)


def plan_publication_retention(
    client: redis.Redis,
    scope: RetentionScope,
    cutoff: datetime,
    *,
    scan_orphans: bool = True,
) -> PublicationRetentionPlan:
    """Use the newest known date and keep any present, undated body."""
    cutoff = _utc(cutoff)
    index_values, rows_by_index, scanned_bodies = _publication_inventory(
        client, scope, scan_orphans=scan_orphans,
    )
    references: dict[str, list[datetime]] = {}
    for rows in rows_by_index.values():
        for row in rows:
            dates = references.setdefault(_row_key(row), [])
            date = _date(row.get("created_time"))
            if date is not None:
                dates.append(date)

    keys = sorted(set(references) | scanned_bodies)
    eligible_rows = set()
    eligible_bodies = set()
    for start in range(0, len(keys), 128):
        batch = keys[start:start + 128]
        for key, raw in zip(batch, client.mget(batch), strict=True):
            dates = list(references.get(key, ()))
            if raw is not None:
                date = _publication_body_date(raw)
                if date is None:
                    continue
                dates.append(date)
            if dates and max(dates) < cutoff:
                eligible_rows.add(key)
                if raw is not None:
                    eligible_bodies.add(key)

    remaining = {
        index: [row for row in rows if _row_key(row) not in eligible_rows]
        for index, rows in rows_by_index.items()
    }
    updates = {
        index: rows for index, rows in remaining.items() if len(rows) != len(rows_by_index[index])
    }
    return PublicationRetentionPlan(
        index_values=index_values,
        updates=updates,
        eligible_bodies=frozenset(eligible_bodies),
        remaining_items=remaining,
        removed_rows=sum(len(rows_by_index[index]) - len(rows) for index, rows in updates.items()),
        removed_bodies=len(eligible_bodies),
    )


def delete_expired_bodies(
    client: redis.Redis,
    scope: RetentionScope,
    cutoff: datetime,
    candidate_keys: Collection[str],
    *,
    guard: Callable[[redis.client.Pipeline], None],
    batch_size: int = 128,
) -> int:
    """Unlink only unreferenced, dated bodies under the source scope guard."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    if not candidate_keys:
        return 0
    cutoff = _utc(cutoff)
    index_values, _, referenced = _publication_inventory(
        client, scope, batch_size, scan_orphans=False,
    )
    body_pattern = re.compile(re.escape(scope.prefix) + r":[A-Za-z0-9_-]{1,100}\Z")
    candidates = sorted(key for key in set(candidate_keys) - referenced if body_pattern.fullmatch(key))
    removed = 0
    for start in range(0, len(candidates), batch_size):
        batch = candidates[start:start + batch_size]
        with client.pipeline() as pipe:
            pipe.watch(*scope.indexes, *scope.lock_keys, *batch)
            if [_as_text(raw) for raw in pipe.mget(scope.indexes)] != list(index_values.values()):
                raise redis.WatchError("RSS indexes changed before unlink")
            if scope.lock_keys and pipe.exists(*scope.lock_keys):
                raise redis.WatchError("A legacy writer holds the source lock")
            expired = [
                key for key, raw in zip(batch, pipe.mget(batch), strict=True)
                if (date := _publication_body_date(raw)) is not None and date < cutoff
            ]
            if expired:
                guard(pipe)
                pipe.multi()
                pipe.unlink(*expired)
                removed += int(pipe.execute()[0])
    return removed


def _prune_scope(
    client: redis.Redis,
    scope: RetentionScope,
    tracking_raw: str,
    cutoff: datetime,
    batch_size: int,
    tracking_reliable: Callable[[], bool],
) -> Iterator[tuple[int, int, int]]:
    # An incomplete inventory could make a shared body appear orphaned.
    indexes = set(client.scan_iter(match=f"{scope.prefix}*:metadata-list", count=batch_size))
    if indexes != set(scope.indexes):
        raise ValueError("Feed index inventory mismatch")

    index_snapshot = client.mget(scope.indexes)
    rows_by_index: dict[str, list[dict[str, Any]]] = {}
    reference_dates: dict[str, list[datetime]] = {}
    body_pattern = re.compile(re.escape(scope.prefix) + r":[A-Za-z0-9_-]{1,100}\Z")
    for index, raw in zip(scope.indexes, index_snapshot, strict=True):
        if raw is None:
            raise ValueError("Feed index disappeared or is unreadable")
        rows = json.loads(raw)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid feed index")
        rows_by_index[index] = rows
        for row in rows:
            key = _row_key(row)
            if not body_pattern.fullmatch(key):
                raise ValueError("Unexpected article reference")
            dates = reference_dates.setdefault(key, [])
            date = _date(row.get("created_time"))
            if date is not None:
                dates.append(date)

    known_bodies = set(reference_dates)
    known_bodies.update(
        key for key in client.scan_iter(match=f"{scope.prefix}:*", count=batch_size)
        if body_pattern.fullmatch(key)
    )
    body_keys = sorted(
        key for key in known_bodies if all(date < cutoff for date in reference_dates.get(key, ()))
    )
    cutoff_score = cutoff.timestamp()
    served_key = access_key(scope.prefix)
    version_key = generation_key(scope.prefix)

    for start in range(0, len(body_keys), batch_size):
        if not tracking_reliable():
            raise redis.WatchError("Client tracking became unavailable")
        batch = body_keys[start:start + batch_size]
        with client.pipeline() as pipe:
            pipe.watch(*scope.indexes, *scope.lock_keys, TRACKING_SINCE_KEY, served_key, version_key, *batch)
            if pipe.get(TRACKING_SINCE_KEY) != tracking_raw or pipe.mget(scope.indexes) != index_snapshot:
                raise redis.WatchError("Tracking or feed index changed")
            if scope.lock_keys and pipe.exists(*scope.lock_keys):
                raise redis.WatchError("A non-transactional publisher holds its lock")
            generation = int(pipe.get(version_key) or 0)
            if not 0 <= generation < 2**63 - 1:
                raise ValueError("Invalid prune generation")
            payloads = pipe.mget(batch)
            last_accesses = pipe.zmscore(served_key, batch)

            eligible: set[str] = set()
            present: list[str] = []
            for key, raw, accessed in zip(batch, payloads, last_accesses, strict=True):
                if accessed is not None and accessed >= cutoff_score:
                    continue
                dates = list(reference_dates.get(key, ()))
                if raw is not None:
                    try:
                        article = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(article, dict) or not {"title", "link", "description", "created_time"} <= article.keys():
                        continue
                    date = _date(article.get("created_time"))
                    if date is None:
                        continue
                    dates.append(date)
                if not dates or max(dates) >= cutoff:
                    continue
                eligible.add(key)
                if raw is not None:
                    present.append(key)
            if not eligible:
                continue

            updates = {
                index: [row for row in rows if _row_key(row) not in eligible]
                for index, rows in rows_by_index.items()
            }
            serialized = {
                index: json.dumps(rows, ensure_ascii=False) for index, rows in updates.items()
                if len(rows) != len(rows_by_index[index])
            }
            removed_rows = sum(len(rows_by_index[index]) - len(updates[index]) for index in serialized)
            if not tracking_reliable():
                raise redis.WatchError("Client tracking became unavailable")
            pipe.multi()
            for index, raw in serialized.items():
                pipe.set(index, raw, keepttl=True)
            if present:
                pipe.unlink(*present)
            pipe.zrem(served_key, *sorted(eligible))
            pipe.incr(version_key)
            pipe.execute()

        index_snapshot = [
            serialized.get(index, raw) for index, raw in zip(scope.indexes, index_snapshot, strict=True)
        ]
        rows_by_index.update({index: updates[index] for index in serialized})
        yield removed_rows, len(present), sum(key not in reference_dates for key in present)

    # A manual deletion or an expired legacy key can leave old access scores.
    # The strict score boundary leaves recent fetches intact.
    client.zremrangebyscore(served_key, "-inf", f"({cutoff_score}")


def prune_cache(
    client: redis.Redis,
    scopes: Iterable[RetentionScope],
    *,
    batch_size: int = 128,
    tracking_reliable: Callable[[], bool] = lambda: True,
) -> RetentionResult:
    """Run a bounded-batch sweep. A failed transaction is safe to retry."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    seconds, _ = client.time()
    tracking_raw = client.get(TRACKING_SINCE_KEY)
    if tracking_raw is None:
        seeded = bool(client.set(TRACKING_SINCE_KEY, seconds, nx=True))
        return RetentionResult(seeded_tracking=seeded)
    try:
        tracking_since = int(tracking_raw)
    except ValueError as exc:
        raise ValueError("Invalid cache observation timestamp") from exc
    if not 0 < tracking_since <= seconds:
        raise ValueError("Invalid cache observation timestamp")
    if seconds - tracking_since < RETENTION_SECONDS or not tracking_reliable():
        return RetentionResult()
    cutoff = datetime.fromtimestamp(seconds, timezone.utc) - timedelta(seconds=RETENTION_SECONDS)
    counts = RetentionResult()
    for scope in scopes:
        if not tracking_reliable():
            break
        try:
            for rows, bodies, orphans in _prune_scope(client, scope, tracking_raw, cutoff, batch_size, tracking_reliable):
                counts.removed_rows += rows
                counts.removed_bodies += bodies
                counts.removed_orphans += orphans
        except (redis.RedisError, ValueError):
            counts.skipped_scopes += 1
    return counts
