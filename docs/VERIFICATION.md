# Folio 5.0 · Design release verification

Validation date: **11 December 2026**. This release rebuilds the visual architecture of Folio after the user's animation reference study. It retains the real Django application, unified search and circulation workflows. There is no React dependency or frontend build step.

## What changed

The homepage is an asymmetric reading desk: a strong two-line headline and immediate search sit beside three actual catalogue books. Selecting a cover brings it forward and changes the caption. Activating the selected cover opens the book inspector. Mouse, keyboard and touch alternatives are available; there is no autoplay. The scene uses CSS perspective and native browser animation.

Neutral smoked ink, warm ivory and one terracotta accent replace the green panels. Covers are no longer boxed inside coloured card surfaces. The default catalogue is a compact index of rows, with a persistent grid option. Search scopes and filters remain distinct from the results. A right-side inspector on desktop becomes a bottom sheet on mobile, retaining the selected result's context and private reader actions.

The reader account is an agenda of current books, pickup deadlines and due dates. Totals and navigation are compact; profile settings and supporting information do not compete with the next action. Staff and authentication screens share the same rebuilt design system. English and Armenian remain supported, along with a persistent optional light theme.

The common motion layer now has masked semantic headline lines, one-time observer-driven reveals and cover continuity into the inspector. Cancellation cleans up temporary layers and restores hidden destination covers. Reduced-motion users receive settled content, usable controls and ordinary scrolling. The search and forms remain available without waiting for decorative movement.

See [DESIGN.md](DESIGN.md) for the reference study, motion values, interaction rules and code map. No third-party example code or animation asset was copied.

## New verification for 5.0

| Check | Observed result |
| --- | --- |
| Full Django suite on SQLite | 458 tests: 443 passed, 15 PostgreSQL-only skips; 78.531s; no failures/errors |
| Core browser workflows | 13 groups passed |
| External catalogue and persistence browser workflows | 9 groups passed |
| Search/history/theme/browser experience | 13 groups passed |
| Portable design gate | 12 screen states and 2 real rendered book-selection sequences; keyboard, focus, reduced motion and navigation boundary checks passed |
| Supporting account/auth/help/detail/staff layouts | 36 page/language/width cases, no observed horizontal overflow or JavaScript errors |
| Motion lifecycle | 19/19 checks passed, including interruptions and cover cleanup |
| Armenian | 839 active entries; zero untranslated/fuzzy entries or placeholder mismatches; compiled and format-checked |
| Production HTTP/static | 25/25 passed with two real Gunicorn workers and WhiteNoise manifest assets |
| Code/configuration checks | Python/JavaScript syntax, Ruff, Django checks and migration drift passed |

The complete database suite was rerun after replacing a brittle test's reference to a removed CSS comment with the actual responsive block. Browser assertions retained their workflow checks; the intentional language-badge move changed its selector from `.art-label` to `.card-language`. A 320px Armenian heading overflow and insufficient light-theme small-print contrast were corrected and rechecked. The navigation script now matches the CSS breakpoint at 900px; the design gate covers 880, 900 and 901px.

The functional browser suites use deterministic cached external records and block provider requests. They test search behavior, explicit submission, local suggestions, out-of-order responses, Back/Forward, saves/undo, real reservations, private slips, reader/staff permissions and no-JavaScript fallbacks. They do not claim current Open Library holdings or uptime.

The design gate captures browser compositor frames and requestAnimationFrame geometry during real interactions. It does not synthesize a transition or substitute animation-call counts for visible motion. Intermediate and settled frames were reviewed for continuity, clipping and readable text. Captures cover desktop and an emulated touch/mobile viewport; this is not a physical-device or frame-rate benchmark. Images are reproducible with the included script and are not bundled into the source archive.

Sampled text contrast met the appropriate 4.5:1 normal-text or 3:1 large-text threshold in both themes. The report records each sample; this is useful checking, not a complete accessibility certification.

## Production asset check

The HTTP gate used `DEBUG=False`, `DEMO_MODE=False`, two real Gunicorn workers, a temporary database and WhiteNoise manifest storage. Both new homepage files, `home.css` and `home-desk.js`, were present in the manifest, referenced by their hashed URLs, and served with HTTP 200, the correct MIME type and immutable/nosniff headers. It also checked HTTPS redirection, secure cookie and response headers, readiness and representative catalogue/preview/error paths. Forwarded HTTPS simulated a trusted reverse proxy; this was not a public TLS deployment. External connection attempts: zero.

The final one-value navigation-breakpoint alignment was verified in the portable browser gate and fresh archive. The production serving check establishes the asset mechanism and page behavior; it is not a claim that a hosted deployment was performed.

## Historical checks are labelled separately

The prior 4.0 PostgreSQL matrix, live Open Library probe and 10,000-title scale exercise are retained in `VERIFICATION_4.0.md`, `verification-results-4.0.json` and `discovery-live.json`. They were not rerun for this visual release and their timings/counts are not presented as new measurements. The provider/circulation architecture remains the existing tested implementation; only the provider version identifier changed to `Folio/5.0`.

External metadata is bounded and cached; no complete book database or book-file collection is downloaded into the project. Local reservations still use physical copies, while external reading links open the selected edition at the source. Formats and availability remain controlled by that source.

## Fresh archive

The archive was extracted into a new temporary directory. Migration, demo seeding, generated demo-account setup, Django checks, migration-drift checks and the circulation audit all passed. Actual HTTP checks covered the homepage, all/local/online scopes, progressive search, local suggestions, preview, login and new assets. Armenian rendering used the compiled catalogue. The fresh demo contained 25 titles, 75 copies and 3 accounts.

Code/asset payload SHA-256: `dfaba1d4bc1278706d84e5e42d723aec707b9599b733cd45908b49f45e1a5e3c`. The final archive is checked against that fingerprint after documentation/evidence is updated. No local database, environment secret, virtual environment, generated static directory or test screenshot is included.

## Reproduce

Use Python 3.12 or later. Install the development requirements and Chromium, then run:

```sh
python manage.py test --noinput
python scripts/browser_smoke.py --screenshots /tmp/folio-smoke
python scripts/browser_discovery.py --screenshots /tmp/folio-discovery
python scripts/browser_experience.py --report /tmp/folio-experience.json
python scripts/browser_design.py --artifacts /tmp/folio-design
```

The design runner can include the other three suites with `--functional`. It creates its own temporary database and demo accounts. Use `FOLIO_BROWSER_EXECUTABLE` only when choosing a known local Chromium executable. FFmpeg is optional for a local motion clip.

On Windows, extract the complete archive into a normal folder, run `start_windows.cmd`, keep the terminal open and visit `http://127.0.0.1:8000`. The launcher creates the local environment/database and prints generated demo passwords on first setup. Python 3.12 or later is required. Its launcher was inspected and retained; native Windows execution was not performed in this Linux environment. Do not overwrite an existing installation's database or environment settings with an empty demonstration setup.

## Limits of this verification

The new run used Python 3.12.16, Django 6.1.4 and headless Chromium 156.0.8078.79 through Playwright 1.62.0. Firefox, Safari, physical touch devices, native Windows, public hosting/TLS, external SMTP, the complete Docker/Caddy stack, hosted CI and concurrent production capacity were not exercised here. Deployment instructions and CI configuration are supplied; their presence is not evidence of a live institutional deployment.
