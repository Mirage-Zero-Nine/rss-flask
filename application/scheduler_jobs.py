"""The source jobs a crawler invocation can run."""

from collections.abc import Callable
from dataclasses import dataclass

from application.feed_publication import FeedBinding, FeedGroup, feed_groups
from application import router_objects
from router.embassy.china_embassy_news_constants import china_embassy_news_filter
from router.meta_blog.meta_tech_blog_router_constants import meta_blog_prefix
from router.zaobao.zaobao_realtime_router_constants import title_filter


@dataclass(frozen=True)
class CrawlJob:
    name: str
    due: Callable[[], bool]
    refresh: Callable[[], bool]
    yahoo: bool = False


def _feed_job(feed: FeedBinding) -> CrawlJob:
    options = {
        "chinese_embassy_news": {"link_filter": china_embassy_news_filter},
        "meta_tech_blog": {"link_filter": meta_blog_prefix},
        "zaobao_realtime": {"title_filter": title_filter},
    }
    parameter = feed.definition.parameter
    return CrawlJob(
        name=feed.definition.path,
        due=lambda: feed.router.refresh_due(parameter),
        refresh=lambda: feed.router.refresh_cache(
            parameter=parameter, force=True, **options.get(feed.definition.router_name, {})
        ),
    )


def build_scheduler_jobs(group: FeedGroup) -> tuple[CrawlJob, ...]:
    router = group.feeds[0].router
    if router is router_objects.openai_news:
        def due_categories() -> list[str]:
            return [
                feed.definition.parameter["category"] for feed in group.feeds
                if feed.definition.parameter and router.refresh_due(feed.definition.parameter)
            ]

        return (CrawlJob(
            name=router.router_path,
            due=lambda: bool(due_categories()),
            refresh=lambda: router_objects.openai_news.refresh_all_categories(due_categories()),
        ),)

    jobs = tuple(_feed_job(feed) for feed in group.feeds)
    if router is router_objects.reuters_news:
        return (CrawlJob(
            name=f"{router.router_path}/yahoo-source",
            due=lambda: True,
            refresh=router_objects.reuters_news.refresh_from_yahoo,
            yahoo=True,
        ), *jobs)
    return jobs
