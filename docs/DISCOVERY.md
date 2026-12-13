# World catalogue and reading links

Folio 5.0 searches Open Library alongside the library's own catalogue. Open `/explore/` and submit a title, author or ISBN: the default `source=all` shows local and external results in separate sections. `source=local` restricts the view to real library holdings. The **Read online** scope opens world search with the public-reading filter. Opening any catalogue without a query makes no upstream request. A world-catalogue result is external bibliographic metadata: discovering, saving or requesting it never creates a local `Book`, physical copy, reservation or loan.

Local titles continue to use the existing circulation workflow. World titles open `/discover/books/<work_id>/`, where readers can save the title, follow the source's reading options or ask the library to acquire it.

## Source and online reading

The server fetches the [Open Library Search API](https://openlibrary.org/dev/docs/api/search), including selected-edition metadata. Work detail lookups use the same fixed endpoint with a validated work ID. Queries are literal words; readers cannot submit arbitrary Solr expressions or fetch URLs. Redirects to another endpoint are rejected. Responses are bounded to 1 MiB and normalized before caching.

Reading buttons are conservative:

- A direct reading-options link is created only when the selected edition has a valid edition ID and Open Library marks that edition `public`.
- The link opens the canonical Open Library edition page. Folio does not invent an Internet Archive BookReader URL: an archive identifier can refer to formats other than a text scan.
- A work-level availability flag alone does not create a direct reading link. `borrowable`, `printdisabled`, missing and unknown access values are not treated as unrestricted public reading.
- The provider's page determines the formats and access currently available. Cached metadata can be older than that page.

Folio does not host, download or redistribute book contents. Source pages and cover URLs are derived from validated Open Library identifiers. Covers are loaded by the reader's browser from `covers.openlibrary.org`; they are not copied into the local media collection. The server needs outbound HTTPS access to `openlibrary.org` for fresh searches.

## Search and cache boundaries

The combined search renders local results first. A partial `source=all` response provides a separate `remote_url`; the browser loads that world-search response only after the reader submits a query or changes scope. Local and external pagination stay independent. An unavailable source leaves the local results usable and explains the external failure separately.

With JavaScript and Fetch available, the homepage form adds a transient `progressive=1` flag. That full-page request renders local results and an external pending state without calling the provider. The catalogue starts one world request and removes the flag from the visible URL with `replaceState`. A standard full-page request, including the ordinary homepage form without JavaScript, still returns both sections server-side. A copied flagged URL opened without JavaScript offers a canonical results-page link, so it does not leave the reader at a permanent loading message.

`/explore/?suggest=1&q=…` returns at most six title/author suggestions from the local database. Suggestions do not fetch external metadata. The combobox supports Arrow keys, Escape and Enter; a highlighted suggestion opens that local book's preview, while Enter without a highlighted suggestion submits the query. Typing in combined or world mode does not trigger a world search; local mode retains its short live-filter delay. The browser cancels superseded requests and checks request identity before applying a response, so a slow older query cannot relabel newer results.

An empty local search offers a broader-search link with the same query. Author searches such as `Friedrich Nietzsche` use real provider responses in normal operation; no author-specific catalogue records or invented holdings are injected by the application.

Searches accept 2–120 characters, at most 16 words, a supported language and pages 1–200. Results contain up to 24 works per page. The 200-page boundary limits browsing for one query to 4,800 result positions; it is not a claim about the size of Open Library. Narrow the query or language when a result set is larger.

`discovery_cache.py` stores disposable metadata in `DiscoveryCacheEntry` and coordinates provider requests through a shared database row in `DiscoveryProviderState`. All web workers using that database share the same gate. Only one provider request is in flight, with a minimum one-second interval. A competing request returns a busy/retry response instead of sleeping in a web worker.

Fresh cache hits do not update rows. Cache misses acquire a short lease, leave the database transaction, fetch once, and then store normalized metadata. A cold lookup inside an already-open database transaction refuses to start network I/O. Search responses also warm their individual work-detail entries, avoiding one extra provider request for every result card.

Work previews share one cached snapshot across search filters. While that snapshot is fresh, a newly found public edition upgrades a record without a public reading option; a later search selecting a nonpublic edition does not remove the known public option. A positive search result also replaces a cached “not found” result. This makes the preview a work-level view of the best public option currently known to that cache entry. Its edition or language can differ from the search card's selected edition: use the card's direct **Open online** link for that particular selection. Cache expiry or eviction can require a new lookup, and the provider always determines current access.

The default freshness period is 12 hours. Usable metadata may be shown for up to seven days from its last fetch when the source is busy or unavailable; the interface identifies this as saved information. A failed lookup is not converted into a successful empty search. Rate-limit responses honor `Retry-After` and set a shared cooldown. Provider failures do not disable local catalogue or circulation pages.

The cache has a default cap of 1,500 entries. Writes prune unusable or oldest unleased entries. `library_tick` also prunes the cache; it does not crawl or bulk-download the external catalogue. Cache rows are separate from personal saved titles and acquisition decisions, so pruning does not erase those records.

## Saved titles and acquisition requests

An authenticated reader can save a world title from the catalogue or its detail page. The server obtains the provider's normalized record and stores a bounded snapshot: canonical work ID, title, up to eight authors, first publication year, cover ID and availability label. It ignores client-supplied titles, authors, links, account IDs and availability claims. Reading URLs are not stored in personal snapshots; opening a saved title resolves the work through the current discovery page.

The saved list defaults to 200 titles per reader. Saving twice is a no-op, and removal is limited to the current reader's list. Saved external titles and their four-item overview preview are available in the account alongside existing local saved books. Full lists use pages of 12.

“Request this title” creates an `AcquisitionRequest`, not a purchase or a reservation. Defaults are 20 new requests in a rolling 24-hour window and 20 requests still pending or under review. One reader/work pair has one request across its history. Repeated submissions return that record without consuming another quota slot. Staff can reopen a terminal decision for review.

Provider lookups happen before the write transaction. Per-reader database locking makes the final uniqueness and quota checks atomic, including simultaneous submissions. These actions send no external email.

## Staff review

After migrations, run `python manage.py setup_roles` to include the acquisition permissions in the manager group. `/desk/requests/` requires staff status and `core.view_acquisitionrequest`. Decisions additionally require `core.change_acquisitionrequest`.

The queue supports status filters and title, work-ID or reader search. It offers a bounded batch of possible local-title matches. A suggestion is not an automatic acquisition or catalogue import; staff must choose an existing local title before marking a request fulfilled.

| Status | Meaning and permitted next step |
| --- | --- |
| `pending` | New request; review, fulfil or decline it. |
| `reviewing` | Staff are considering it; return to pending, fulfil or decline it. |
| `fulfilled` | Linked to an existing local catalogue title; reopen for review before changing the decision. |
| `declined` | Not being acquired; reopen for review before changing the decision. |

Each change records the acting staff account, time and revision. A stale form cannot overwrite a different newer decision, while repeating an identical submission is harmless. Internal staff notes stay out of reader-facing request history. Readers see their own status and any fulfilled local-title link.

A fulfilled request protects its linked catalogue record from deletion. Reopen and unlink the request before removing that record. Acquisition history remains after a reader account is deleted, with the member reference cleared; personal saved titles are deleted with the account. Django admin provides inspection rather than an alternative editing path around the review workflow.

## Configuration

Set these in the web and worker environment. No Open Library API key is required by this client. Use a recognizable application name and a monitored contact address for the provider request headers.

| Setting | Default | Behavior |
| --- | --- | --- |
| `DISCOVERY_ENABLED` | `True` | Allows new provider fetches. Fresh or usable stale cache entries may still be displayed when disabled. |
| `DISCOVERY_USER_AGENT` | `Folio/5.0` | Application identifier sent with metadata requests. |
| `DISCOVERY_CONTACT_EMAIL` | Empty | Optional valid contact address added to request identification headers. |
| `DISCOVERY_TIMEOUT_SECONDS` | `10` | Provider network deadline configuration, bounded to 1–10 seconds. |
| `DISCOVERY_MIN_INTERVAL_SECONDS` | `1.0` | Shared provider spacing, bounded to 1–60 seconds. |
| `DISCOVERY_CACHE_TTL_SECONDS` | `43200` | Freshness duration, bounded to 6–24 hours. |
| `DISCOVERY_STALE_MAX_SECONDS` | `604800` | Maximum age of usable saved metadata; at least the freshness duration and capped at 30 days. |
| `DISCOVERY_CACHE_FAILURE_TTL_SECONDS` | `60` | Failure cooldown, bounded to 5–3,600 seconds; a provider's longer retry instruction takes precedence. |
| `DISCOVERY_CACHE_MAX_ENTRIES` | `1500` | Shared metadata entry cap, bounded to 1–10,000. |
| `EXTERNAL_SAVED_LIMIT` | `200` | Maximum saved world titles per reader. |
| `ACQUISITION_DAILY_LIMIT` | `20` | New requests per reader in a rolling 24 hours. |
| `ACQUISITION_OPEN_LIMIT` | `20` | Pending and reviewing requests per reader. |

Zero disables an individual saved/request quota; keep positive limits on a public deployment. Provider pacing and response-size limits remain enforced independently.

## Verification

Run `python manage.py test core.test_discovery_provider core.test_discovery_actions core.test_discovery_views`. The tests mock external responses and cover identifier and query validation, reading-link classification, cache failure/cooldown behavior, metadata trust boundaries, quotas, permissions, CSRF, safe redirects, request decisions and pagination. View tests also check the local and external catalogue boundary, previews, private reader state and the physical reservation workflow. PostgreSQL additionally exercises simultaneous provider claims and simultaneous acquisition requests. The normal complete Django suite also covers the existing lending, payments and account features.

`scripts/browser_experience.py` exercises progressive homepage search and its no-JavaScript fallback, combined search, keyboard suggestions, stale-response races, Back navigation, saved-row undo, theme persistence and normal/reduced motion. It seeds clearly identified provider fixtures into the real cache and disables new provider HTTP; those fixture result counts do not claim current Open Library coverage. `scripts/browser_discovery.py` separately checks saved titles, requests, staff decisions and reservations through real browser sessions. See README for installation and commands.

For a manual smoke check, search a title, save it, request it, sign in as a manager and move the request through review. Fulfil it only after choosing a real local catalogue record. Verify that local stock counts are unchanged by discovery actions. Test an unavailable provider with a warm cache and with a cold query: the former should disclose saved information, and the latter should offer a retry and access to local books.
