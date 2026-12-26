from application.feed_publication import feed_groups
from application.scheduler_jobs import build_scheduler_jobs


def test_job_catalog_preserves_active_routes_and_yahoo_lane():
    jobs = [job for group in feed_groups() for job in build_scheduler_jobs(group)]
    names = [job.name for job in jobs]
    assert len(names) == len(set(names)) == 17
    assert not any(name.startswith("/apnews") for name in names)
    assert [job.name for job in jobs if job.yahoo] == ["/reuters/yahoo-source"]
    assert names.index("/reuters/yahoo-source") < names.index("/reuters/world")
    assert names.count("/openai-news") == 1


def test_retention_scope_lists_all_served_variants_and_shared_writer_locks():
    scopes = {group.scope.prefix: group.scope for group in feed_groups()}
    indexes = [index for scope in scopes.values() for index in scope.indexes]
    assert len(indexes) == len(set(indexes)) == 24
    assert len(scopes["router_cache:openai-news"].indexes) == 9
    assert len(scopes["router_cache:zaobao-realtime"].indexes) == 3
    reuters = scopes["router_cache:reuters"]
    assert len(reuters.indexes) == 2
    assert set(reuters.lock_keys) == {
        "cache_lock:reuters-combined-metadata:world",
        "cache_lock:reuters-combined-metadata:business",
    }
