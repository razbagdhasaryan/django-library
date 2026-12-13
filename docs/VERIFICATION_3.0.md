# Folio 3 · Release verification

Validation date: **10 December 2026**. These results describe checks actually performed for this release, with the limits of each check stated below.

## Acceptance results

| Check | Result |
| --- | --- |
| Full Django suite on SQLite | 371 tests discovered; 358 passed, 13 PostgreSQL-only tests skipped; 82.118 seconds |
| Full Django suite on PostgreSQL 17.12 | All 371 tests passed; zero skips, failures or errors; 94.890 seconds |
| Actual Chromium browser journeys | All 13 groups passed |
| Django system check | No issues |
| Migration drift | `makemigrations --check --dry-run`: no changes detected |
| Static analysis | Ruff `E9` and `F` rules: no findings |
| Armenian translations | 709 active messages translated; no empty or fuzzy entries; gettext compilation passed |
| Production HTTP smoke | Gunicorn, collected assets, branded 404 and security headers passed |
| Recovery drills | SQLite and PostgreSQL database/media round trips passed |

The Python runtime was **3.12.16**, Django **6.1.4**, Gunicorn **27.0.1** and Playwright **1.62.0**. Browser execution used Chromium **156.0.8078.79** headless shell. PostgreSQL ran in a fresh temporary cluster over TCP; it was stopped and removed after testing. Browser journeys used their own temporary SQLite database and a real Django HTTP server.

The full suites include the original circulation tests and the added membership, ledger, incident, import, contact, outbox, recovery and demo-setup checks. PostgreSQL exercised concurrent allocation/reservation, active-loan limits, staff handovers, outbox claims and competing settlements. SQLite deliberately skips database-specific concurrency tests.

After a final cleanup of unused imports, 74 focused regression tests were rerun successfully, with one PostgreSQL-only skip. System checks, deployment-check registration, migration drift and static analysis were checked again. No application behavior was changed by that cleanup.

## Browser coverage

The repeatable script is `scripts/browser_smoke.py`. It creates isolated records, starts the application, uses actual form submissions and verifies the resulting database state.

1. Desktop homepage, locally served book covers and absence of horizontal overflow.
2. Live catalogue search, grid/list preferences, incremental loading and correct `HY` badges.
3. A deliberately failed catalogue request: existing results stay visible, the error appears and retry succeeds.
4. Mobile navigation, Escape-to-close and public pages at 320, 390 and 768 pixels.
5. Registration, profile editing, passwords with intentional surrounding spaces, saved phone/book, reservation and private PDF access. Another browser cannot retrieve the slip.
6. A restricted staff account finds the reader, confirms pickup, the reader renews, and staff records an overdue return.
7. A partial payment followed by a reasoned waiver produces two separate receipts and a zero balance.
8. Immediate walk-in checkout, a damaged-copy incident and restoration to the shelf.
9. CSV upload, a preview that makes no catalogue changes, explicit application and CSV export.
10. Public contact submission and staff resolution with the acting account and completion time recorded.
11. All staff workspaces and the responsive reader account.
12. Armenian public/profile pages and mobile staff tables.
13. Catalogue filtering with JavaScript disabled.

No JavaScript page errors occurred. A separate visual pass inspected desktop/mobile screenshots. It also rendered 22 Armenian page/viewport combinations at 320 and 390 pixels, including services, reader profiles, inventory, inbox, operations and import. Every page returned HTTP 200 and fit its viewport; affected layouts were checked again at 768 pixels. Wide staff tables scroll inside their own regions.

The screenshot in the README was captured from the running application with demonstration records.

## Production HTTP check

An isolated Gunicorn process ran with two workers, `DEBUG=False`, migrated test data and WhiteNoise manifest storage. Actual requests verified:

