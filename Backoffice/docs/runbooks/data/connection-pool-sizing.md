# Database connection pool sizing

How many PostgreSQL connections the Backoffice can open, and how to keep that below the server limit.
Settings live in `config/config.py` (`SQLALCHEMY_ENGINE_OPTIONS`) and `config/gunicorn.conf.py`.

## The formula

Every Gunicorn worker is its own process with its own SQLAlchemy pool.

```
connections per worker    = SQLALCHEMY_POOL_SIZE + SQLALCHEMY_MAX_OVERFLOW
connections per instance  = GUNICORN_WORKERS x (pool_size + max_overflow)
connections per database  = instances x per-instance  +  headroom (see below)

must be  <  PostgreSQL max_connections  -  superuser_reserved_connections
```

Defaults in code: `SQLALCHEMY_POOL_SIZE=5`, `SQLALCHEMY_MAX_OVERFLOW=20`, `SQLALCHEMY_POOL_TIMEOUT=15`,
`SQLALCHEMY_POOL_RECYCLE=300`, `GUNICORN_WORKERS=3`, `GUNICORN_THREADS=8`.

| Setting | Per worker | Per instance (3 workers) | 2 instances |
|---|---|---|---|
| Defaults 5 + 20 | 25 | 75 | 150 |
| Prod override `SQLALCHEMY_POOL_SIZE=10` (10 + 20) | 30 | 90 | 180 |

`pool_size` connections are kept open; `max_overflow` connections are opened on demand and closed when
idle, so the *idle* footprint is only `workers x pool_size` (15 / 30 per instance). The table is the
ceiling you must be able to afford.

(An older comment in `gunicorn.conf.py` said "5 + 10 = 15"; that predates the 2026-07-22 change of
`max_overflow` from 10 to 20 and has been corrected.)

## Headroom to reserve on top of the app

- `superuser_reserved_connections` (PostgreSQL default 3; Azure Flexible Server reserves a few more).
- Migrations at deploy time (`entrypoint.sh` runs `flask db upgrade`: 1-2 connections, possibly while the old revision is still serving).
- Operator tools (`psql`, pgAdmin, `azure-webapp/` SSH-tunnel scripts), backups, monitoring agents: budget about 10.
- Anything else pointing at the same database (staging against prod is **not** allowed; other apps are).

## What actually asks for connections

| Consumer | Connections | Notes |
|---|---|---|
| Request threads | up to `GUNICORN_THREADS` (8) per worker, one session connection each | held from first query until the request ends (teardown/commit) |
| Engine-level checkouts | short | `app.utils.auth.auth_state` DB backend uses `db.engine.begin()` (its own connection per call; only when Redis is not configured) |
| Scheduler | only on the scheduler-owner worker | APScheduler default executor (10 threads, `max_instances=1` per job); a job releases its connection when its app context exits |
| WebSockets | none while idle | each pins a *thread*, not a connection |

### The dashboard double checkout (fixed)

`inspect(db.engine).has_table(...)` checks a **second** connection out of the pool even though the request
already holds its session connection. `admin_dashboard` did that about 8 times per page load and
`analytics_api`/`user_analytics_query_service` did it per endpoint, so one dashboard request could hold 2
connections and a burst of 8 dashboard requests on one worker could ask for 16. The checks now go through
`app.utils.database.table_exists.has_table`, which probes on `db.session.connection()` and caches the answer
per process (positive 10 min, negative 30 s), and the dashboard payload is cached for 45 s
(`ADMIN_DASHBOARD_CACHE_TTL_SECONDS`, 0 disables). Result: one connection per request.

## Checklist before changing any number

1. `SHOW max_connections;` and `SHOW superuser_reserved_connections;` on the target server (Azure portal shows the SKU value; the code comments quote 50 / 100 / 200 / 250 depending on tier, so confirm rather than assume).
2. Count instances (App Service scale-out) and workers (`GUNICORN_WORKERS`, `GUNICORN_WORKERS=auto` multiplies by CPUs and is not used on Azure).
3. Compute `instances x workers x (pool_size + max_overflow) + ~10` and keep it under 80 percent of `max_connections - reserved`.
4. Keep `pool_timeout` (15 s) below the gateway's ~30 s and `pool_timeout + statement_timeout` (default 18 s) in mind; a request can wait for a slot *and* run a slow query.
5. Prefer fewer, longer-lived workers + Redis (`REDIS_URL`) over raising `max_overflow`; more overflow only moves the failure from the app (`QueuePool limit ... timed out`) to the database (`too many clients already`).
6. If the ceiling cannot fit, put PgBouncer (transaction pooling) in front of the database; the app uses no session-level state except advisory locks (`app/utils/database/pg_advisory_lock.py`, scheduler / session cleanup), which need session pooling or a direct connection.

## Live check

```sql
-- connections by state / application
SELECT state, count(*) FROM pg_stat_activity WHERE datname = current_database() GROUP BY 1;
SELECT count(*) AS total, current_setting('max_connections') AS max FROM pg_stat_activity;
```

In the app: `/health/ready` reports pool usage when `HEALTH_READY_INCLUDE_POOL=true`; log lines
`QueuePool limit of size` / `timed out waiting for a connection` mean a worker hit `pool_size + max_overflow`.

## Related

- [Gateway 504 / worker saturation](../incidents/gateway-504-worker-saturation.md)
- [Flask-Migrate & pgvector](flask-migrate-and-pgvector.md)
- [Logging & health](../observability/logging-and-health.md)
