import json

import pytest
from bs4 import BeautifulSoup

from router.reuters.reuters_router import ReutersRouter


@pytest.mark.parametrize(("url", "expected"), [
    ("https://www.yahoo.com/news/world/articles/story.html?source=stream", "world"),
    ("https://www.yahoo.com/news/business/articles/story.html", "business"),
    ("https://finance.yahoo.com/news/story.html", "business"),
    ("https://finance.yahoo.com/markets/stocks/articles/story.html", "business"),
    ("https://finance.yahoo.com/quote/TICKER", None),
    ("https://www.yahoo.com/news/videos/story.html", None),
    ("https://www.yahoo.com/news/science/articles/story.html", None),
    ("https://www.yahoo.com/news/world/articles/", None),
    ("https://finance.yahoo.com.invalid/news/story.html", None),
    ("https://example.org/?next=https://www.yahoo.com/news/world/articles/story.html", None),
    ("https://[broken", None),
    ("", None),
])
def test_category_without_topic_uses_known_yahoo_paths(url, expected):
    assert ReutersRouter._yahoo_category("elm:hdln;subsec:publisher-brand", url) == expected


def test_publisher_topics_take_precedence_and_dated_links_are_deduplicated():
    router = ReutersRouter(
        router_path="/reuters", feed_title="Reuters", original_link="https://www.reuters.com/",
        articles_link="https://www.reuters.com/", description="Reuters", language="en-us",
    )
    world = "https://www.yahoo.com/news/world/articles/story.html"
    finance = "https://finance.yahoo.com/news/markets.html"
    timestamp = "2026-12-30T21:00:00Z"
    data = json.dumps({"hasPart": [{"url": world, "datePublished": timestamp}]})
    headline = "elm:hdln;subsec:publisher-brand"
    soup = BeautifulSoup(f"""
        <script type="application/ld+json">{data}</script>
        <div id="strm">
            <a data-ylk="{headline}" href="{world}">World story</a>
            <a data-ylk="{headline}" href="{world}">WORLD STORY</a>
            <a data-ylk="{headline}" href="{finance}">Markets</a>
            <a data-ylk="{headline};cnt_tpc:World" href="{finance}">Explicit topic</a>
            <a data-ylk="{headline};cnt_tpc:Sports" href="{world}">Sports</a>
            <a data-ylk="elm:hdln" href="{world}">Other publisher</a>
        </div>
    """, "html.parser")
    stories = router._parse_yahoo_articles(soup, "world", [])
    assert [item.title for item in stories] == ["World story", "Explicit topic"]
    assert stories[0].created_time == timestamp
    assert stories[0].guid == stories[0].link == world
    assert [item.title for item in router._parse_yahoo_articles(soup, "business", [])] == ["Markets"]
