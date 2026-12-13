# Folio 4.0 · Release verification

Validation date: **10 December 2026**. This release addresses the bright, crowded interface and the local-only search dead end shown in the supplied screenshot. It retains Django and progressively enhanced JavaScript; there is no React dependency or frontend build step.

Machine-readable evidence is in `verification-results.json`. The actual provider trace is in `discovery-live.json`; browser fixture evidence is explicitly separate from it.

## What changed

The default interface uses matte charcoal surfaces, neutral text and a restrained sage accent. A persistent light-theme switch remains available. The homepage now has one search and one local shelf. Large decorative panels, repeated instructions and the oversized bright footer were removed. The catalogue has one search, three compact scopes and advanced filters that start closed unless a filter is active. Reader, staff and authentication screens share the same palette.

**All books** searches physical holdings and Open Library together. Local results appear first, followed by a separate external section. A missing local title is a short explanation with a route to broader search, rather than a dead end. **In library** retains genre, availability and sorting controls. **Read online** searches public online options and keeps that scope when filters are reset. Availability and reservations still refer to real physical copies; external metadata never creates inventory.

The local search normalizes supported language aliases and decorated ISBN-10/ISBN-13 values. Exact titles precede looser matches. Autocomplete provides at most six actual local books, with a bounded typo fallback. Arrow keys, Enter and Escape work without moving focus out of the search field. Suggestions do not contact the provider. Typing in combined or online mode does not submit a world search.

With JavaScript, homepage submission opens the local results page immediately and fetches external results separately. The transient progressive parameter is removed from the visible URL. Ordinary no-JavaScript requests still render both sections on the server. A copied progressive URL has a normal-results recovery link when JavaScript is disabled.

Native Web Animations handle staged card entry, book-preview opening/closing, cover movement when an image is available, filter expansion, mobile-menu entry and save/reservation feedback. Theme changes also transition briefly. Reduced-motion preferences bypass the nonessential JavaScript animations and minimize CSS transitions. Content remains available if motion is unsupported.

Request identity checks and abort controllers prevent older local/external responses from replacing a newer query. Opening a preview cancels pending local filtering before adding its history entry. Saves for the same book are serialized across forms; newer confirmed saved state is reapplied after delayed HTML arrives. Removing and re-saving an item inside a preview updates the underlying saved list, count and keyboard focus.

## Acceptance results

| Check | Observed result |
| --- | --- |
| Complete Django suite, SQLite | 458 tests; 443 passed, 15 PostgreSQL-only skips; 77.969s |
| Complete Django suite, PostgreSQL 17.12 | All 458 passed; zero skips/failures/errors; 92.975s |
| Focused final progressive routing check | 60 passed; no skips; 1.207s |
| Core browser journeys | 13 groups passed |
| External catalogue browser journeys | 9 groups passed |
| Search, theme, motion and history browser journeys | 13 groups passed |
| Responsive visual review | 54 page/modal cases; zero observed horizontal overflow or JavaScript errors |
| Sampled text contrast | 40 instances; minimum 4.51:1 in light and 4.87:1 in dark; each sample met its text-size threshold |
| Armenian translations | 829 active entries; zero missing/fuzzy entries; compiled |
| Production HTTP/static verification | All 23 checks passed using two real Gunicorn workers |
| Django checks, migration drift, Ruff E9/F, JavaScript syntax | Passed; no migration drift |

The complete database matrix ran before the final gated `progressive=1` homepage branch was added. That small routing change was then covered by the 60-test focused run and the final 13-group experience browser run, including ordinary no-JavaScript behavior. The reports retain this distinction; the full matrix was not claimed as a second run after that change.

Runtime: Python 3.12.16, Django 6.1.4, Gunicorn 27.0.1, Playwright 1.62.0, Chromium 156.0.8078.79 and PostgreSQL 17.12. Databases and browser servers were isolated and temporary. PostgreSQL used TCP. No configured institution database was changed by verification.

## Browser evidence and limitations

The existing smoke journeys exercise search/pagination, mobile navigation, registration and profiles, reader saves, reservations and private PDFs, pickup/renewal/return, staff permissions, payments/waivers, damaged copies, reviewed CSV import/export, contacts, Armenian screens and no-JavaScript forms.

Discovery journeys exercise external pagination, preview/source links, durable saved titles and acquisition requests, staff fulfilment against a real local title, private reader state, real CSRF rejection, provider errors, retry, local reservation previews and no-JavaScript persistence.

The final experience run additionally holds responses deliberately to verify that local results are visible before the provider completes and that stale responses cannot overwrite a new query. It checks exactly one world request for an explicit combined query and none while typing, initial ArrowUp/Down behavior, preview focus, query/scope/modal Back behavior, unsave/undo/remove persistence, theme persistence and visible keyboard focus. Real finite preview animations were observed at 280ms and 260ms; a reduced-motion context recorded zero nonzero Web Animations.

Browser provider results are controlled cache fixtures, and outbound browser requests are blocked. Those tests establish application behavior and persistence, not Open Library uptime or the current number of books. Responsive checks cover English at 1440/390px and Armenian at 1440/768/390/320px; the experience gate also checks 320/390/768/1440px. The contrast sample is useful verification, not a comprehensive accessibility certification. Firefox, Safari and native touch devices were not exercised here.

## Live query from the supplied screenshot

