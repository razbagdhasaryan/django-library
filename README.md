# Folio 6.0 RC · Library workspace
> **Release candidate:** based on Folio 5.0. Adds a versioned REST API (Swagger/OpenAPI), PostgreSQL search indexes, local ML search and recommendations, staff analytics, optional Redis/Sentry, and repeatable security/coverage/load checks. The previous application's source and historical migrations are retained. **The full Django/DB/browser/HTTP suite could not be rerun in the current offline environment.** See [Folio 6 upgrade and startup guide (RU)](docs/V6_UPGRADE_RU.md) and `verification-v6/` for the actual results. The older verification reports describe prior releases only.

Folio is a Django application for a lending library: a public catalogue, a reader's shelf and a staff workspace that follows each physical copy from reservation to return. The interface supports English and Armenian. The included demonstration catalogue has 25 titles in three languages.

Version 5.0 rebuilds the interface around an interactive reading desk: an asymmetric homepage, physical-looking book covers, a compact catalogue index and a contextual book inspector. Neutral ink, warm ivory and a single terracotta accent replace the previous green panels. Keyboard suggestions, unified local/Open Library search and the real reservation workflow remain part of the same application.

## What is included

- Unified search, keyboard suggestions, compact filters, grid/list views, quick book previews, saved books, private reservation slips and printable barcodes.
- A selectable three-book composition, coordinated headline reveals, scroll entry and cover-to-inspector transitions; dark/light themes and reduced-motion support.
- World catalogue search with bounded metadata caching, source attribution and links to available public editions.
- Reader title requests with a permission-checked staff review queue and links to real local editions when fulfilled.
- Reservations with pickup deadlines, FIFO waiting lists, staff handovers and one-time renewals.
- Reader cards, saved phone numbers, membership verification, suspension and expiry.
- A circulation desk, inventory, reader directory, activity history and walk-in checkout.
- Separate payment and waiver receipts, outstanding balances and lost/damaged copy resolution.
- A reviewed CSV import, catalogue export, configurable opening hours and a contact inbox.
- A durable email outbox, delivery status, scheduler health, database/media backups and a production Compose configuration.

The application uses server-rendered Django templates, local fonts and artwork, and small JavaScript modules for optional interactions. Motion uses the browser's Web Animations API. Core catalogue and reader forms also work without JavaScript; there is no frontend framework or JavaScript build step.

See [design and motion decisions](docs/DESIGN.md) for the visual direction, interaction rules and reference studies.

## Reader experience

Select a cover on the homepage to bring it forward; click the active cover or its title to inspect it. Arrow controls and the keyboard also change the selected book. There is no automatic rotation.

The catalogue starts as a readable index of book rows, with a persistent grid option. Open a result to inspect its details in a right-side panel on desktop or a bottom sheet on mobile. Escape, the close button or browser Back returns to the same list. A reader with saved contact details can confirm a reservation directly in this preview. The confirmation shows the real pickup deadline and a link to the private slip. Saving a book updates both the preview and its catalogue card.

**My library** opens an overview of current loans, reservations and saved books. Its sections separate current books, reading lists, title requests, history and account details. Renewing or cancelling from the account returns to that account section.

The catalogue opens in **All books**. Enter a title, author or ISBN and submit it with Enter or **Search**. Local results appear first; a separate **Beyond our shelves** section shows matching Open Library records. An author missing from the demonstration shelf, such as `Friedrich Nietzsche`, can still be searched in the external catalogue. The result count and online availability come from the provider, so they can change.

Searching from the homepage opens the local results while the external section loads separately. A slow source therefore leaves the catalogue controls available. Without JavaScript, the same form returns a complete server-rendered results page.

Typing offers up to six suggestions from the local collection. Arrow keys select a suggestion, Enter opens its preview, and Escape closes the list. Without a selected suggestion, Enter submits the full query. Typing in **All books** or **Read online** does not send an external search for every keystroke. **In library** retains a short live-filter delay for its local results. Filters open when needed, and browser Back restores the previous query or closes a book preview.

The three search scopes keep the two kinds of collection clear:

| Scope | Behavior and available actions |
| --- | --- |
| **All books** | Search the library and Open Library together, with separate result sections and independent pagination. |
| **In library** | Check real copy availability, reserve for pickup or join the waiting list. An empty search offers a link to broaden the same query. |
| **Read online** | Search public online options at Open Library, follow the available edition at the source, save a title or request it for the local collection. |

World discovery needs internet access but no API key. It fetches up to 24 records per page, caches results for 12 hours by default and shares one paced upstream request across workers. Opening a blank catalogue or requesting local suggestions needs no upstream request. Opening a cached result normally needs no further API request. Covers load from the source as they approach the viewport. The homepage, local catalogue and circulation do not depend on this service.

The header's theme button switches between dark and light and remembers that choice in the current browser. Reduced-motion preferences bypass the animated transitions while preserving the same controls, content and focus behavior.

An external record does not establish local stock or a right to every digital edition. **Open online** is shown only for a selected public edition and opens its Open Library page, which presents the currently available formats and access options. An edition may be text, scan or audio. See [discovery behavior and configuration](docs/DISCOVERY.md).

