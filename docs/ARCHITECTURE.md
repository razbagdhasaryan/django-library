# Architecture

Folio is a modular Django monolith. One application owns catalogue, circulation, reader services and staff operations. PostgreSQL provides the production transaction boundary; SQLite supports a convenient local demonstration. The frontend is server-rendered HTML with CSS and optional JavaScript enhancements.

## Module boundaries

| Area | Main modules | Responsibility |
| --- | --- | --- |
| Catalogue | `catalogue.py`, `search.py`, `isbn.py` | Availability, filtering, multilingual search and ISBN normalization. |
| Catalogue changes | `catalogue_io.py`, `catalogue_admin.py` | Parse/validate CSV, build a reviewable import and apply it atomically. |
| External discovery | `discovery_provider.py`, `discovery_cache.py`, `discovery_models.py` | Normalize bounded provider responses, share a request lease and persist expiring metadata. |
| Discovery HTTP and reader records | `discovery_views.py`, `discovery_actions.py`, `discovery_user_models.py` | Search/previews, personal external saves and staff acquisition decisions. |
| Circulation | `circulation.py`, `models.py` | Borrowing rules, allocation, copy ownership and loan transitions. |
| Membership | `membership.py` | Reader profiles, borrowing eligibility and balance summaries. |
| Accounting | `ledger.py` | Idempotent payment/waiver recording under a loan lock. |
| Copy incidents | `incidents.py` | Withdrawal, replacement, compensation and restoration. |
| Reader HTTP | `reader_views.py`, `shelf.py`, `auth_views.py` | Validated forms, private slips, account details and authentication. |
| Staff HTTP | `desk.py`, `staff_views.py`, `contact_desk.py` | Operational screens and permission-checked mutations. |
| Delivery | `reminders.py`, `outbox.py`, `ops_models.py`, `ops_views.py` | Opt-in reminders, leases/retries, receipts and worker visibility. |
| Operations | `health.py`, `production_checks.py`, `backups.py` | Readiness, deployment preflight and recovery tooling. |
| Public configuration | `site_models.py`, `site_admin.py` | Library contact details, hours and import previews. |

Views deal with HTTP, permissions, forms and messages. Shared business operations live in services and model transition methods so the staff desk and reader interface follow the same lending rules.

## Data model

`Book` describes a catalogue edition. It contains a textual author, language, genre, optional canonical ISBN and edition description. `BookCopy` represents one physical item, with its own barcode, location and status. Multiple copies can belong to the same book.

`Loan` begins as a reservation and later becomes a physical loan. `return_date` closes either state; `picked_up_at` distinguishes an actual handover from an uncollected reservation. `close_reason` distinguishes cancellation, expiry, replacement and incident resolution. This retains one circulation history instead of moving records between reservation and loan tables.

Additional records have deliberately separate purposes:

- `ReaderProfile`: reader card, saved phone, membership status/expiry and staff verification.
- `WaitEntry`: one reader/title queue entry, ordered by arrival and optionally paused.
- `SavedBook`: the reader's personal reading list.
- `LoanEvent`: operational history recorded with supported state changes.
- `FineSettlement`: a payment or waiver against a closed loan, read-only in the interface after creation.
- `CopyIncident`: who resolved loss/damage/restoration, why, any compensation and any replacement loan.
- `ReminderPreference`: verified email opt-in and preferred message language.
- `EmailDelivery` / `SentReminder`: delivery attempts and completed reminder receipts.
- `JobRun`: scheduler completion/health information.
- `ContactMessage`: original enquiry plus a separate staff status and note.
- `DiscoveryCacheEntry` / `DiscoveryProviderState`: disposable bounded metadata, leases and shared upstream cooldown.
- `ExternalSavedBook`: a reader's saved external metadata snapshot; it is not a local edition or copy.
- `AcquisitionRequest`: a requested title, review status and optional matched local edition.

## Circulation invariants

