"""Redis keys shared by feed access tracking and article cleanup."""

RETENTION_SECONDS = 30 * 86400
TRACKING_SINCE_KEY = "rss_flask:retention:tracking_since"


def access_key(article_prefix: str) -> str:
    return f"rss_flask:retention:served:{article_prefix}"


def generation_key(article_prefix: str) -> str:
    return f"rss_flask:retention:generation:{article_prefix}"
