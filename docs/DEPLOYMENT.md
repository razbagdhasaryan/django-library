# Deployment and operations

This guide describes the supplied configuration. Provisioning a host, DNS, SMTP delivery and off-host backup storage remains an operator task. Passing a configuration check does not prove that a domain resolves or a mail provider accepts messages.

## Production topology

`compose.production.yaml` runs PostgreSQL 17, a one-shot migration service, Gunicorn, a scheduler and Caddy. Caddy owns ports 80/443, serves uploaded media from a read-only volume and forwards application requests to Gunicorn. The application serves its collected static files through WhiteNoise. Database, media, backup and Caddy data have persistent volumes.

Use this file independently. Do not overlay it onto the local `compose.yaml`, which enables debug mode and a development server.

The PostgreSQL 17 configuration uses a `postgres17` volume. An existing PostgreSQL 16 data directory cannot be attached directly to a PostgreSQL 17 server. Upgrade through a tested logical dump/restore into a separate volume, retaining the old volume until the restored installation is verified.

## First deployment

Run these commands from the project directory. The examples use the default database name/user, `folio`; adapt commands if you change them.

### 1. Configure the host and environment

Point a real domain at the host and allow incoming HTTPS/HTTP traffic to Caddy. Install Docker with the Compose plugin. Copy the environment template:

```sh
cp .env.production.example .env.production
python -c 'import secrets; print(secrets.token_urlsafe(64))'
```

Paste the generated value into `DJANGO_SECRET_KEY`. Replace all example domain, database password, SMTP and sender values in `.env.production`. Keep that file out of source control and limit access to it.

The following values must agree:

| Setting | Value to supply |
| --- | --- |
| `SITE_DOMAIN` | Public hostname, without a URL scheme. |
| `PUBLIC_BASE_URL` | Public HTTPS origin, for example `https://library.your-domain.tld`. |
| `DJANGO_ALLOWED_HOSTS` | Public hostname plus the internal health-check hosts used by this Compose file. Retain `127.0.0.1,localhost,web`. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | The public HTTPS origin. |
| `DB_PASSWORD` | A unique password for the application database user. |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | Your SMTP provider's connection settings. The example uses STARTTLS on port 587. |
| `DEFAULT_FROM_EMAIL` | A sender accepted by that provider. |

Keep `DJANGO_DEBUG=False` and `DEMO_MODE=False`. The production Compose file forces both values off. It also sets `DB_HOST=db`, `MEDIA_ROOT=/data/media`, `TRUSTED_PROXY_COUNT=1` and schema-aware readiness.

Use a short shell helper to keep the following commands readable:

```sh
dc() {
  docker compose --env-file .env.production -f compose.production.yaml "$@"
}
```

### 2. Build and migrate

```sh
dc build
dc up -d db
dc run --rm migrate
```

The database health check is a dependency of the migration service. Do not create production demo accounts or run `seed_demo` against the real library database.

### 3. Set real public details and hours

Production startup checks that the public library configuration has been reviewed. Create an `opening-hours.json` file with seven entries in Monday–Sunday order. This is an example format; replace the times with the library's actual hours:

```json
[
  {"day": "Monday", "open": "09:00", "close": "18:00", "closed": false},
  {"day": "Tuesday", "open": "09:00", "close": "18:00", "closed": false},
  {"day": "Wednesday", "open": "09:00", "close": "18:00", "closed": false},
  {"day": "Thursday", "open": "09:00", "close": "18:00", "closed": false},
  {"day": "Friday", "open": "09:00", "close": "18:00", "closed": false},
  {"day": "Saturday", "open": "10:00", "close": "16:00", "closed": false},
  {"day": "Sunday", "open": "", "close": "", "closed": true}
]
```

Supply the real name, contact information and address:

```sh
dc run --rm --no-deps \
  -v "$PWD/opening-hours.json:/tmp/folio-hours.json:ro" \
  web python manage.py configure_library \
  --name "Your Library" \
  --city "Your city" \
  --email "library@your-domain.tld" \
  --phone "+37410123456" \
  --address "Your actual street address" \
  --hours-json /tmp/folio-hours.json \
  --confirm-hours
```

