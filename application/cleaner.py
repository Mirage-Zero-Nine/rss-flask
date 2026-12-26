"""Preview or apply one 30-day RSS cache retention sweep."""

from argparse import ArgumentParser
from datetime import datetime, timedelta, timezone
import logging
import os

import redis

from application.feed_publication import FeedGroup, feed_groups, publish_documents
from utils.cache_retention import (
    PublicationRetentionPlan,
    delete_expired_bodies,
    plan_publication_retention,
)
from utils.cache_store import worker_redis_client
from utils.logging_config import configure_logging
from utils.retention_keys import RETENTION_SECONDS
from utils.worker_lease import scope_lease


def _report(group: FeedGroup, plan: PublicationRetentionPlan, *, apply: bool, removed: int = 0) -> None:
    logging.info(
        "Retention scope=%s mode=%s eligible_rows=%d eligible_bodies=%d removed_bodies=%d remaining=%s",
        group.scope.prefix, "apply" if apply else "dry-run", plan.removed_rows, plan.removed_bodies, removed,
        {feed.definition.path: len(plan.remaining_items[feed.index]) for feed in group.feeds},
    )


def clean(client: redis.Redis, *, apply: bool = False) -> bool:
    cutoff = datetime.fromtimestamp(client.time()[0], timezone.utc) - timedelta(seconds=RETENTION_SECONDS)
    logging.info("Retention mode=%s cutoff=%s", "apply" if apply else "dry-run", cutoff.isoformat())
    success = True
    for group in feed_groups():
        try:
            if not apply:
                _report(group, plan_publication_retention(client, group.scope, cutoff), apply=False)
                continue
            with scope_lease(client, group.scope.prefix) as lease:
                if lease is None:
                    logging.warning("Retention scope=%s result=busy", group.scope.prefix)
                    success = False
                    continue
                plan = plan_publication_retention(client, group.scope, cutoff)
                if plan.updates or client.exists(group.pending_key):
                    publish_documents(client, group, lease, expected=plan.index_values, updates=plan.updates)
                removed = delete_expired_bodies(
                    client, group.scope, cutoff, plan.eligible_bodies, guard=lease.watch,
                )
                _report(group, plan, apply=True, removed=removed)
        except (redis.RedisError, ValueError) as exc:
            logging.warning("Retention scope=%s result=skipped error=%s", group.scope.prefix, exc)
            success = False
    return success


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Apply the retention plan")
    mode.add_argument("--scheduled", action="store_true", help="Apply only if enabled in the worker environment")
    args = parser.parse_args()
    enabled = os.getenv("RSS_CACHE_RETENTION_ENABLED") == "1"
    if args.apply and not enabled:
        parser.error("--apply requires RSS_CACHE_RETENTION_ENABLED=1")
    configure_logging()
    try:
        return 0 if clean(worker_redis_client(), apply=args.apply or (args.scheduled and enabled)) else 1
    except redis.RedisError:
        logging.exception("Cleaner could not start")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