## Run locally

Use **Python 3.12 or later**. Run commands from the folder containing `manage.py`.

### Windows

Extract the complete archive and double-click **`start_windows.cmd`**. The launcher creates `.venv`, installs dependencies, migrates a local SQLite database, adds sample books and creates demo accounts. Keep its terminal open while using the site.

On first launch, the terminal prints a generated password. Save it before closing the window. Later launches preserve existing accounts and passwords. The launcher refuses non-demo or non-SQLite settings before preparing data.

If you prefer a terminal:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe manage.py migrate
.venv\Scripts\python.exe manage.py seed_demo
.venv\Scripts\python.exe manage.py demo_accounts --with-activity
.venv\Scripts\python.exe manage.py runserver
```

### macOS / Linux

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py demo_accounts --with-activity
python manage.py runserver
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). SQLite is selected when `DB_NAME` is empty. Copy `.env.example` to `.env` if you want local overrides.

### Demo accounts

`demo_accounts` creates the staff permission groups automatically. It prints a generated password for accounts created during that invocation. The optional `--with-activity` flag adds sample reservations, loans and settled history only when the demo reader is first created; existing reader activity is preserved.

| Email | Access |
| --- | --- |
| `reader@folio.test` | Reader account with a few saved books |
| `desk@folio.test` | Circulation, reader management and settlements |
| `manager@folio.test` | Circulation plus catalogue, title requests, messages and operations |

These accounts are not superusers. Use `python manage.py createsuperuser` for the initial administrator who manages users and group assignments.

For a repeatable **local** demonstration, set `FOLIO_DEMO_PASSWORD` to a password of at least 12 characters before running the command. With Docker, also pass it into the container using the `docker compose exec --env FOLIO_DEMO_PASSWORD` option. The command still preserves existing passwords. To deliberately replace the three demo passwords, run:

```sh
python manage.py demo_accounts --reset-passwords
```

Demo account creation is disabled when `DEMO_MODE=False`. Use separate accounts and a separate database for a real library.

### Local Docker demonstration

```sh
docker compose up --build
```

In another terminal:

```sh
docker compose exec web python manage.py demo_accounts --with-activity
```

The local stack includes PostgreSQL 17, the web application, a five-minute scheduler and Mailpit. Open the site at [localhost:8000](http://localhost:8000) and the local email inbox at [localhost:8025](http://localhost:8025). Mailpit captures demonstration emails; it does not deliver them to the recipient's real inbox.

`compose.yaml` is a local HTTP/debug configuration. Public hosting uses the separate [deployment procedure](docs/DEPLOYMENT.md).

## Try the complete reader journey

1. Sign in as the reader, open **My library → Profile**, and save a phone number. Find **Fahrenheit 451**, open its preview, save it and confirm a reservation.
2. Open the reservation slip and download its PDF. The copy is now reserved; its loan period has not started.
3. Open a second browser profile or private window and sign in as the circulation account. At **Desk**, search by the transaction code, reader email or copy barcode. Select **Confirm pickup**.
4. Refresh the reader's slip. It now has a return date. A current loan can be renewed once when nobody else is waiting for that title.
5. Record the return at the desk. The same physical copy becomes available again, or is allocated to the next eligible waiting reader.

To demonstrate a queue, use a fresh local database and run `seed_demo --copies 1` before creating reservations. Have one reader reserve a title and a second reader join its waiting list. A cancellation or return wakes the queue. Readers who reach their borrowing limit are paused and can rejoin from the book page when eligible.

`seed_demo` preserves existing loans and accounts and can add missing sample copies. For a fresh demonstration, use a separate SQLite file through `DB_SQLITE_PATH`; do not reset a database containing records you want to retain.

## Staff workflows

| Workspace | What to try |
| --- | --- |
| **Desk** `/desk/` | Search a title, reader name, phone, card, copy barcode or transaction code; confirm pickup or return. |
| **Checkout** `/desk/checkout/` | Enter a physical copy barcode and a reader card/email, or the required guest details, for an immediate handover. |
| **Readers** `/desk/readers/` | Review a reader's current books, history, balance and receipts; verify, suspend or renew their membership. |
| **Inventory** `/desk/inventory/` | Find copies by title, barcode or shelf; record damage, loss or restoration with a reason. |
| **Catalogue** `/desk/catalogue/` | Download the CSV template, review an upload and apply it in a separate step. |
| **Title requests** `/desk/requests/` | Review requested external titles, record a decision and connect a fulfilled request to an existing local book. |
| **Messages** `/desk/messages/` | Assign a handling status and internal note. The reply link opens your email application; Folio does not send that reply automatically. |
| **Operations** `/desk/operations/` | Inspect scheduler runs and queued, sent, failed or uncertain deliveries. |

### Charges and copy incidents

Returned loans retain their assessed overdue fine. Payments and waivers are separate receipts: they reduce the balance without overwriting the original assessment. A waiver requires a reason. Repeating the same submission does not create a second receipt, and competing payments cannot exceed the remaining balance.

These are **records of payments received elsewhere**. There is no card processor, bank transfer or online payment gateway.

An incident can withdraw a lost or damaged copy, close its outstanding loan and record an optional compensation charge. A reader is never charged compensation for a copy that was only reserved. When a reserved copy is withdrawn and another is available, Folio creates a replacement reservation with the original pickup deadline. The old slip links to the replacement, including for a guest using the original browser session.

To demonstrate the ledger immediately, use an isolated demo database: check out a book, record a loss with a small demonstration compensation amount, then record a partial payment and waive the remainder with a reason.

### Catalogue import

Uploads use UTF-8 CSV, up to 2 MiB and 2,000 rows. Required columns are `title`, `author` and `publisher`; download the template for the complete schema. ISBN-10 and ISBN-13 are validated and stored in canonical ISBN-13 form.

Review the proposed creates, updates and added copies before applying. The preview belongs to the staff account that uploaded it and expires after one hour. A changed catalogue requires a fresh preview. Matching uses ISBN when present, otherwise title, author and edition. An explicit `copies` value is a desired total from 0 to 100; leaving it blank preserves the existing total, or creates one copy for a new title. Imports add missing copies and preserve existing copies and loan history.

### Permissions

Run `python manage.py setup_roles` after migrations. It creates or updates these groups:

| Group | Purpose |
| --- | --- |
| **Folio · Read only** | Inspect circulation, inventory, readers and financial history. |
| **Folio · Circulation** | Read access plus handovers, checkout, reader updates, incidents, payments and waivers. |
| **Folio · Manager** | Circulation plus catalogue editing/import, title requests, public settings, messages and delivery operations. |

Staff accounts also need `is_staff=True`. Group setup synchronizes the supplied groups' permission sets; it does not reset users' passwords. Use the administrator account to assign groups rather than giving each librarian superuser access.

## Membership and reminders

The optional policies are configured in environment variables: verified membership before borrowing, blocking on overdue books, and blocking when recorded outstanding charges exceed a threshold. Suspension and membership expiry are always checked. See [configuration and policy defaults](docs/DEPLOYMENT.md#borrowing-and-membership-policy).

Staff verification of a reader's identity and email verification for reminders are separate. In **My library → Profile**, the reader can request a reminder confirmation link, sign in and confirm it. Without an SMTP host, local emails appear in the terminal. With the local Docker stack they appear in Mailpit.

```sh
python manage.py library_tick
python manage.py check_scheduler
```

The scheduled command expires uncollected holds, allocates waiting copies, queues reminders and processes the email outbox. Delivery uses bounded retries and can produce duplicates when an email was accepted but its acknowledgement or receipt was lost. Operations makes failures and uncertainty visible; a manual retry explicitly starts another attempt budget.

## Development and verification

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test --noinput
python manage.py audit_circulation
```

