from application.scheduler_jobs import build_retention_scopes, build_scheduler_jobs


def test_apnews_jobs_removed():
    jobs = build_scheduler_jobs()
    assert not any(job["name"].startswith("/apnews") for job in jobs)


def test_scheduler_jobs_have_unique_names():
    jobs = build_scheduler_jobs()
    names = [job["name"] for job in jobs]
    assert len(names) == len(set(names)), f"duplicate job names: {names}"


def test_scheduler_jobs_each_have_warmup_and_refresh_callables():
    jobs = build_scheduler_jobs()
    assert jobs, "expected at least one scheduler job"
    for job in jobs:
        assert callable(job.get("warmup")), f"job {job['name']} missing warmup"
        assert callable(job.get("refresh")), f"job {job['name']} missing refresh"


def test_retention_scope_lists_all_served_variants_and_shared_writer_locks():
    scopes = {scope.prefix: scope for scope in build_retention_scopes()}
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
