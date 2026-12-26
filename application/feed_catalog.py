"""The public feed variants served by the read-only gateway."""

from dataclasses import dataclass


@dataclass(frozen=True)
class FeedDefinition:
    path: str
    router_name: str
    parameter: dict[str, str] | None = None


def snapshot_key(path: str) -> str:
    canonical = path if path.startswith("/") else f"/{path}"
    return f"rss_flask:feed_xml:v1:{canonical[1:]}"


FEEDS = (
    FeedDefinition("/cnbeta", "cnbeta"), FeedDefinition("/dayone", "day_one_blog"),
    FeedDefinition("/earthquake", "usgs_earthquake_report"), FeedDefinition("/embassy", "chinese_embassy_news"),
    FeedDefinition("/jandan", "jandan_news"), FeedDefinition("/meta/blog", "meta_tech_blog"),
    FeedDefinition("/reuters/world", "reuters_news", {"category": "world"}),
    FeedDefinition("/reuters/business", "reuters_news", {"category": "business"}),
    FeedDefinition("/sar", "sony_alpha_rumors"), FeedDefinition("/wsdot/news", "wsdot_news"),
    FeedDefinition("/zaobao/realtime", "zaobao_realtime"),
    FeedDefinition("/zaobao/realtime/china", "zaobao_realtime", {"region": "china"}),
    FeedDefinition("/zaobao/realtime/world", "zaobao_realtime", {"region": "world"}),
    FeedDefinition("/openai-news/all", "openai_news", {"category": "all"}),
    FeedDefinition("/openai-news/company", "openai_news", {"category": "company"}),
    FeedDefinition("/openai-news/research", "openai_news", {"category": "research"}),
    FeedDefinition("/openai-news/product", "openai_news", {"category": "product"}),
    FeedDefinition("/openai-news/safety", "openai_news", {"category": "safety"}),
    FeedDefinition("/openai-news/engineering", "openai_news", {"category": "engineering"}),
    FeedDefinition("/openai-news/security", "openai_news", {"category": "security"}),
    FeedDefinition("/openai-news/global-affairs", "openai_news", {"category": "global-affairs"}),
    FeedDefinition("/openai-news/ai-adoption", "openai_news", {"category": "ai-adoption"}),
    FeedDefinition("/apple/developer", "apple_developer_news"), FeedDefinition("/apple/newsroom", "apple_newsroom"),
)

FEED_BY_PATH = {feed.path: feed for feed in FEEDS}
