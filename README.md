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

The gateway serves empty RSS until a feed is published on a reachable Redis instance.
It returns HTTP 503 when it cannot read Redis.

For production serving, run:

```bash
python -m application.server
```

This starts one Waitress gateway process. Scheduled refresh and cleanup run in
separate bounded one-shot containers; see [`deploy/README.md`](deploy/README.md).
`/health/live` reports HTTP liveness. `/health/ready` checks Redis connectivity. Keep
environment-specific deployment configuration outside this repository.

## Configuration

Supported configuration values:

- `RSS_REDIS_URL`
- `RSS_GATEWAY_REDIS_URL` (optional gateway override)
- `RSS_SCHEDULER_REFRESH_PERIOD_MINUTES`
- `RSS_CACHE_RETENTION_ENABLED`
- `RSS_LOG_DIR`
- `RSS_LOG_RETENTION_DAYS`
- `rss_redis_url` in `config.yml`
- `scheduler_refresh_period_in_minutes` in `config.yml`
- `router_refresh_periods` in `config.yml` - per-router refresh period in minutes

Environment variables take precedence over `config.yml`.

Application file logs rotate daily in UTC. The default retention is 14 days.
Set `RSS_LOG_RETENTION_DAYS=0` to keep application log files indefinitely.
Docker and systemd manage their own log retention.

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

## Cache model

The gateway reads the published UTF-8 RSS at
`rss_flask:feed_xml:v1:<feed-path>` in one Redis GET per request.
The crawler stores article bodies and per-variant metadata using the existing
`router_cache:*` keys. It reuses the existing RSS renderer to publish new XML
after a refresh. A failed fetch keeps the last good document available. Sony
Alpha Rumors also repairs up to four missing historical bodies per run.

The workers serialize changes per group of feeds that share article bodies.
They recover interrupted publication on a later run. The gateway and its
Redis credential do not write article data or record reading activity.

## One-shot workers and timers

The deployment worker performs due checks using two timing layers:

- Global scheduler interval: `RSS_SCHEDULER_REFRESH_PERIOD_MINUTES` or `scheduler_refresh_period_in_minutes`.
- Per-router upstream cooldown: each router has its own `period` in milliseconds.

The main timer determines how often jobs are considered. The router-level
`period` determines whether that router actually refetches upstream content or
keeps serving the existing cache.

The current default global scheduler interval is `15` minutes.

The versioned deployment templates run `python -m application.crawler` on two
host timers: `--lane main` every 15 minutes and `--lane yahoo` every 2 minutes.
The main timer must be kept in sync with `RSS_SCHEDULER_REFRESH_PERIOD_MINUTES`;
the worker still honors `config.yml` router periods and performs due checks.
Use `--lane all` for a manual combined run and `--seed-only` for an approved
bootstrap. Workers use `RSS_REDIS_URL` and the retention enable flag, and
expose no HTTP listener.

`python -m application.cleaner` previews the projected cleanup by default.
`--apply` additionally requires `RSS_CACHE_RETENTION_ENABLED=1`. The daily
template runs at 04:30 UTC with `--scheduled`, which previews with the
default setting and applies after the worker flag is explicitly enabled.

See [`deploy/README.md`](deploy/README.md) for parameter substitution,
private-network and Redis ACL requirements, validation, bootstrap, and
rollback. No production deployment is changed by these source templates.

## Publication-age cleanup

The cleaner previews by default and checks all feed indexes before reporting
impact. Apply mode uses a 30-day publication-age policy: an article is
eligible only when its newest reliable publication date is strictly older
than 30 days. Undated bodies and incomplete or malformed source inventories
are retained/skipped. Ordinary gateway reads do not extend this age window.
Apply commits changed indexes together with their replacement feeds, then
unlinks unreferenced eligible bodies in bounded batches. Set
`RSS_CACHE_RETENTION_ENABLED=0` during shadow validation. Enable scheduled
deletion only after reviewing projected counts and preparing a backup.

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
content.

### Parameterized Routes

- Reuters supports the `/reuters/<category>` route with `world` or `business`. Top-level `world` and `business` feeds are gap-filled from Yahoo Reuters by a scheduler-only secondary source. Topic-level routes such as `/reuters/world/asia-pacific` are not supported.
- Zaobao supports region-specific feeds for `china` and `world`.
- OpenAI News requires a category segment. Plain `/openai-news` is intentionally unregistered and returns 404; use `/openai-news/all` for all posts.
