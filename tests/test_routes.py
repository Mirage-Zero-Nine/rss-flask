import redis

from application.feed_catalog import FEEDS
from application.factory import create_app
import application.gateway_cache as gateway_cache


class FakeRedis:
    def __init__(self, value=None):
        self.value = value
        self.get_calls = []
        self.write_calls = []

    def ping(self):
        return True

    def get(self, key):
        self.get_calls.append(key)
        return self.value

    def set(self, *args, **kwargs):
        self.write_calls.append((args, kwargs))
        raise AssertionError("gateway must not write Redis")


def test_gateway_registers_exactly_all_catalogued_feeds(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(gateway_cache, "_client", fake)
    client = create_app().test_client()
    assert len(FEEDS) == 24
    for feed in FEEDS:
        assert client.get(feed.path).status_code == 200
        assert client.head(feed.path).status_code == 200
    assert len(fake.get_calls) == 48
    assert all(key.startswith("rss_flask:feed_xml:v1:") for key in fake.get_calls)
    assert fake.write_calls == []


def test_healthy_cold_route_returns_valid_rss_with_canonical_metadata(monkeypatch):
    monkeypatch.setattr(gateway_cache, "_client", FakeRedis())
    response = create_app().test_client().get("/cnbeta")
    assert response.status_code == 200
    assert b"<title>RSS feed /cnbeta</title>" in response.data
    assert b"<link>http://localhost/cnbeta</link>" in response.data
    assert b"<channel>" in response.data


def test_readiness_and_live_health(monkeypatch):
    monkeypatch.setattr("application.routes.redis_is_ready", lambda: True)
    client = create_app().test_client()
    assert client.get("/health/live").json == {"status": "live"}
    assert client.get("/health/ready").json == {"status": "ready"}


def test_closed_redis_returns_503(monkeypatch):
    class ClosedRedis(FakeRedis):
        def get(self, key):
            raise redis.ConnectionError("closed")

    monkeypatch.setattr(gateway_cache, "_client", ClosedRedis())
    assert create_app().test_client().get("/cnbeta").status_code == 503


def test_case_normalized_openai_category_and_unknown_routes(monkeypatch):
    monkeypatch.setattr(gateway_cache, "_client", FakeRedis())
    client = create_app().test_client()
    assert client.get("/openai-news/Research").status_code == 200
    assert client.get("/openai-news/invalid").status_code == 404
    assert client.get("/cnbeta/").status_code == 404
    assert client.get("/apnews/top").status_code == 404
