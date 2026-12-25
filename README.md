# rss-flask

## How to Run

Create a Python 3.14 virtual environment and install dependencies:

```bash
python3.14 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Run the Flask app:

```bash
flask run
```

Or run the entry point directly:

```bash
python app.py
```

Redis is required for normal application use. Running without Redis is only useful for local debugging; routes serve empty feeds and cache writes are skipped.

For production serving, run:

```bash
python -m application.server
```

This starts one Waitress process and one refresh scheduler. `/health/live`
reports HTTP liveness; `/health/ready` checks Redis connectivity. Keep
environment-specific deployment configuration outside this repository.

## Configuration

Supported configuration values:

- `RSS_REDIS_URL`
- `RSS_SCHEDULER_REFRESH_PERIOD_MINUTES`
- `rss_redis_url` in `config.yml`
- `scheduler_refresh_period_in_minutes` in `config.yml`
- `router_refresh_periods` in `config.yml` - per-router refresh period in minutes

Environment variables take precedence over `config.yml`.

### Full `config.yml` Example

```yaml
# rss-flask configuration
# Env vars take precedence over values in this file.
# All keys are optional - defaults are used when missing.

rss_redis_url: "redis://localhost:6379/0"
scheduler_refresh_period_in_minutes: 15

# Per-router refresh period in minutes.
# Each router checks this cooldown before fetching upstream content.
router_refresh_periods:
  cnbeta: 10
  dayone: 60
  earthquake: 15
  embassy: 10
  jandan: 60
  meta_blog: 30
  reuters: 30
  sar: 30
  wsdot: 30
  zaobao: 10
  openai_news: 15
  apple_developer_news: 60
  apple_newsroom: 60
```

If a key is missing, the router falls back to its hardcoded default.

## Development Checks

Install development dependencies:

```bash
pip install -r requirements-dev.txt
```

Run the test suite:

```bash
python -m pytest
```

Run static type checking:

```bash
python -m pyright
```

## Description

`rss-flask` is a Flask service that converts upstream websites and feeds into stable RSS XML endpoints. Each router targets one source, normalizes article metadata and content, stores the result in Redis, and serves RSS from cache.

## Cache Model

Redis stores feed data and retention bookkeeping.

- Metadata list per feed variant.
- Article content payload per article.
- Last-build timestamp per feed variant.
- Client article-access scores and cleanup generations.

Cache keys are derived from router path plus optional route parameters.
Refreshes publish new metadata only when the corresponding article body has
been stored. A failed fetch leaves existing cache records available. The Sony
Alpha Rumors refresh can also recover up to four missing historical bodies
per run from their original article URLs.

Feed requests read article bodies in batches and omit missing or empty
bodies. Requests for the same feed can share one render. The process keeps
rendered XML for up to 15 seconds, with limits of 24 feeds and 64 MiB total.
A new last-build timestamp or cleanup generation bypasses the previous version immediately.

Examples:

- `router_cache:cnbeta:...`
- `router_cache:zaobao-realtime-world:...`
- `router_cache:apple-newsroom:...`

## Scheduler

The scheduler is APScheduler-based and runs inside the Flask process.

There are two timing layers:

- Global scheduler interval: `RSS_SCHEDULER_REFRESH_PERIOD_MINUTES` or `scheduler_refresh_period_in_minutes`.
- Per-router upstream cooldown: each router has its own `period` in milliseconds.

The global scheduler determines how often jobs are considered. The router-level `period` determines whether that router actually refetches upstream content or keeps serving the existing cache.

The current default global scheduler interval is `15` minutes.

## Scheduled Redis retention

The existing scheduler checks for unused cache entries daily at **04:30 UTC**.
It removes an article only when its publication date is older than 30 days
and no client has received it in an RSS response in the previous 30 days.
The initial 30-day observation period is persisted in Redis so existing data
receives a full window of tracking. If access tracking fails, the observation
period restarts when Redis is available. Cleanup skips a source if any feed
index is missing or unexpected. An undated body is kept even if its feed
metadata has a date.

Only a successful RSS GET records the article keys included in the response,
including when the rendered XML is cached. Article links go to the publishers.
A client that continues fetching a full feed keeps the entries included in
that feed active. If the server cannot confirm that the returned articles
are protected from cleanup, it retries once and returns HTTP 503 if the
second attempt also fails.

Cleanup removes an eligible body and its references from all declared feed
variants in the same Redis transaction. It leaves last-build timestamps in
place and invalidates the affected rendered feeds. Set
`RSS_CACHE_RETENTION_ENABLED=0` to pause the daily cleanup while continuing
to record client access. The scheduler logs aggregate cleanup counts.

## Active Endpoints

Current route families include:

- `/cnbeta`
- `/dayone`
- `/earthquake`
- `/embassy`
- `/jandan`
- `/meta/blog`
- `/reuters/<category>` where `<category>` is `world` or `business`
- `/sar`
- `/wsdot/news`
- `/zaobao/realtime/<region>` where `<region>` is `china` or `world`
- `/openai-news/<category>` where `<category>` is one of `all`, `company`, `research`, `product`, `safety`, `engineering`, `security`, `global-affairs`, `ai-adoption`
- `/apple/developer`
- `/apple/newsroom`

AP News was retired after its upstream began returning Cloudflare challenges.
Both AP endpoints return 404 and no AP refresh jobs run. Existing Redis entries
are retained.

Apple Newsroom accepts ISO 8601 Atom dates as well as RFC 2822 RSS dates.
Article publication dates take precedence over Atom update timestamps. During
refresh, cached articles with missing dates are repaired without replacing their
content. RSS requests record access without modifying article content.

### Parameterized Routes

- Reuters supports the `/reuters/<category>` route with `world` or `business`. Top-level `world` and `business` feeds are gap-filled from Yahoo Reuters by a scheduler-only secondary source. Topic-level routes such as `/reuters/world/asia-pacific` are not supported.
- Zaobao supports region-specific feeds for `china` and `world`.
- OpenAI News requires a category segment. Plain `/openai-news` is intentionally unregistered and returns 404; use `/openai-news/all` for all posts.
