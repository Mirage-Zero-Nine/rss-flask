"""Run one scheduled pass over the due RSS sources."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import logging
import os

import redis

from application.feed_publication import FeedGroup, feed_groups, publish_documents
from application.scheduler_jobs import CrawlJob, build_scheduler_jobs
from utils.cache_retention import plan_publication_retention
from utils.cache_store import worker_redis_client
from utils.config import load_config
from utils.logging_config import configure_logging
from utils.retention_keys import RETENTION_SECONDS
from utils.router_constants import refresh_period_in_minutes
from utils.worker_lease import ScopeLease, scope_lease


def refresh_interval() -> int:
    configured = os.getenv("RSS_SCHEDULER_REFRESH_PERIOD_MINUTES") or load_config().get(
        "scheduler_refresh_period_in_minutes", refresh_period_in_minutes
    )
    try:
        minutes = int(configured)
        if minutes > 0:
            return minutes
    except (TypeError, ValueError):
        pass
    logging.warning("Invalid crawler interval; using %d minutes", refresh_period_in_minutes)
    return refresh_period_in_minutes


def _published_view(
    client: redis.Redis,
    group: FeedGroup,
    lease: ScopeLease,
    now: int,
    retention_enabled: bool,
) -> int:
    if retention_enabled:
        cutoff = datetime.fromtimestamp(now, timezone.utc) - timedelta(seconds=RETENTION_SECONDS)
        plan = plan_publication_retention(client, group.scope, cutoff, scan_orphans=False)
        return publish_documents(client, group, lease, expected=plan.index_values, updates=plan.updates)
    return publish_documents(client, group, lease)


def _run_job(
    client: redis.Redis,
    group: FeedGroup,
    job: CrawlJob,
    lease: ScopeLease,
    now: int,
    interval_minutes: int,
) -> bool:
    interval = (2 if job.yahoo else interval_minutes) * 60
    slot = f"{interval}:{now // interval}"
    state_key = f"rss_flask:worker:crawl:{job.name}"
    prior = json.loads(client.get(state_key) or "{}")
    if prior.get("slot") == slot or not job.due():
        logging.info("Crawler source=%s result=not_due", job.name)
        return True

    lease.set(group.pending_key, "1")
    state = {**prior, "slot": slot, "last_attempt": now, "outcome": "started"}
    lease.set(state_key, json.dumps(state))
    try:
        published = job.refresh()
    except redis.RedisError:
        raise
    except Exception:
        logging.exception("Crawler source=%s result=failed", job.name)
        lease.set(state_key, json.dumps({**state, "outcome": "failed"}))
        return False
    if published:
        state["last_success"] = now
    state["outcome"] = "refreshed" if published else "no_refresh"
    lease.set(state_key, json.dumps(state))
    logging.info("Crawler source=%s result=%s", job.name, state["outcome"])
    return True


def _run_group(
    client: redis.Redis,
    group: FeedGroup,
    jobs: tuple[CrawlJob, ...],
    interval_minutes: int,
    seed_only: bool,
    retention_enabled: bool,
) -> bool:
    try:
        with scope_lease(client, group.scope.prefix) as lease:
            if lease is None:
                logging.info("Crawler scope=%s result=busy", group.scope.prefix)
                return True
            now = int(client.time()[0])
            pending = bool(client.exists(group.pending_key))
            if seed_only:
                count = _published_view(client, group, lease, now, retention_enabled)
                logging.info("Crawler scope=%s seeded=%d", group.scope.prefix, count)
                return True
            success = True
            for job in jobs:
                success = _run_job(client, group, job, lease, now, interval_minutes) and success
            missing = any(
                not client.exists(feed.key) and client.exists(feed.index) for feed in group.feeds
            )
            if lease.changed or missing or pending:
                count = _published_view(client, group, lease, now, retention_enabled)
                logging.info("Crawler scope=%s refreshed_feeds=%d", group.scope.prefix, count)
            elif client.exists(group.pending_key):
                with client.pipeline() as pipe:
                    lease.watch(pipe)
                    pipe.multi()
                    pipe.delete(group.pending_key)
                    pipe.execute()
            return success
    except (ValueError, redis.RedisError):
        logging.exception("Crawler scope=%s result=failed", group.scope.prefix)
        return False


def crawl(client: redis.Redis, *, lane: str, seed_only: bool = False) -> bool:
    interval = refresh_interval()
    retention_enabled = os.getenv("RSS_CACHE_RETENTION_ENABLED") == "1"
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = []
        for group in feed_groups():
            jobs = tuple(
                job for job in build_scheduler_jobs(group)
                if lane == "all" or job.yahoo == (lane == "yahoo")
            )
            if jobs:
                tasks.append(pool.submit(_run_group, client, group, jobs, interval, seed_only, retention_enabled))
        return all([task.result() for task in tasks])


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--lane", choices=("main", "yahoo", "all"), default="main")
    parser.add_argument("--seed-only", action="store_true", help="Publish existing cache without fetching upstream")
    args = parser.parse_args()
    configure_logging()
    try:
        return 0 if crawl(worker_redis_client(), lane=args.lane, seed_only=args.seed_only) else 1
    except redis.RedisError:
        logging.exception("Crawler could not start")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
