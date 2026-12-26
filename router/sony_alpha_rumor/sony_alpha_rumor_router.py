import logging
from bisect import bisect_right
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag
from router.router_for_rss_feed import RouterForRssFeed
from router.sony_alpha_rumor.sony_alpha_rumor_router_constants import sar_time_convert_pattern, sar_name
from utils.cache_store import has_article_body, read_feed_items_from_cache
from utils.feed_item_object import FeedItem, Metadata, convert_router_path_to_cache_prefix
from utils.get_link_content import get_link_content_with_bs_no_params
from utils.time_converter import convert_time_with_pattern
from utils.worker_lease import current_lease


class SonyAlphaRumorsRouter(RouterForRssFeed):

    _historical_repair_limit = 4
    _historical_repair_cursor = 0

    @staticmethod
    def _is_repairable_link(link: Any) -> bool:
        if not isinstance(link, str) or not link.startswith("https://"):
            return False
        try:
            parsed = urlsplit(link)
            return (
                parsed.hostname in {"www.sonyalpharumors.com", "sonyalpharumors.com"}
                and parsed.username is None and parsed.password is None
                and parsed.port in {None, 443}
                and parsed.path not in {"", "/"} and not parsed.path.startswith("/feed")
            )
        except ValueError:
            return False

    @staticmethod
    def _article_body(soup: BeautifulSoup) -> Tag | None:
        """Return the body from the current or legacy theme."""
        selectors = (
            "article.article.cols__main > div.entry.article__body",
            ".single-blog-content.single-content.entry",
        )
        unwanted = (
            ".addtoany_share_save_container, .addtoany_content, .sharedaddy, "
            ".sharethis-wrapper, .post-share, .entry-footer, .related, "
            ".related-posts, .related-post, .wp-polls, .wp-polls-loading, "
            "aside, script, style"
        )
        for selector in selectors:
            body = soup.select_one(selector)
            if body is None or {"related", "related-posts", "related-post"}.intersection(body.get_attribute_list("class")):
                continue
            for tag in body.select(unwanted):
                if tag.name is not None:
                    tag.decompose()
            if body.get_text(" ", strip=True) or body.select_one("img[src], video[src], video source[src], iframe[src]"):
                return body
        return None

    def _repair_cached_articles(self, cached_metadata: list[dict[str, Any]], incoming_keys: set[str]) -> None:
        """Bounded scheduler-only recovery for old SAR rows absent from the feed."""
        prefix = convert_router_path_to_cache_prefix(self.router_path) + ":"
        rows_by_key = {}
        for row in cached_metadata:
            key = row.get("cache_key") or row.get("json_name")
            if (isinstance(key, str) and key.startswith(prefix) and key not in incoming_keys
                    and self._is_repairable_link(row.get("link"))):
                rows_by_key.setdefault(key, row)
        if not rows_by_key:
            return
        keys = sorted(rows_by_key)
        payloads = read_feed_items_from_cache(keys)
        if payloads is None:
            return
        candidates = [
            (key, rows_by_key[key]) for key, payload in zip(keys, payloads, strict=True)
            if payload is None or not has_article_body(payload.get("description"))
        ]
        if not candidates:
            return
        lease = current_lease()
        cursor_key = f"rss_flask:worker:repair_cursor:{self.router_path}"
        if lease is None:
            start = self._historical_repair_cursor % len(candidates)
        else:
            previous = lease.client.get(cursor_key) or ""
            start = bisect_right(candidates, previous) % len(candidates)
        selected = (candidates[start:] + candidates[:start])[:self._historical_repair_limit]
        if lease is None:
            self._historical_repair_cursor = (start + len(selected)) % len(candidates)
        else:
            lease.set(cursor_key, selected[-1])

        for key, row in selected:
            metadata = Metadata(
                title=str(row.get("title") or ""),
                link=row["link"],
                author=row.get("author"),
                guid=str(row.get("guid") or row["link"]),
                created_time=row.get("created_time"),
                cache_key=key,
            )
            entry = FeedItem(title=metadata.title, link=metadata.link, guid=metadata.guid)
            try:
                self._get_article_content(metadata, entry)
            except Exception:
                logging.exception("Router %s historical SAR repair failed key=%s", self.router_path, key)

    def _get_article_content(self, article_metadata: Metadata, entry: FeedItem) -> None:
        logging.info("Router %s fetching Sony Alpha article content link=%s", self.router_path, article_metadata.link)
        soup = get_link_content_with_bs_no_params(article_metadata.link)
        body = self._article_body(soup) if soup is not None else None
        if body is None:
            logging.warning("Router %s could not find a nonempty article body for %s", self.router_path, article_metadata.link)
            return

        published = article_metadata.created_time
        if isinstance(published, str):
            try:
                published = convert_time_with_pattern(published, sar_time_convert_pattern)
            except ValueError:
                pass  # Older metadata can already be ISO formatted.
        entry.created_time = published
        entry.author = sar_name
        entry.description = body
        entry.persist_to_cache(self.router_path, cache_key_override=article_metadata.cache_key or None)