### A physical copy has at most one open loan

A conditional unique database constraint covers `Loan.copy` while `return_date IS NULL`. Reservations and loans both occupy a copy. The application also locks rows before changing their state and updates the loan, copy and event within one transaction.

### Borrowing limits apply across titles

Competing reservations lock a title row and acquire a `HolderLock` for the member identity, or for a guest phone identity. The holder lock serializes checks across different titles, so two concurrent requests cannot each observe a spare borrowing slot and exceed the cap.

`check_borrower()` combines duplicate-title and active-count checks with membership policy. Staff verification, suspension, expiry and optional debt/overdue restrictions are shared with desk checkout. Pickup rechecks eligibility because a membership may have changed after reservation.

PostgreSQL row-lock behavior is exercised by separate concurrency tests. SQLite's immediate write transactions serialize writers; a passing SQLite run does not establish PostgreSQL concurrency behavior.

### Waiting readers keep priority

When a title has active waiting entries, direct reservations are refused. Allocation selects an available copy and processes the first eligible entry. A reader who has reached a limit or otherwise becomes ineligible is paused; they can rejoin when eligible. A copy release schedules allocation after the current transaction commits. The periodic job also processes available copies with waiting readers.

### Handover starts the loan clock

A reservation has a pickup deadline. Confirming pickup establishes the actual return date relative to the handover time. A current, nonoverdue loan can be renewed once when there is no active queue for that title. A repeated return, cancellation or pickup does not perform the same state transition twice.

## Accounting and incidents

Overdue fines are calculated while a book is out and assessed when it is returned or resolved through an incident. Compensation is a separate loan amount. A payment or waiver does not replace either assessment.

The settlement service locks the loan, validates the amount, checks the remaining balance and inserts a receipt using a unique idempotency key. A repeated request with the same key and values returns the existing receipt. Reusing the key for another transaction is refused. Concurrent payments serialize on the loan lock.

Only closed loans can be settled. Waivers require a reason. Database constraints reject nonpositive settlement amounts and invalid settlement kinds. Once receipts or incident history exist, the admin/model validation locks borrower identity and the assessed fine, preserving who the history belongs to. Compensation and original submitted enquiry text are not editable through ordinary staff forms.

An incident locks the title, active loan and affected copy. A lost/damaged copy remains withdrawn after its loan is closed. Compensation can only be assessed for a book actually handed to a reader. An affected reservation may receive an available replacement copy without changing its pickup deadline. Restoration is allowed only for a withdrawn copy with no open loan.

Payments are bookkeeping records for money handled elsewhere. The system does not charge a bank card, issue tax invoices, reconcile bank statements or process refunds.

## Access and request handling

Staff routes require both staff membership and specific Django permissions. Viewing loans does not grant permission to return them, record money, change readers or retry deliveries. State-changing reader and staff actions use POST and Django CSRF protection.

A slip's UUID is not sufficient authorization. A member must own the loan; a guest must have its token in the creating browser session. Replacement slips can trace ownership back through recorded replacement incidents, with a bounded walk and cycle detection. Appropriately permitted staff can view private slips.

Authentication uses Django's password handling and validation. Login/reset/signup and borrowing quotas store keyed identifiers rather than raw network/mailbox identifiers in throttle rows. Password fields preserve leading and trailing spaces. These controls complement deployment protections; they are not an identity-verification service for guest phone numbers.

## Delivery boundary

Business transactions queue notices rather than holding circulation locks during SMTP. The worker claims an `EmailDelivery` row under a short transaction and lease, sends outside the transaction, then records the result. It verifies current opt-in, address and loan eligibility before sending.

Deduplication keys and receipts suppress normal repeated scheduling. A stable Message-ID aids investigation. They cannot make external delivery atomic with the database: acceptance followed by a failed acknowledgement or commit can produce a duplicate on retry. The application records failures/uncertainty, uses a bounded automatic retry budget, and exposes an explicit manual retry action.

