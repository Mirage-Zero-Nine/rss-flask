from datetime import datetime, timezone

from router.reuters import reuters_router as reuters_module
from router.reuters.reuters_router import ReutersRouter
from utils.feed_item_object import FeedItem, Metadata


def build_router():
    return ReutersRouter(
        router_path="/reuters",
        feed_title="Reuters",
        original_link="https://www.reuters.com/",
        articles_link="https://www.reuters.com/",
        description="Reuters",
        language="en-us",
    )


def metadata(title="Story", link="https://example.test/story", cache_key="story-key"):
    return Metadata(
        title=title,
        link=link,
        guid=link,
        created_time=datetime(2026, 12, 23, tzinfo=timezone.utc),
        cache_key=cache_key,
    )


def patch_common_cache(monkeypatch, *, existing_metadata=None, cached_payload=None):
    writes = {"metadata": [], "last_build": []}
    monkeypatch.setattr(reuters_module, "read_metadata_list", lambda key: existing_metadata)
    monkeypatch.setattr(reuters_module, "read_last_build_time", lambda key: None)
    monkeypatch.setattr(reuters_module, "read_feed_item_from_cache", lambda key: cached_payload)
    monkeypatch.setattr(reuters_module, "acquire_cache_lock", lambda *args, **kwargs: "token")
    monkeypatch.setattr(reuters_module, "release_cache_lock", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        reuters_module,
        "replace_metadata_list",
        lambda key, value: writes["metadata"].append((key, value)) or True,
    )
    monkeypatch.setattr(
        reuters_module,
        "write_last_build_time",
        lambda key, value: writes["last_build"].append((key, value)),
    )
    return writes


def test_reuters_usable_body_that_fails_to_persist_does_not_publish(monkeypatch):
    article = metadata()
    entry = FeedItem(title=article.title, link=article.link, description="body")
    entry.persist_to_cache = lambda *args, **kwargs: False
    writes = patch_common_cache(monkeypatch, existing_metadata=[])
    router = build_router()
    monkeypatch.setattr(router, "_get_articles_list", lambda **kwargs: [article])
    monkeypatch.setattr(router, "_build_reuters_article_entry", lambda value: entry)

    assert router.refresh_cache(parameter={"category": "world"}, force=True) is False
    assert writes["metadata"] == []
    assert writes["last_build"] == []


def test_yahoo_empty_new_slot_does_not_append_metadata(monkeypatch):
    article = metadata()
    writes = patch_common_cache(monkeypatch, existing_metadata=[])
    router = build_router()
    monkeypatch.setattr(router, "_fetch_yahoo_page", lambda url: object())
    monkeypatch.setattr(router, "_parse_yahoo_articles", lambda soup, category, existing: [article])
    monkeypatch.setattr(router, "_build_yahoo_article_entry", lambda value: None)

    router.refresh_from_yahoo()

    assert writes["metadata"] == []


def test_yahoo_existing_body_is_kept_and_metadata_refresh_continues(monkeypatch):
    article = metadata()
    existing = [{
        "title": article.title,
        "link": article.link,
        "guid": article.guid,
        "created_time": article.created_time.isoformat(),
        "cache_key": article.cache_key,
    }]
    old_payload = {"title": article.title, "link": article.link, "description": "old body"}
    writes = patch_common_cache(monkeypatch, existing_metadata=existing, cached_payload=old_payload)
    router = build_router()
    monkeypatch.setattr(router, "_fetch_yahoo_page", lambda url: object())
    monkeypatch.setattr(router, "_parse_yahoo_articles", lambda soup, category, existing: [article])

    def unexpected_fetch(value):
        raise AssertionError("cached article fetched again")

    monkeypatch.setattr(router, "_build_yahoo_article_entry", unexpected_fetch)

    assert router.refresh_from_yahoo() is True
    assert len(writes["metadata"]) == 2
    for _, published in writes["metadata"]:
        assert [item.cache_key for item in published] == [article.cache_key]


def test_yahoo_rechecks_body_after_download_under_lock(monkeypatch):
    article = metadata()
    router = build_router()
    writes = patch_common_cache(monkeypatch, existing_metadata=[])
    monkeypatch.setattr(router, "_fetch_yahoo_page", lambda url: object())
    monkeypatch.setattr(router, "_parse_yahoo_articles",
                        lambda soup, category, existing: [article] if category == "world" else [])
    reads = iter([None, {"description": "Reuters body added during download"}])
    monkeypatch.setattr(reuters_module, "read_feed_item_from_cache", lambda key: next(reads))
    replacement = FeedItem(title=article.title, link=article.link, description="Yahoo body")
    monkeypatch.setattr(router, "_build_yahoo_article_entry", lambda value: replacement)

    def unexpected_write(*args, **kwargs):
        raise AssertionError("concurrent Reuters body overwritten")

    monkeypatch.setattr(replacement, "persist_to_cache", unexpected_write)
    assert router.refresh_from_yahoo() is True
    assert len(writes["metadata"]) == 1
