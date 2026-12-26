# Versioned systemd deployment templates

These files describe the proposed ARM rollout. They do not install units,
build an image, connect to a host, or change the current production service.
Keep them versioned with the image revision that was tested.

The image has one default command, `python -m application.server`, for the
Flask/Waitress gateway. The crawler and cleaner templates override that
command for short-lived containers. Worker containers publish no HTTP port and
disable the image health check with `--no-healthcheck`.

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

`RSS_GATEWAY_REDIS_URL`, when present, overrides `RSS_REDIS_URL` for the
gateway. The worker env owns `RSS_CACHE_RETENTION_ENABLED`; it must remain `0`
for shadow validation. Cleaner `--apply` additionally refuses to run unless
the worker env explicitly sets it to `1`. The crawler uses the same flag when
publishing results. The cleaner unit uses `--scheduled`, which previews when
the flag is disabled and applies after it is explicitly enabled.

The main timer is 15 minutes, matching the default
`RSS_SCHEDULER_REFRESH_PERIOD_MINUTES`. If that value is changed, change
`OnCalendar` in the main timer to the same cadence and validate it before
activation. Router-specific periods remain in `config.yml`. The Yahoo lane is
fixed at two minutes and the cleaner is fixed at 04:30 UTC. `Persistent=true`
coalesces missed timer events after downtime; each service has a runtime cap
shorter than its cadence (30 minutes for the daily cleaner).

The rendered units assume the ARM handoff's 2-CPU host and 4 GiB gateway
memory budget. The gateway is capped at 4 GiB and two CPUs with a 2 GiB
temporary file system for Waitress buffering. Each worker is capped at 2 GiB
and two CPUs. Validate combined resource use, large responses, and Redis
memory against the actual ARM host before rollout.

## Render, validate, and install (when rollout is approved)

Choose concrete values for the image digest, private network, container names,
gateway bind, and absolute env-file paths. Substitute every `@...@` token in
the `.in` files into a separate staging directory; do not edit the templates
with production secrets. For example, the resulting files should contain
`rss-flask:2026...@sha256:...`, `rss-private`, and paths such as
`/etc/rss-flask/gateway.env` and `/etc/rss-flask/worker.env`.

Before copying anything into `/etc/systemd/system`, inspect the rendered
commands and run:

```sh
systemd-analyze verify /staging/rss-flask-*.service /staging/rss-flask-*.timer
systemd-analyze calendar '*-*-* *:00/15:00 UTC'
systemd-analyze calendar '*-*-* *:00/2:00 UTC'
systemd-analyze calendar '*-*-* 04:30:00 UTC'
```

Then, on the approved host only, install the rendered units, run
`systemctl daemon-reload`, and check `systemctl cat` plus
`systemctl list-timers rss-flask-*`. Bootstrap with a manual
`systemctl start rss-flask-crawler-main.service` and inspect its journal before
enabling timers. Start the gateway independently, preserving the existing Caddy
upstream and approved host bind. The recorded ARM Caddy upstream is
`10.253.0.1:5000`. Use a separate loopback port for shadow validation. Keep
the existing gateway and crawler egress restrictions at cutover, with gateway
egress limited to Redis. After reviewing a dry run and preparing a recoverable
backup, a separate approval can enable scheduled deletion by setting
`RSS_CACHE_RETENTION_ENABLED=1` in the worker environment.

## Bootstrap and rollback

For bootstrap, first verify that the existing Redis container, volume, ACL and
external network are reachable; the worker does not create or initialize Redis.
Seed with the main lane (`python -m application.crawler --lane main
--seed-only`) in a manually started, bounded container, then run a normal main
lane and check the health endpoints and all 24 feeds. For per-router settings,
mount the host's optional `config.yml` at `/python-docker/config.yml` in the
crawler containers, read-only. Add the mount to the rendered units when needed. Targeted retry uses
`--lane yahoo` or `--lane all`; worker containers never need a host HTTP port.
The cleaner defaults to a report; use `--apply` only with the explicit
retention flag and approval.

To roll back, stop and disable only the new crawler/cleaner timers and stop the
new gateway unit. First set the legacy deployment's deletion/retention switch
to paused (`RSS_CACHE_RETENTION_ENABLED=0`) so old cleanup cannot delete data
during recovery. Restore the previously pinned gateway image/service and
resume the original scheduler with legacy deletion paused; do not flush Redis
or remove its volume. Keep the new image and rendered unit set available until
feed, health, and timer verification complete. This repository change
deliberately does not perform those host actions.
