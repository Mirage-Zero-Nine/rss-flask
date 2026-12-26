import datetime as dt
import logging
from collections.abc import Callable
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

from flask import Response, has_request_context, request

from utils.cache_store import (
    FeedItemPayload,
    FeedRenderVersion,
    has_article_body,
    metadata_list_key,
    note_access_tracking_gap,
    read_feed_item_from_cache,
    read_feed_items_from_cache,
    read_feed_render_version,
    read_last_build_time,
    read_metadata_list,
    record_feed_access,
    write_last_build_time,
    write_metadata_list,
)
from utils.feed_item_object import Metadata, FeedItem, generate_cache_key, convert_router_path_to_cache_prefix
from utils.log_context import reset_current_router, set_current_router
from utils.rendered_feed_cache import RenderedFeed, RenderedFeedCache
from utils.xml_utilities import generate_feed_object_for_new_router


RouterParameter = dict[str, Any]
_rendered_feeds = RenderedFeedCache()


class BaseRouter:
    """
    Represents a feed information object.

    Args:
        router_path (str): The url path to current router that is access by RSS client.
        feed_title (str): The title of the feed.
        original_link (str): The link to the original site (not the link to each post).
        articles_link (str): The link to the page of getting articles (to get a list of articles).
        description (str): A description of the feed.
        language (str): The language used in the feed.
        period (int): The refresh period in milliseconds, default value is 600000 (10 minutes).
    """

    def __init__(
        self,
        router_path: str = "",
        feed_title: str = "",
        original_link: str = "",
        articles_link: str = "",
        description: str = "",
        language: str = "",
        period: int = 600000,
    ) -> None:
        self.router_path = router_path
        self.feed_title = feed_title
        self.original_link = original_link
        self.articles_link = articles_link
        self.description = description
        self.language = language
        self.period = period

    def _get_articles_list(
        self,
        parameter: RouterParameter | None = None,
        link_filter: str | None = None,
        title_filter: str | None = None,
    ) -> list[Metadata]:
        """
        Override this method for each router.
        :return: list of articles
        """
        raise NotImplementedError

    def _get_article(self, article_metadata: Metadata) -> FeedItem:
        """
        Entry point to get content of each article.
        It will try to read if it's stored in Redis first, then do the actual query.
        Do not override this method in child router unless to modify the cache retrieval logic.
        Override _get_article_content instead.
        :param article_metadata: metadata of articles
        :return: entry that contains all the metadata and the content
        """
        cached_entry = self.__load_article_from_cache(article_metadata.cache_key)
        if cached_entry:
            if not has_article_body(cached_entry.description):
                logging.warning(
                    "Router %s cached article has empty description; refetching link=%s cache_key=%s",
                    self.router_path, article_metadata.link, article_metadata.cache_key,
                )
            else:
                logging.debug("Router %s cache hit for article link=%s", self.router_path, article_metadata.link)
                return cached_entry

        logging.debug("Router %s retrieving article content link=%s", self.router_path, article_metadata.link)
        entry = FeedItem(title=article_metadata.title,
                         link=article_metadata.link,
                         guid=article_metadata.link)
        token = set_current_router(self.router_path)
        try:
            self._get_article_content(article_metadata, entry)
        except Exception as exc:
            logging.error("Router %s error during _get_article_content for link=%s: %s", self.router_path, article_metadata.link, exc)
        finally:
            reset_current_router(token)
        return entry

    def _get_article_content(self, article_metadata: Metadata, entry: FeedItem) -> None:
        """
        Actual method to retrieve content
        :param article_metadata: metadata of article
        :param entry: object stores all the metadata and the content
        """
        raise NotImplementedError

    def get_rss_xml_response(
        self,
        parameter: RouterParameter | None = None,
        link_filter: str | None = None,
        title_filter: str | None = None,
    ) -> Response:
        """Serve cached RSS and record the articles included in a client GET."""
        cache_key = self.__generate_cache_key_for_router(parameter)
        article_prefix = convert_router_path_to_cache_prefix(self.router_path)
        is_get = has_request_context() and request.method == "GET"

        def render(version: FeedRenderVersion | None) -> tuple[RenderedFeed, bool]:
            article_list_key = self._build_article_list_cache_key(cache_key)
            metadata = self.__build_metadata_list(read_metadata_list(article_list_key))
            entries = self._build_feed_entries_from_metadata(metadata)
            last_build = version[0] if version is not None else None
            feed = self._generate_response(
                last_build_time=last_build or dt.datetime.now(dt.timezone.utc),
                feed_entries_list=entries,
                parameter=parameter,
            )
            snapshot = RenderedFeed(feed.rss().encode("utf-8"), tuple(entry.cache_key for entry in entries))
            current = (
                bool(entries) and version is not None
                and read_feed_render_version(cache_key, article_prefix) == version
            )
            return snapshot, current

        for _ in range(2):
            version = read_feed_render_version(cache_key, article_prefix)
            if version is None:
                snapshot, _ = render(None)
                if is_get and snapshot.article_keys:
                    note_access_tracking_gap()
                    continue
            else:
                snapshot = _rendered_feeds.get_or_render(cache_key, version, lambda version=version: render(version))
                if is_get and not record_feed_access(article_prefix, version[1], snapshot.article_keys):
                    # Retry if tracking failed or cleanup invalidated the render.
                    continue
            return Response(snapshot.body, content_type="application/rss+xml; charset=utf-8")
        return Response(status=503)

    def cache_index_key(self, parameter: RouterParameter | None = None) -> str:
        """Return the exact Redis feed index key, including its suffix."""
        cache_key = self.__generate_cache_key_for_router(parameter)
        return metadata_list_key(self._build_article_list_cache_key(cache_key))

    def refresh_due(self, parameter: RouterParameter | None = None) -> bool:
        last_build = read_last_build_time(self.__generate_cache_key_for_router(parameter))
        return (
            last_build is None
            or self.__check_if_meet_refresh_time(last_build.timestamp())
            or not self._read_cached_metadata_dicts(parameter)
        )

    def render_cached_rss(
        self,
        rows: list[dict[str, Any]],
        *,
        parameter: RouterParameter | None,
        last_build_time: dt.datetime,
        read_items: Callable[[list[str]], list[FeedItemPayload | None] | None],
    ) -> bytes:
        """Build a complete feed from cached rows and bodies without fetching."""
        entries = self._build_feed_entries_from_metadata(self.__build_metadata_list(rows), read_items)
        return self._generate_response(last_build_time, entries, parameter).rss().encode("utf-8")

    def refresh_cache(
        self,
        parameter: RouterParameter | None = None,
        link_filter: str | None = None,
        title_filter: str | None = None,
        force: bool = False,
    ) -> bool:
        logging.info("Router %s refreshing cache parameter=%s force=%s", self.router_path, parameter, force)
        cache_key = self.__generate_cache_key_for_router(parameter)
        logging.debug("Router %s cache key=%s", self.router_path, cache_key)
        last_build_time = read_last_build_time(cache_key)
        cached_metadata = self._read_cached_metadata_dicts(parameter=parameter)
        if force is False and last_build_time and self.__check_if_meet_refresh_time(datetime.timestamp(last_build_time)) is False and cached_metadata:
            logging.info("Router %s cache still fresh for cache_key=%s, skipping refresh", self.router_path, cache_key)
            return False

        logging.debug("Router %s retrieving article list source=%s cache_key=%s", self.router_path, self.articles_link, cache_key)
        token = set_current_router(self.router_path)
        try:
            article_metadata_list = self._get_articles_list(parameter=parameter,
                                                            link_filter=link_filter,
                                                            title_filter=title_filter)
            logging.info("Router %s fetched %d articles from source", self.router_path, len(article_metadata_list))
        except Exception as exc:
            logging.error("Router %s error during _get_articles_list: %s", self.router_path, exc)
            logging.warning(
                "Router %s refresh aborted after article list fetch error; keeping existing metadata and last-build-time",
                self.router_path,
            )
            return False
        finally:
            reset_current_router(token)

        if not article_metadata_list:
            logging.warning(
                "Router %s refresh returned 0 articles for parameter=%s; keeping cached metadata",
                self.router_path, parameter,
            )
            return False

        for article_metadata in article_metadata_list:
            try:
                self._get_article(article_metadata)
            except Exception as exc:
                logging.exception("Router %s failed to retrieve article content link=%s cache_key=%s: %s",
                                  self.router_path, article_metadata.link, article_metadata.cache_key, exc)

        article_list_key = self._build_article_list_cache_key(cache_key)
        published_count = write_metadata_list(article_list_key, article_metadata_list)
        self._repair_cached_articles(
            cached_metadata or [], {metadata.cache_key for metadata in article_metadata_list},
        )
        if published_count:
            write_last_build_time(cache_key, dt.datetime.now(dt.timezone.utc))
        if published_count < len(article_metadata_list):
            logging.warning(
                "Router %s published %d of %d upstream entries with usable bodies",
                self.router_path, published_count, len(article_metadata_list),
            )
        else:
            logging.info("Router %s published %d entries with usable bodies", self.router_path, published_count)
        return published_count > 0

    def _repair_cached_articles(
        self, cached_metadata: list[dict[str, Any]], incoming_keys: set[str],
    ) -> None:
        """Recover incomplete historical entries in supported source routers."""

    def warm_cache(
        self,
        parameter: RouterParameter | None = None,
        link_filter: str | None = None,
        title_filter: str | None = None,
    ) -> bool:
        last_build_time, article_metadata_list = self._read_cached_article_metadata_list(parameter=parameter)
        if article_metadata_list and last_build_time:
            logging.info("Router %s cache warm-up skipped; Redis already populated for parameter=%s", self.router_path, parameter)
            return False

        if not article_metadata_list:
            logging.warning("Router %s warm-up proceeding; no existing metadata in cache for parameter=%s", self.router_path, parameter)
        logging.info("Router %s cache warm-up started for parameter=%s", self.router_path, parameter)
        return self.refresh_cache(parameter=parameter, link_filter=link_filter, title_filter=title_filter, force=True)

    def _generate_response(
        self,
        last_build_time: dt.datetime,
        feed_entries_list: list[FeedItem],
        parameter: RouterParameter | None,
    ):

        return generate_feed_object_for_new_router(
            title=self.feed_title,
            link=self.original_link,
            description=self.description,
            language=self.language,
            last_build_time=last_build_time,
            feed_item_list=feed_entries_list
        )

    def _read_cached_article_metadata_list(
        self,
        parameter: RouterParameter | None = None,
    ) -> tuple[dt.datetime | None, list[Metadata]]:
        cache_key = self.__generate_cache_key_for_router(parameter)
        article_list_key = self._build_article_list_cache_key(cache_key)
        cached_metadata = read_metadata_list(article_list_key)
        if not cached_metadata:
            logging.debug("Router %s cache miss: no metadata list for key=%s", self.router_path, article_list_key)
        else:
            logging.debug("Router %s cache hit: %d metadata dicts for key=%s", self.router_path, len(cached_metadata), article_list_key)
        last_build_time = read_last_build_time(cache_key)
        article_metadata_list = self.__build_metadata_list(cached_metadata)
        if not article_metadata_list and cached_metadata:
            logging.warning("Router %s __build_metadata_list returned empty list from %d cached dicts for key=%s", self.router_path, len(cached_metadata), article_list_key)
        return last_build_time, article_metadata_list

    def _read_cached_metadata_dicts(self, parameter: RouterParameter | None = None) -> list[dict[str, Any]] | None:
        cache_key = self.__generate_cache_key_for_router(parameter)
        article_list_key = self._build_article_list_cache_key(cache_key)
        return read_metadata_list(article_list_key)

    def _build_article_list_cache_key(self, router_cache_key: str) -> str:
        cache_prefix = convert_router_path_to_cache_prefix(router_cache_key)
        return generate_cache_key(cache_prefix, self.feed_title)

    def _apply_metadata_to_feed_entry(self, article_metadata: Metadata, entry: FeedItem) -> None:
        """Prefer the current feed snapshot over older cached article metadata."""
        if article_metadata.title:
            entry.title = article_metadata.title
        if article_metadata.link:
            entry.link = article_metadata.link
        if article_metadata.author:
            entry.author = article_metadata.author
        if article_metadata.guid:
            entry.guid = article_metadata.guid

        published = article_metadata.created_time
        if isinstance(published, dt.datetime):
            entry.created_time = published
        elif isinstance(published, str):
            parsed_published = self.__parse_created_time(published)
            if parsed_published is not None:
                entry.created_time = parsed_published

    def _build_feed_entries_from_metadata(
        self,
        article_metadata_list: list[Metadata],
        read_items: Callable[[list[str]], list[FeedItemPayload | None] | None] | None = None,
    ) -> list[FeedItem]:
        if not article_metadata_list:
            return []

        keys = [metadata.cache_key for metadata in article_metadata_list]
        payloads = (read_items or read_feed_items_from_cache)(keys)
        if payloads is None:
            return []

        feed_entries_list: list[FeedItem] = []
        missing = empty = 0
        for metadata, payload in zip(article_metadata_list, payloads, strict=True):
            if not payload:
                missing += 1
                continue
            if not has_article_body(payload.get("description")):
                empty += 1
                continue
            entry = self.__build_cached_article(metadata.cache_key, payload)
            self._apply_metadata_to_feed_entry(metadata, entry)
            feed_entries_list.append(entry)

        if missing or empty:
            logging.warning(
                "Router %s rendered %d of %d cached entries: %d missing bodies, %d empty bodies",
                self.router_path, len(feed_entries_list), len(article_metadata_list), missing, empty,
            )
        return feed_entries_list

    def __generate_cache_key_for_router(self, parameter: RouterParameter | None = None) -> str:
        if parameter is None:
            cache_key = self.router_path
        else:
            values = [str(value) for value in parameter.values()]

            # Combine values into a string
            combined_values = "/".join(values)
            cache_key = f"{self.router_path}/{combined_values}"
        return cache_key

    def __check_if_meet_refresh_time(self, last_query_time: float) -> bool:
        logging.debug("Router %s last_query_time_ms=%s cooldown_period_ms=%s", self.router_path, round(last_query_time) * 1000, self.period)

        if round(dt.datetime.now().timestamp() * 1000) - round(last_query_time * 1000) > int(self.period):
            return True

        return False

    def __load_article_from_cache(self, cache_key: str | None) -> FeedItem | None:
        article_data = read_feed_item_from_cache(cache_key)
        if not cache_key or not article_data:
            return None
        return self.__build_cached_article(cache_key, article_data)

    def __build_cached_article(self, cache_key: str, article_data: FeedItemPayload) -> FeedItem:
        entry = FeedItem(
            title=article_data.get("title"),
            link=article_data.get("link"),
            description=article_data.get("description"),
            author=article_data.get("author"),
            guid=article_data.get("guid"),
            created_time=self.__parse_created_time(article_data.get("created_time")),
            with_content=article_data.get("with_content", False)
        )
        entry.cache_key = cache_key
        return entry

    @staticmethod
    def __parse_created_time(value: Any) -> dt.datetime | None:
        if not value:
            return None

        if isinstance(value, datetime):
            return value

        if not isinstance(value, str):
            logging.warning("Unable to parse non-string created_time from cache: %s", value)
            return None

        try:
            return datetime.fromisoformat(value)
        except ValueError:
            try:
                return parsedate_to_datetime(value)
            except (TypeError, ValueError, OverflowError):
                logging.warning("Unable to parse created_time from cache: %s", value)
                return None

    def __build_metadata_list(self, metadata_dicts: list[dict[str, Any]] | None) -> list[Metadata]:
        if not metadata_dicts:
            return []

        metadata_objects: list[Metadata] = []
        for metadata_dict in metadata_dicts:
            required = ["title", "link", "guid"]
            missing = [f for f in required if f not in metadata_dict]
            if missing:
                logging.error("Router %s metadata dict missing required fields %s: %s", self.router_path, missing, metadata_dict)
                continue
            data = dict(metadata_dict)
            if "json_name" in data:
                data.setdefault("cache_key", data.pop("json_name"))
            metadata_objects.append(Metadata(**data))
        return metadata_objects