- HTTP 200 for the homepage, catalogue, login and database-readiness endpoint.
- HTTP 200 for a collected stylesheet addressed by its content hash.
- A branded Folio HTTP 404 for an unknown path.
- A 301 redirect from HTTP to HTTPS when no forwarded HTTPS header is present.
- HSTS with a 31,536,000-second lifetime and `includeSubDomains`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: same-origin`.
- A secure CSRF cookie.

The accepted HTTPS request was simulated over local HTTP using the trusted-proxy header. This exercises Django/Gunicorn behavior behind the configured proxy. It does **not** verify Caddy, certificate issuance, DNS or an actual TLS connection.

Production preflight also passed with an isolated configured database, HTTPS public settings and SMTP configuration. The unconfigured local demo was correctly rejected by deployment checks. These checks inspect configuration; they do not establish that an external provider will deliver email.

## Backup and restore

The SQLite recovery drill backed up and restored a seeded catalogue with 25 titles, 75 copies and a media file. The restored counts and media bytes matched, and SQLite integrity checking passed.

The PostgreSQL drill used actual PostgreSQL 17.12 `pg_dump` and `pg_restore`, a custom-format database dump, the archive manifest and a separate restore target. It restored the same 25-title/75-copy sample catalogue and media, checked migrations/system integrity and ran the circulation audit. A safety archive was produced before replacing the existing test target.

The shipped Compose database and container client tools are aligned to PostgreSQL 17. This is a demonstrated same-major-version recovery path. It does not establish cross-major or cross-engine migration, atomic database/media replacement, off-host retention or a recovery-time guarantee. The deployment guide describes separate targets, explicit confirmation, writer pauses and safety copies.

## Catalogue scale exercise

`scripts/catalogue_scale.py` creates a temporary SQLite database with **10,000 synthetic titles and 30,000 copies**, including 20,000 available copies, nine languages, fifteen genres and 400 author names. It makes two warm-up requests and then five measured requests per case through Django's test client. All responses were HTTP 200; the captured request queries performed no writes.

The final reproducible run produced these medians:

| Request | Median | SQL queries |
| --- | ---: | ---: |
| Homepage | 108.2 ms | 10 |
| Catalogue, first page | 36.5 ms | 6 |
| Broad title search | 46.4 ms | 6 |
| Specific title search | 47.1 ms | 6 |
| Uppercase Armenian search | 43.2 ms | 6 |
| ISBN search | 41.2 ms | 6 |
| Genre/language/availability filters and year sort | 17.7 ms | 6 |
| Title sorting | 44.9 ms | 6 |
| Catalogue page 400 | 50.7 ms | 6 |

Catalogue requests retained six queries for both a full 24-title page and a single matching title. No per-book query growth appeared in these cases. Uppercase Armenian and ISBN queries returned the expected records.

These are **serial, in-process HTML-render measurements on SQLite**, with development settings and SQL instrumentation. They exclude network transfer, images, browser rendering, concurrent users, PostgreSQL performance and a large loan-history dataset. They are useful for finding obvious query growth; they are not a production capacity claim. Raw samples and SQL can be regenerated with:

```sh
python scripts/catalogue_scale.py --output benchmark.json
```

## Reproduce the functional checks

```sh
python -m pip install -r requirements-dev.txt
python manage.py check
python manage.py makemigrations --check --dry-run
python -m ruff check .
python manage.py test --noinput
python -m playwright install chromium
python scripts/browser_smoke.py
```

For the full concurrency suite, set `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST` and `DB_PORT` to a PostgreSQL installation before running `manage.py test`. The database user must be able to create Django's temporary test database. The browser and scale scripts explicitly use isolated temporary SQLite files and do not modify the configured library database.

## Not executed here

The full Docker/Caddy stack, public TLS/domain setup, external SMTP delivery, hosted GitHub Actions and the Windows launcher on native Windows were not executed in this environment. The Windows command file was checked for command order, failure handling, demo guards and CRLF line endings. These environment-specific checks belong to the deployment and first-launch steps; no public hosting or live-reader traffic is claimed.
