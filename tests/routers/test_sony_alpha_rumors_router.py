from bs4 import BeautifulSoup

from router.sony_alpha_rumor.sony_alpha_rumor_router import SonyAlphaRumorsRouter
from utils.feed_item_object import FeedItem, Metadata
from utils.router_constants import html_parser


def build_router():
    return SonyAlphaRumorsRouter(
        router_path="/sar", feed_title="Sony Alpha Rumors",
        original_link="https://www.sonyalpharumors.com",
        articles_link="https://www.sonyalpharumors.com/feed/rss",
        description="Sony Digital Camera News", language="en-us",
    )


def test_current_body_selector_keeps_media_and_removes_sharing():
    soup = BeautifulSoup(
        """
        <article class="article cols__main">
          <div class="entry article__body">
            <p>Current article body.</p><figure><img src="/camera.jpg"></figure>
            <div class="addtoany_content">Share this</div>
            <div class="related-posts"><a>Related card</a></div>
          </div>
        </article>
        """, html_parser)

    body = build_router()._article_body(soup)

    assert body is not None
    assert "Current article body." in body.get_text(" ", strip=True)
    assert body.select_one("img[src='/camera.jpg']") is not None
    assert "Share this" not in str(body)
    assert "Related card" not in str(body)


def test_legacy_selector_is_compatible_and_rejects_empty_wrapper():
    soup = BeautifulSoup(
        """
        <div class="single-blog-content single-content entry">
          <p>Legacy body.</p><img src="https://cdn.example/camera.jpg">
          <div class="sharedaddy">Share</div>
        </div>
        <div class="single-blog-content single-content entry related-posts">
          <a>Related card</a>
        </div>
        """, html_parser)

    body = build_router()._article_body(soup)

    assert body is not None
    assert "Legacy body." in body.get_text(" ", strip=True)
    assert body.select_one("img") is not None
    assert "Share" not in str(body)
    assert "Related card" not in str(body)

    empty = BeautifulSoup(
        '<div class="single-blog-content single-content entry"><figure></figure></div>',
        html_parser,
    )
    assert build_router()._article_body(empty) is None


def test_article_content_repairs_under_legacy_metadata_key(monkeypatch):
    router = build_router()
    page = BeautifulSoup(
        '<div class="single-blog-content single-content entry"><p>Recovered body.</p></div>',
        html_parser,
    )
    monkeypatch.setattr(
        "router.sony_alpha_rumor.sony_alpha_rumor_router.get_link_content_with_bs_no_params",
        lambda link: page,
    )
    writes = []
    monkeypatch.setattr(
        FeedItem, "persist_to_cache",
        lambda self, path, cache_key_override=None: writes.append((path, cache_key_override, self)),
    )
    metadata = Metadata(
        title="Old", link="https://www.sonyalpharumors.com/old-post/",
        guid="old", created_time="not-a-date", cache_key="legacy-key",
    )

    entry = FeedItem(title=metadata.title, link=metadata.link)
    router._get_article_content(metadata, entry)

    assert "Recovered body." in str(entry.description)
    assert writes and writes[0][0:2] == ("/sar", "legacy-key")
    assert metadata.created_time == "not-a-date"


def test_historical_repair_is_bounded_rotating_and_skips_current(monkeypatch):
    router = build_router()
    rows = [
        {"cache_key": f"router_cache:sar:key-{i}", "title": f"Old {i}",
         "link": f"https://www.sonyalpharumors.com/old-{i}/", "guid": f"old-{i}"}
        for i in range(6)
    ]
    rows += [{"cache_key": "router_cache:sar:external", "link": "https://example.com/no"}]
    reads = {
        "router_cache:sar:key-0": {"description": "already present"},
        "router_cache:sar:key-1": {"description": ""},
    }
    monkeypatch.setattr(
        "router.sony_alpha_rumor.sony_alpha_rumor_router.read_feed_items_from_cache",
        lambda keys: [reads.get(key) for key in keys],
    )
    calls = []

    def repair(metadata, entry):
        calls.append(metadata.cache_key)

    monkeypatch.setattr(router, "_get_article_content", repair)
    router._repair_cached_articles(rows, {"router_cache:sar:key-2"})
    router._repair_cached_articles(rows, {"router_cache:sar:key-2"})

    assert len(calls) == 8
    assert all(key not in {"router_cache:sar:key-0", "router_cache:sar:key-2", "router_cache:sar:external"} for key in calls)
    assert len(set(calls[:4])) == 4
    assert len(set(calls[4:])) == 4