`--confirm-hours` records that the stored schedule has been reviewed. The command also supports `--map-url` and `--visit-note`. Later changes are available through **Library settings** in Django admin.

### 4. Create staff access and validate startup

```sh
dc run --rm --no-deps web python manage.py setup_roles
dc run --rm --no-deps web python manage.py createsuperuser
dc run --rm --no-deps web python manage.py check_production
dc run --rm --no-deps scheduler python manage.py library_tick
dc up -d web scheduler proxy
dc ps
```

Sign in to `/admin/` with the initial administrator. Create individual staff accounts, enable **Staff status**, and assign a Folio group. The Manager group has operational permissions, but does not grant general user administration.

The web and scheduler commands run `check_production` before starting. This checks Django deployment settings, public HTTPS configuration, sender/provider configuration, email timeout/lease settings and the library's public details. Inspect any warnings as well as errors. It does not send a test email or certify the deployment.

### 5. Exercise the deployed service

Verify the public pages and uploaded media over HTTPS. Complete a reservation, staff pickup and return using designated test records. Enable reminders for an address you control, confirm the link, and check actual delivery and the Operations page. Confirm that scheduler health remains current after more than one scheduled interval.

Retain a rollback copy of the previous release and a verified backup before importing the real catalogue or applying an upgrade.

## Borrowing and membership policy

Environment settings are read at process startup. Restart web and scheduler after changing them.

| Setting | Local default | Production template | Meaning |
| --- | --- | --- | --- |
| `HOLD_HOURS` | `48` | `48` | Time allowed to collect a reservation. |
| `LOAN_PERIOD_DAYS` | `14` | `14` | Loan length from confirmed pickup; also the one-time renewal extension. |
| `MAX_ACTIVE_LOANS` | `5` | `5` | Combined active holds and loans per member, or per guest phone identity. `0` disables this cap. |
| `ALLOW_GUEST_BORROWING` | `True` | `False` | Public guest reservations. Staff walk-in recording remains a separately permission-checked workflow. |
| `REQUIRE_VERIFIED_MEMBERSHIP` | `False` | `True` | Require staff identity verification before borrowing. |
| `BLOCK_BORROWING_ON_OVERDUE` | `False` | `True` | Refuse new borrowing/renewal while the member has overdue books. |
| `BLOCK_BORROWING_ON_OUTSTANDING` | `False` | `True` | Apply the recorded-balance restriction. |
| `MAX_OUTSTANDING_BALANCE` | `0` | `0` | Maximum allowed unpaid assessed balance when that restriction is enabled. Accruing estimates are displayed separately. |
| `FINE_PER_DAY` | `0.50` | `0.50` | Overdue charge per day; choose the library's actual policy. |
| `FINE_CURRENCY` | `AMD` | `AMD` | Currency label for charges and receipts. |
| `MEMBER_RESERVATION_RATE_LIMIT` | `20` | `20` unless overridden | Accepted reservation/queue mutations in the window. `0` disables the quota. |
| `MEMBER_RESERVATION_RATE_WINDOW_MINUTES` | `60` | `60` unless overridden | Member reservation quota window. |

Inactive accounts, suspended memberships and expired memberships are refused independently of the optional flags. Returns remain possible so restrictions do not trap books in an active state. Phone numbers identify guest borrowing records but are not verified through an SMS service.

## Scheduler, email and health

### External catalogue

World discovery is enabled by default and uses Open Library without an API key. Set `DISCOVERY_CONTACT_EMAIL` to an operator address and keep `DISCOVERY_USER_AGENT` descriptive before regular use. Outbound HTTPS to `openlibrary.org` serves metadata; browsers load covers from `covers.openlibrary.org` and open source pages on demand. The local catalogue does not make discovery calls.

The default cache keeps metadata fresh for 12 hours, allows up to seven days of stale fallback and holds at most 1500 cache entries. A database lease limits the whole deployment to one in-flight upstream request and at least one second between requests. No worker bulk-downloads titles. Provider downtime or rate limiting produces retryable states, while cached metadata and local lending remain usable. `DISCOVERY_ENABLED=False` stops new provider calls; still-fresh cached results remain readable. It does not delete saved titles or acquisition records.

