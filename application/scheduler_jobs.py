from router.base_router import BaseRouter, RouterParameter
from utils.cache_retention import RetentionScope
from utils.feed_item_object import convert_router_path_to_cache_prefix

from application.router_dependencies import (
    apple_developer_news,
    apple_newsroom,
    apple_news_router_path,
    apple_newsroom_router_path,
    china_embassy_news_filter,
    chinese_embassy_news,
    cnbeta,
    cnbeta_router_path,
    day_one_blog,
    day_one_blog_router_path,
    earthquake_router_path,
    embassy_router_path,
    jandan_news,
    jandan_router_path,
    meta_blog_prefix,
    meta_engineering_blog_router_path,
    meta_tech_blog,
    openai_news,
    openai_news_router_path_prefix,
    reuters_news,
    reuters_news_router_path,
    sar_router_path,
    sony_alpha_rumors,
    usgs_earthquake_report,
    wsdot_news,
    wsdot_news_router_path,
    zaobao_router_path_prefix,
    zaobao_realtime,
    zaobao_region_parameter,
    title_filter,
)


def build_scheduler_jobs():
    return [
        {
            "name": cnbeta_router_path,
            "warmup": lambda: cnbeta.warm_cache(),
            "refresh": lambda: cnbeta.refresh_cache(),
        },
        {
            "name": day_one_blog_router_path,
            "warmup": lambda: day_one_blog.warm_cache(),
            "refresh": lambda: day_one_blog.refresh_cache(),
        },
        {
            "name": earthquake_router_path,
            "warmup": lambda: usgs_earthquake_report.warm_cache(),
            "refresh": lambda: usgs_earthquake_report.refresh_cache(),
        },
        {
            "name": embassy_router_path,
            "warmup": lambda: chinese_embassy_news.warm_cache(link_filter=china_embassy_news_filter),
            "refresh": lambda: chinese_embassy_news.refresh_cache(link_filter=china_embassy_news_filter),
        },
        {
            "name": jandan_router_path,
            "warmup": lambda: jandan_news.warm_cache(),
            "refresh": lambda: jandan_news.refresh_cache(),
        },
        {
            "name": meta_engineering_blog_router_path,
            "warmup": lambda: meta_tech_blog.warm_cache(link_filter=meta_blog_prefix),
            "refresh": lambda: meta_tech_blog.refresh_cache(link_filter=meta_blog_prefix),
        },
        {
            "name": sar_router_path,
            "warmup": lambda: sony_alpha_rumors.warm_cache(),
            "refresh": lambda: sony_alpha_rumors.refresh_cache(),
        },
        {
            "name": wsdot_news_router_path,
            "warmup": lambda: wsdot_news.warm_cache(),
            "refresh": lambda: wsdot_news.refresh_cache(),
        },
        {
            "name": zaobao_router_path_prefix,
            "warmup": lambda: zaobao_realtime.warm_cache(parameter=None, title_filter=title_filter),
            "refresh": lambda: zaobao_realtime.refresh_cache(parameter=None, title_filter=title_filter),
        },
        {
            "name": zaobao_router_path_prefix + "/china",
            "warmup": lambda: zaobao_realtime.warm_cache(parameter={"region": "china"}, title_filter=title_filter),
            "refresh": lambda: zaobao_realtime.refresh_cache(parameter={"region": "china"}, title_filter=title_filter),
        },
        {
            "name": zaobao_router_path_prefix + "/world",
            "warmup": lambda: zaobao_realtime.warm_cache(parameter={"region": "world"}, title_filter=title_filter),
            "refresh": lambda: zaobao_realtime.refresh_cache(parameter={"region": "world"}, title_filter=title_filter),
        },
        {
            "name": reuters_news_router_path + "/yahoo-source",
            "warmup": lambda: reuters_news.refresh_from_yahoo(),
            "refresh": lambda: reuters_news.refresh_from_yahoo(),
            "interval_minutes": 2,
        },
        {
            "name": reuters_news_router_path + "/world",
            "warmup": lambda: reuters_news.warm_cache(parameter={"category": "world"}),
            "refresh": lambda: reuters_news.refresh_cache(parameter={"category": "world"}),
        },
        {
            "name": reuters_news_router_path + "/business",
            "warmup": lambda: reuters_news.warm_cache(parameter={"category": "business"}),
            "refresh": lambda: reuters_news.refresh_cache(parameter={"category": "business"}),
        },
        {
            "name": openai_news_router_path_prefix,
            "warmup": lambda: openai_news.warm_all_categories(),
            "refresh": lambda: openai_news.refresh_all_categories(),
        },
        {
            "name": apple_news_router_path,
            "warmup": lambda: apple_developer_news.warm_cache(),
            "refresh": lambda: apple_developer_news.refresh_cache(),
        },
        {
            "name": apple_newsroom_router_path,
            "warmup": lambda: apple_newsroom.warm_cache(),
            "refresh": lambda: apple_newsroom.refresh_cache(),
        },
    ]


def build_retention_scopes() -> tuple[RetentionScope, ...]:
    """Use the active router keys, including every variant that can share a body."""
    single_feeds = (
        apple_developer_news, apple_newsroom, chinese_embassy_news, cnbeta,
        day_one_blog, jandan_news, meta_tech_blog, sony_alpha_rumors,
        usgs_earthquake_report, wsdot_news,
    )

    def scope(
        router: BaseRouter,
        parameters: tuple[RouterParameter | None, ...],
        lock_keys: tuple[str, ...] = (),
    ) -> RetentionScope:
        return RetentionScope(
            prefix=convert_router_path_to_cache_prefix(router.router_path),
            indexes=tuple(router.cache_index_key(parameter) for parameter in parameters),
            lock_keys=lock_keys,
        )

    return (
        *(scope(router, (None,)) for router in single_feeds),
        scope(
            zaobao_realtime,
            (None, *({"region": region} for region in sorted(zaobao_region_parameter))),
        ),
        scope(
            reuters_news,
            tuple({"category": category} for category in sorted(reuters_news.combined_categories)),
            reuters_news.metadata_lock_keys(),
        ),
        scope(
            openai_news,
            tuple({"category": category} for category in sorted(openai_news.VALID_CATEGORIES)),
        ),
    )
