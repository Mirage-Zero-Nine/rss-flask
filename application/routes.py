"""HTTP routes for the read-only RSS gateway."""

from functools import partial
from xml.sax.saxutils import escape

import redis
from flask import Response, abort, request

from application.feed_catalog import FEED_BY_PATH
from application.gateway_cache import read_snapshot, redis_is_ready

def _empty_rss(path: str) -> bytes:
    link = escape(f"{request.url_root.rstrip('/')}{path}")
    return (f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<rss version="2.0"><channel><title>RSS feed {path}</title>'
            f'<link>{link}</link><description>No entries available</description>'
            f'</channel></rss>').encode("utf-8")


def _feed_response(path: str) -> Response:
    try:
        snapshot = read_snapshot(path)
    except redis.RedisError:
        return Response(status=503)
    return Response(snapshot if snapshot is not None else _empty_rss(path),
                    content_type="application/rss+xml; charset=utf-8")


def register_routes(app):
    @app.route("/health/live")
    def health_live():
        return {"status": "live"}

    @app.route("/health/ready")
    def health_ready():
        if redis_is_ready():
            return {"status": "ready"}
        return {"status": "unavailable"}, 503

    @app.route("/")
    def hello_world():
        return "Hello there."

    for path in FEED_BY_PATH:
        if path.startswith("/openai-news/"):
            continue
        endpoint = f"feed_{path.strip('/').replace('/', '_').replace('-', '_')}"
        app.add_url_rule(path, endpoint=endpoint, view_func=partial(_feed_response, path))

    # OpenAI categories historically accept case variants (the value is
    # normalized before router validation).  Keep that compatibility while
    # resolving only the nine catalogued categories.
    def openai_category(category: str):
        path = f"/openai-news/{category.lower()}"
        if path not in FEED_BY_PATH:
            abort(404)
        return _feed_response(path)

    app.add_url_rule("/openai-news/<category>", "openai_category",
                     openai_category)