Set the `DB_*` variables to a PostgreSQL test database to run the concurrency tests. Those tests are skipped on SQLite. Use a database user that can create Django's temporary test database.

For the browser journeys:

```sh
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m playwright install chromium
python scripts/browser_smoke.py --screenshots /tmp/folio-browser-check
python scripts/browser_discovery.py --screenshots /tmp/folio-discovery-check
python scripts/browser_experience.py --screenshots /tmp/folio-experience-check --report /tmp/folio-experience.json
python scripts/browser_design.py --artifacts /tmp/folio-design-check
```

The browser scripts create temporary demo databases and disable outbound provider requests. Discovery and experience checks use explicit provider fixtures in the real cache, so their UI and persistence checks are repeatable without depending on a third-party outage. The experience script also checks stale-response suppression, keyboard navigation, Back behavior, theme persistence, sampled text contrast and normal/reduced motion. The design script captures real rendered motion frames, checks book selection and focus, and reviews the navigation breakpoint at 880/900/901px. Its images need visual review; passing machine assertions alone does not rate the design. FFmpeg is optional for encoding a local preview clip. Metadata examples are test fixtures, not a measurement of current external holdings. The separately labelled 4.0 report contains the historical live provider smoke. The CI configuration includes SQLite and PostgreSQL tests, browser jobs and a container smoke job; the presence of that configuration is not evidence that a particular hosted CI run has completed.

For a repeatable catalogue scale exercise, run `python scripts/catalogue_scale.py --output benchmark.json`. It creates and removes a temporary SQLite database with 10,000 synthetic titles and 30,000 copies, then records serial HTML-render timings and SQL counts. This is not a concurrent load test. See the [historical Folio 5 verification report](docs/VERIFICATION.md) for the previous release and its serial benchmark. New release-candidate checks are recorded in `verification-v6/`.

## Further documentation

- [Быстрый запуск на русском](docs/START_HERE_RU.md)
- [Architecture and invariants](docs/ARCHITECTURE.md)
- [World catalogue, online access and title requests](docs/DISCOVERY.md)
- [Production deployment, operations and recovery](docs/DEPLOYMENT.md)
- [Portfolio presentation and five-minute demo](docs/PORTFOLIO.md)

Public deployment still requires an actual host and domain, a mail provider, configured contact details and reviewed opening hours. Bundled books and artwork are demonstration content; font license notices are included with the assets.