`library_tick` prunes unusable/old cache records; successful cache writes also enforce the bound. Saved titles and requests are durable user records, covered by ordinary database backups. Run `setup_roles` after the new migration to grant the Manager group the title-request permissions. See [DISCOVERY.md](DISCOVERY.md) for all settings, provider policy and capacity limits.

### Scheduled work

The local Compose scheduler runs every five minutes. The production scheduler defaults to 60 seconds through `SCHEDULER_INTERVAL_SECONDS`.

```sh
dc exec scheduler python manage.py check_scheduler
dc exec web python manage.py audit_circulation
dc logs --tail=100 web scheduler
```

`library_tick` expires uncollected holds, processes waiting lists, queues eligible notices and processes a delivery batch. It records its start, completion, result and delivery counts. Job history is retained for `JOB_HISTORY_DAYS`, default 30.

| Check | Scope |
| --- | --- |
| `/health/live/` | Application process responds. |
| `/health/ready/` | Database query succeeds; optionally checks pending migrations and scheduler freshness. |
| `check_scheduler` | A successful `library_tick` completed within `SCHEDULER_MAX_AGE_SECONDS`, default 900. |
| `audit_circulation` | Reports mismatches between physical copy status and active circulation records. It does not repair them. |

`HEALTH_REQUIRE_SCHEMA=True` enables the migration check. `HEALTH_REQUIRE_SCHEDULER=True` also makes web readiness depend on a recent successful job; the production template leaves that off because the scheduler already has its own health check. A healthy HTTP endpoint is not proof of successful email delivery, working backups or correct catalogue data.

### Delivery semantics

Reminder emails require a current, verified opt-in address. Recipient and loan eligibility are checked again before delivery. The worker claims an outbox row briefly, releases database locks for SMTP, then records the result. Each logical notice has a deduplication key and a stable Message-ID.

Processing uses **at-least-once delivery semantics with bounded retries**; eventual delivery is not guaranteed. SMTP acceptance and a committed database receipt cannot be one atomic operation. A timeout, expired lease or lost receipt can leave delivery uncertain and a later attempt can send a duplicate. Message-ID is not a promise that the provider will deduplicate it.

Automatic attempts use exponential backoff, bounded by `EMAIL_MAX_ATTEMPTS` (5), `EMAIL_RETRY_BASE_SECONDS` (60) and `EMAIL_RETRY_MAX_SECONDS` (3600). Uncertain deliveries can also be retried within that budget. `EMAIL_BATCH_SIZE` defaults to 100 and `EMAIL_LEASE_SECONDS` to 300; keep the lease comfortably longer than `EMAIL_TIMEOUT`.

For a manual recovery, inspect the provider's delivery record and the Operations details, then explicitly select **Retry**. The action resets the attempt budget and queues the message for the next worker run. It does not prove that an earlier copy was not delivered. Invalid headers or exhausted attempts require intervention; changed recipient eligibility can cancel delivery.

Verification and password-reset emails are sent during their request handlers. The durable outbox handles circulation reminders and incident notices. Contact replies open the staff member's mail application and are sent outside Folio.

## Backups

```sh
python manage.py backup_library --output backups/folio-before-upgrade.zip
```

The archive contains a database snapshot, uploaded media and a manifest with byte counts and SHA-256 checksums. SQLite uses its backup API; PostgreSQL uses a custom-format `pg_dump`. The container includes PostgreSQL client tools. For non-container use, install compatible clients on `PATH`.

An existing output filename is refused. Archives contain reader data and password hashes, so keep them private, encrypt off-host copies and apply a retention policy. The checksums detect changed/corrupted contents; they are not a signature proving an archive's source. Application code, environment secrets and external service configuration are not included.

Database and media snapshots are separate operations. Pause writers when you need a matching database/media recovery point. For the production Compose installation:

```sh
dc stop proxy web scheduler
dc run --rm --no-deps web python manage.py backup_library \
  --output /data/backups/folio-before-upgrade.zip
dc up -d web scheduler proxy
dc cp web:/data/backups/folio-before-upgrade.zip ./folio-before-upgrade.zip
```