Verification and password reset retain their request-based delivery paths. Contact replies are prepared as mailto links and are not sent by Folio. See [operations](DEPLOYMENT.md#scheduler-email-and-health) for the exact retry behavior and monitoring commands.

## Import boundary

CSV parsing validates limits, column names, required metadata, language/genre values and ISBN checksums. A preview stores the proposed changes, source metadata, owner, expiry and a fingerprint of matched catalogue records. Uploading a file alone does not apply it.

Application is a separate staff POST inside a transaction. It locks the import and matched records, checks that the reviewed state still matches, and then applies all rows. Nonempty ISBNs have a unique database constraint. Existing copies and loans are preserved; requested copy totals can add stock but do not delete it. Ambiguous matching records require a corrected catalogue or a new preview.

## Frontend and query design

Django templates provide the authoritative page content and form behavior. Small JavaScript files enhance catalogue updates, display preferences, navigation and pending form state. Filters remain expressible in URLs, and the catalogue supports a normal form submission without JavaScript.

Quick previews reuse server-rendered book and reservation components inside a native dialog. Links retain full-page destinations. Closing restores focus to the triggering card, and browser Back closes the preview before navigating away. Save and reservation forms request JSON when enhanced; ordinary POST requests retain redirects and form errors. Only a successful server response produces a confirmation or changes the visible saved state.

The account has an overview and explicit current-loan, saved, requested, history and profile sections. Returning from an action accepts only a validated same-origin destination. Personalization fetches saved IDs for the visible cards in one query.

Lists use pagination, `select_related`, prefetching and grouped counts where appropriate. Search normalizes words and provides case-aware handling for SQLite and PostgreSQL. This is substring search over the catalogue; it is not a full-text search service or a benchmarked large-scale search engine.

## External catalogue boundary

Open Library search is isolated from physical circulation. The adapter uses one fixed HTTPS endpoint, a field whitelist, strict IDs, literal query terms, response limits and a bounded timeout. It generates source and cover links from validated identifiers. It never accepts a client-provided URL for server fetching.

Cache misses claim a database-backed global lease in a short transaction. HTTP runs after that transaction ends. Completion updates the cache and releases the lease. Other workers return a retryable result while a request is in flight or the shared pacing/cooldown window is active. Cache hits require no outbound request or cache write. A search warms up to 24 work records in a bulk operation so previews normally read the same metadata locally.

Successful writes enforce a capacity limit, and `library_tick` also removes unusable metadata. Expired-but-usable results can be served with an explicit stale label if the provider is unavailable. No background job downloads the external catalogue. A catalogue requiring substantially higher traffic should move to an appropriate licensed/bulk-data search infrastructure rather than increase API polling; see [the source policy and actual defaults](DISCOVERY.md).

External saves and acquisition requests use separate durable records and per-reader quotas. Provider metadata is obtained before taking mutation locks. Repeated requests are deduplicated. Staff decisions require permissions and a revision check; fulfilling a request requires an existing local book. The database rejects a fulfilled request without that link. Staff notes do not enter reader contexts. Neither a save nor a title request creates local stock or a reservation.

## Verification and operational limits

Tests cover state transitions, permissions, validation, throttling, accounting, incidents, import review, email behavior and backups. PostgreSQL-specific tests cover competing reservations, per-reader limits, staff edits and settlements. The browser script runs complete journeys against an isolated temporary database. CI also contains a container smoke job. Consult the release verification report for results actually obtained for a particular archive.

The operational event table is not a tamper-proof compliance log. Earlier historical records are not backfilled automatically, and administrative changes have Django's separate admin history. Superuser/database access remains powerful. Backup checksums verify archive contents, but database and media recovery are not one cross-resource transaction.

The current model targets one library workspace. Multi-branch transfers, structured contributors/works, MARC integration, online payments and demonstrated high-availability/load guarantees are outside the current implementation.
