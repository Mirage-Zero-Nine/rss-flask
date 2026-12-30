# Versioned systemd deployment templates

Use these templates to deploy the gateway and scheduled workers on a Docker
host managed by systemd. Keep the rendered units with the image revision they
run and store site-specific configuration outside the checkout.

The image has one default command, `python -m application.server`, for the
Flask/Waitress gateway. The crawler and cleaner templates override that
command for short-lived containers. Worker containers publish no HTTP port and
disable the image health check with `--no-healthcheck`.

## Redis image

Use Redis Server 8.12.2 for a new Docker deployment. The reference image
includes both ARM64 and AMD64:

```sh
docker pull redis:8.12.2-trixie@sha256:1a83f8503a70bf0197c8a1dbf96a12ade5954714e9170955cc6e9159431b7a71
```

The application connects to a separately managed Redis instance through
RESP2. When upgrading an existing instance, keep a verified backup from the
old version and test the upgrade on an isolated cache. For a Redis rollback,
restore that backup with the previous server version.

## Configuration

Copy the two example env files to a protected directory outside this checkout.
Use a root-owned directory and mode `0600` files; replace the example Redis
URLs with ACL URLs without committing them. The gateway URL should use a
read-only Redis ACL restricted to the published-feed keyspace and health
checks. The worker URL needs the writer ACL. Both containers must join the
same pre-existing private Docker network as Redis; Redis should not publish a
host port. The templates inspect that external network before every worker run
and remove a stale same-name worker container first, so a failed Docker
invocation cannot leave the next run blocked.

Application file logs in `RSS_LOG_DIR` rotate daily in UTC and are retained
for 14 days by default. Set `RSS_LOG_RETENTION_DAYS` to the desired number of
days, or set it to `0` for unlimited file retention. Set this in both env files
when the gateway and workers share a persistent log directory. The Docker log
driver and systemd journal have separate retention settings.

`RSS_GATEWAY_REDIS_URL`, when present, overrides `RSS_REDIS_URL` for the
gateway. The worker env owns `RSS_CACHE_RETENTION_ENABLED`; it must remain `0`
for shadow validation. Cleaner `--apply` additionally refuses to run unless
the worker env explicitly sets it to `1`. The crawler uses the same flag when
publishing results. The cleaner unit uses `--scheduled`, which previews when
the flag is disabled and applies after it is explicitly enabled.

The main timer is 15 minutes, matching the default
`RSS_SCHEDULER_REFRESH_PERIOD_MINUTES`. If that value is changed, change
`OnCalendar` in the main timer to the same cadence and verify that its service
timeout is shorter than that cadence. Configure router-specific periods in
`config.yml`. The templates schedule the Yahoo lane every two minutes, at 45
seconds after each even-minute boundary, and the cleaner daily at 04:30 UTC.
This avoids simultaneous starts with the main crawler at the hour and half hour.
`Persistent=true` coalesces missed timer events after downtime.

Set Docker resource limits when rendering the units. The following values are
examples. Size them for concurrent workers, Redis, and large feed responses.
The gateway uses `/tmp` for Waitress buffering and has its swap limit set to
its memory limit.

| Template variable | Example |
| --- | --- |
| `RSS_FLASK_GATEWAY_MEMORY` | `4g` |
| `RSS_FLASK_GATEWAY_CPUS` | `2` |
| `RSS_FLASK_GATEWAY_TMPFS_SIZE` | `2048m` |
| `RSS_FLASK_WORKER_MEMORY` | `2g` |
| `RSS_FLASK_WORKER_CPUS` | `2` |

## Render, validate, and install

Choose an image reference, Docker network, container names, gateway bind,
resource limits, and absolute env-file paths. Substitute every `@...@` token
in copies of the `.in` files in a staging directory. Keep Redis credentials in
the external env files. Example paths are `/etc/rss-flask/gateway.env` and
`/etc/rss-flask/worker.env`.

Before copying anything into `/etc/systemd/system`, inspect the rendered
commands and run:

```sh
systemd-analyze verify /staging/rss-flask-*.service /staging/rss-flask-*.timer
systemd-analyze calendar '*-*-* *:00/15:00 UTC'
systemd-analyze calendar '*-*-* *:00/2:45 UTC'
systemd-analyze calendar '*-*-* 04:30:00 UTC'
```

Install the rendered units, run `systemctl daemon-reload`, and inspect the
units with `systemctl cat` and `systemctl list-timers rss-flask-*`. Start
`rss-flask-crawler-main.service` manually and inspect its journal before
enabling timers. Start the gateway independently. If using a reverse proxy,
point it at the rendered gateway bind. For a proxy on the same host,
`127.0.0.1:5000:5000` is an example Docker port mapping. Use a separate
loopback port when validating alongside an existing service. Limit gateway
egress to Redis. Enable scheduled deletion with `RSS_CACHE_RETENTION_ENABLED=1`
after reviewing a dry run and preparing a recoverable backup.

## Bootstrap and rollback

For bootstrap, first verify that the existing Redis container, volume, ACL and
external network are reachable; the worker does not create or initialize Redis.
Seed with the main lane (`python -m application.crawler --lane main
--seed-only`) in a manually started, bounded container, then run a normal main
lane and check the health endpoints and all 24 feeds. For per-router settings,
mount the host's optional `config.yml` at `/python-docker/config.yml` in the
crawler containers, read-only. Add the mount to the rendered units when needed.
Use `--lane yahoo` or `--lane all` for a targeted retry. Worker containers run
without a published HTTP port.
The cleaner defaults to a report; use `--apply` only with the explicit
retention flag and approval.

To roll back, stop and disable only the new crawler/cleaner timers and stop the
new gateway unit. First set the legacy deployment's deletion/retention switch
to paused (`RSS_CACHE_RETENTION_ENABLED=0`) so old cleanup cannot delete data
during recovery. Restore the previously pinned gateway image/service and
resume the original scheduler with legacy deletion paused; do not flush Redis
or remove its volume. Keep the new image and rendered unit set available until
feed, health, and timer verification completes.