Use a new filename for each backup. The named backup volume is useful staging, but another volume on the same host is not an off-host recovery copy. Schedule backup creation and off-host transfer using the host's own job system; no recurring backup job is installed automatically.

## Restore drills and recovery

Restore only an archive from a trusted source. Stop writers to the target before restoring. The command verifies paths, manifest contents, file sizes, hashes and the configured database engine before replacing target data. Existing target contents are backed up to the supplied safety directory first.

### SQLite drill into separate files

Run this from an installation configured for SQLite:

```sh
FOLIO_RESTORE_DB="$PWD/restore-check/library.sqlite3"
FOLIO_RESTORE_MEDIA="$PWD/restore-check/media"
python manage.py restore_library backups/folio-before-upgrade.zip \
  --target-db "$FOLIO_RESTORE_DB" \
  --target-media "$FOLIO_RESTORE_MEDIA" \
  --safety-dir "$PWD/restore-safety" \
  --confirm "$FOLIO_RESTORE_DB"

DB_SQLITE_PATH="$FOLIO_RESTORE_DB" MEDIA_ROOT="$FOLIO_RESTORE_MEDIA" \
  python manage.py check
DB_SQLITE_PATH="$FOLIO_RESTORE_DB" MEDIA_ROOT="$FOLIO_RESTORE_MEDIA" \
  python manage.py audit_circulation
```

For a browser check, point `DB_SQLITE_PATH` and `MEDIA_ROOT` at those same targets and use a separate local server port. Keep outgoing mail on a console/capture backend during the drill. The original application files remain the configured targets unless you explicitly change the environment.

### PostgreSQL drill into a separate database

The restore target database must already exist. For the default Compose database user:

```sh
dc exec db createdb -U folio folio_restore_check
dc run --rm --no-deps web python manage.py restore_library \
  /data/backups/folio-before-upgrade.zip \
  --target-db folio_restore_check \
  --target-media /data/backups/restore-check/media \
  --safety-dir /data/backups/restore-safety \
  --confirm folio_restore_check

dc run --rm --no-deps \
  -e DB_NAME=folio_restore_check \
  -e MEDIA_ROOT=/data/backups/restore-check/media \
  web python manage.py audit_circulation
```

The drill's media target is intentionally separate and remains on the backup volume. The restore uses the current PostgreSQL host, port and credentials; `--target-db` selects the database name. It does not create that database, convert SQLite to PostgreSQL, or migrate between database engines.

### Replacing the configured production targets

Keep the web, proxy and scheduler stopped. Repeat the exact database name in `--confirm`; `--allow-current` is an additional guard for deliberately replacing configured targets:

```sh
dc stop proxy web scheduler
dc run --rm --no-deps web python manage.py restore_library \
  /data/backups/folio-before-upgrade.zip \
  --target-db folio \
  --target-media /data/media \
  --safety-dir /data/backups/restore-safety \
  --confirm folio \
  --allow-current
dc run --rm --no-deps web python manage.py check
dc run --rm --no-deps web python manage.py migrate --check
dc run --rm --no-deps web python manage.py audit_circulation
```

Use the application release matching the backup, or apply a reviewed forward migration plan. Inspect the restored records/media and decide how pending email jobs should resume before restarting services. Only then run `dc up -d web scheduler proxy`.

The database restore and media replacement are not a single transaction across both resources. If recovery fails, keep writers stopped and use the reported safety archive to recover the previous targets. Never use `docker compose down -v` as a routine restart; it removes persistent volumes.

## Upgrades

1. Read the changes and preserve the current release/configuration.
2. Create a backup and verify it in an isolated restore target.
3. Stop web, scheduler and proxy, build the new image, and run the migration service.
4. Run `setup_roles`, `check_production`, `audit_circulation` and the relevant smoke checks.
5. Start the services and confirm HTTP, media, scheduler and actual email behavior.

Rolling a container image back does not reverse database migrations. Restore a compatible database/media backup when a schema rollback is required. Keep secrets and backup archives out of the source archive and public repository.