Exactly **two upstream requests** were made through the actual provider and shared cache, outside database transactions:

| Request | Actual response |
| --- | --- |
| `friedrich nietzsche` | 24 normalized records on page one; provider reported 13,209 matches; 8.206s |
| Same query with public-edition filter | 24 normalized records on page one; provider reported 526 matches; 5.680s |

Returned examples included *Jenseits von Gut und Böse*, *Also sprach Zarathustra*, *Der Antichrist* and *Zur Genealogie der Moral*. These source counts describe matches for that query at the time of the probe. They are not a claim that all matches are unique works authored by Nietzsche, or a guarantee of future availability.

Repeating the successful query, opening its warmed first work and rendering the combined page each required **zero additional upstream calls**. Physical title/copy counts stayed unchanged. All 24 filtered results supplied canonical selected-edition Open Library links. The probe validated source metadata and link construction; it did not download or read every edition. Formats and final access remain controlled by the source, and can include text, scans or audio.

The observed cold response time is the reason homepage search now uses progressive loading. A cold provider request is not promised to be instant. The normal configuration uses a ten-second socket timeout with response/deadline checks; connection phases can make wall time longer. Errors expose retry, and cached results can be shown with a stale-source notice.

## Traffic and storage boundaries

The catalogue requests at most 24 external records per page. Blank searches and local suggestions make no provider request. Search results warm their work previews in bulk. The default fresh-cache lifetime is 12 hours, the stale fallback is at most seven days and the cache is capped at 1,500 entries. A shared database lease permits one in-flight upstream request and at least one second between requests. Failure cooldown prevents immediate repeated upstream attempts. Full book files are not copied to the application server.

These controls bound ordinary discovery traffic; they do not make a hosted service unlimited or free of load. Open Library publishes its [API usage policy](https://openlibrary.org/developers/api), [search documentation](https://openlibrary.org/dev/docs/api/search) and [cover documentation](https://openlibrary.org/dev/docs/api/covers). Provider identification defaults to `Folio/4.0`; a hosted operator should configure the monitored contact address described in `DISCOVERY.md`.

## Local catalogue scale exercise

A temporary SQLite database contained 10,000 synthetic titles, 30,000 copies, 20,000 available copies, 400 author names, nine languages and 15 genres. Each case used two warm-ups and five measured requests. The script explicitly selects local scope and disables external discovery, including when the default application scope is combined.

| Request | Median | SQL queries |
| --- | ---: | ---: |
| Homepage | 96.3 ms | 9 |
| Local catalogue, first page | 38.6 ms | 6 |
| Broad local title search | 72.2 ms | 6 |
| Specific local title | 46.9 ms | 6 |
| Uppercase Armenian title | 43.3 ms | 6 |
| ISBN | 9.7 ms | 6 |
| Combined filters and year sort | 19.2 ms | 6 |
| Title sorting | 43.1 ms | 6 |
| Local catalogue page 400 | 47.9 ms | 6 |
| Local author suggestions | 30.7 ms | 1 |
| Bounded typo suggestions | 31.3 ms | 2 |

All requests returned HTTP 200. Local autocomplete returned one to six real synthetic records; its typo path examines at most 200 candidates. These are serial, in-process Django Client measurements with SQL instrumentation. They exclude network latency, browser rendering, concurrent users, a large loan history and PostgreSQL production capacity. Reproduce with `python scripts/catalogue_scale.py --output benchmark.json`.

## Production serving and distribution

The production HTTP gate used DEBUG=False, DEMO_MODE=False, a temporary SQLite database, two real Gunicorn workers and WhiteNoise manifest assets. It checked actual loopback HTTP responses, configured contacts/readiness, HTTPS redirect and secure headers/cookies with a simulated trusted proxy, public/partial/preview error states and immutable hashed CSS/JavaScript, including the new motion module. External provider connections were blocked in this gate.

A fresh extraction of the distribution archive passed migration, catalogue seeding, demo-account setup, Django checks, migration-drift checks and the circulation audit. Actual local HTTP requests returned the expected responses for the homepage, all/local/online scopes, a progressive query, a local book preview, login, suggestions and static JavaScript. Compiled Armenian rendering was checked. The fresh database contained 25 titles, 75 physical copies and 3 demo accounts.

The code and asset payload fingerprint of that tested extraction is `ebb7436d464d179c2f73386e89d2a478b2899c7e43d7b46ed564cb3de4168cce`. The final ZIP is checked against that fingerprint after updating only documentation and verification metadata. No database, environment secrets, virtual environment, generated static directory or test screenshots are shipped.

For Windows, extract the complete archive into a normal folder and run `start_windows.cmd` using Python 3.12 or later. The launcher creates a virtual environment, installs pinned dependencies, migrates/seeds the local database and prints generated demo credentials. Keep its terminal open and visit `http://127.0.0.1:8000`. Existing demo passwords are preserved on later launches. The launcher retains its CRLF format, version check and refusal to prepare a non-demo/non-SQLite installation. Native Windows execution was not performed in this Linux environment.

The browser experience script is now included in the existing CI browser job. Hosted CI, public deployment/TLS, the complete Docker/Caddy stack, external SMTP delivery and concurrent production capacity were not executed here. The release includes deployment instructions, but the local tests do not establish a live institutional deployment. Historical database/media recovery drills remain separately labelled in `VERIFICATION_3.0.md`; their old timings are not presented as new runs.
