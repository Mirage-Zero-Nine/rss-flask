import logging
import os
from functools import partial

from flask import Flask


def create_app():
    from application.routes import register_routes

    flask_app = Flask(__name__)
    flask_app.logger.setLevel(logging.DEBUG)
    register_routes(flask_app)
    return flask_app


def should_start_scheduler():
    # Explicit cache-only validation mode; production enables the scheduler.
    if os.environ.get("RSS_SCHEDULER_ENABLED", "1") == "0":
        return False

    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        return True

    if os.environ.get("FLASK_DEBUG") == "1":
        logging.info("Skipping scheduler startup in Flask reloader parent process.")
        return False

    return True


def start_scheduler_if_needed():
    if should_start_scheduler():
        from application.scheduler_jobs import build_retention_scopes, build_scheduler_jobs
        from utils.cache_store import run_cache_retention
        from utils.scheduler import router_refresh_job_scheduler

        # This switch pauses deletion while feed requests keep recording access.
        retention_job = None
        if os.environ.get("RSS_CACHE_RETENTION_ENABLED", "1") != "0":
            retention_job = partial(run_cache_retention, build_retention_scopes())
        return router_refresh_job_scheduler(build_scheduler_jobs(), retention_job=retention_job)
    return None
