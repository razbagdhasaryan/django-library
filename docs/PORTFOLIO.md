# Presenting Folio

## Project description

Folio is a full-stack library workspace built with Django, PostgreSQL and a responsive, server-rendered interface. It covers the full path from discovering a title to reserving a physical copy, confirming pickup, renewing and returning it. Staff can manage readers, resolve copy incidents, record payments/waivers, review catalogue imports and inspect delivery operations.

External discovery adds a second path: find an Open Library record, open a public edition at the source, save it or request a physical edition for staff review. The integration keeps external metadata separate from stock and uses a shared bounded cache, request pacing and explicit outage states.

The interface uses an interactive reading desk on the homepage, an index-style catalogue, a book inspector and a reader agenda. It uses Django templates, CSS and native JavaScript, with local fonts, reduced-motion handling and usable no-JavaScript forms. The design browser script captures actual motion frames and checks focus, reduced motion and responsive navigation.

The strongest engineering decisions are the ones that preserve a consistent record when actions overlap: database constraints, transaction-scoped locks, shared borrowing rules, idempotent settlements, reviewed imports and a durable outbox with explicit delivery uncertainty.

## Concise CV wording

> Built a library management application with a bilingual catalogue, reader accounts and a permission-based staff workspace. Implemented transactional reservations, FIFO allocation and membership policies. Integrated Open Library discovery with bounded caching, shared request pacing, public-edition links and staff title requests. Added PostgreSQL concurrency tests, browser journeys, reviewed CSV import and backup/restore tooling.

Use only the portions you can explain and demonstrate. Do not attach unmeasured performance, availability or user-count claims to the project.

## Five-minute demonstration

Prepare an isolated local database, run `seed_demo` and `demo_accounts --with-activity`, and keep the reader and manager in separate browser profiles. Have the generated password ready.

| Time | Demonstration | What it shows |
| --- | --- | --- |
| 0:00–0:45 | Select a book on the reading desk, open its inspector, then search the responsive catalogue. | A coherent public product and accessible form-based navigation. |
| 0:45–1:30 | Save a phone number, reserve a book and open its private PDF slip. | A real workflow tied to a physical copy and reader identity. |
| 1:30–2:15 | Search the reader from the staff desk and confirm pickup; show the reader's return date. | Permissions and the distinction between reservation and actual lending. |
| 2:15–3:15 | In the demo only, record a copy loss with compensation, then a partial payment and reasoned waiver. | Consistent inventory, separate accounting records and a zero remaining balance. |
| 3:15–4:00 | Upload a tiny CSV and stop at the review screen before applying it. | Validation, deliberate changes and protection of existing history. |
| 4:00–5:00 | Open Operations, show the architecture document and one concurrency test. | Handling failures, recovery and concurrent use beyond the visible interface. |

For a shorter product-focused demo, use an ordinary return instead of the incident/ledger path. For a backend interview, demonstrate two competing requests for the last copy and explain why both an application lock and a database constraint exist.

For the discovery feature, search for a title in World catalogue, save it, open a public edition and submit a title request. Show that local copy counts stay unchanged. In a separate manager session, review the request and link it to a real local edition. Explain why global request pacing lives in the database instead of a process-local variable. Test the query before a live presentation: external availability and response times are controlled by the provider.

## Questions to be ready for

- Why is a book edition separate from each physical copy?
- How are two simultaneous requests prevented from receiving the same copy?
- Why does the per-reader limit need a lock across different titles?
- Why are payments and waivers separate from the original fine?
- What can happen if SMTP accepts a message and the process crashes before saving the receipt?
- How is an import protected against a catalogue changing after preview?
- What does a backup contain, and how would you prove it can be restored?
- How does the source request limit hold across several application workers?
- Why are a bibliographic record, a digital access link and an available physical copy different things?
- What remains usable when the external catalogue is unavailable?
- Why was a frontend framework unnecessary for these interactions?
- How do reduced motion, interrupted animations and keyboard focus behave?

## Honest scope

This is a single-library application with demonstration data. Public hosting needs real infrastructure, SMTP credentials and reviewed contact details/hours. Payment entries record money received outside the application. The outbox offers at-least-once delivery, and the activity feed is not a tamper-proof audit system. Multi-branch operations, MARC integration, card payments and measured large-scale performance are not implemented.

Present the release verification report as the evidence for checks that were actually run. The presence of tests, Docker files or CI configuration alone does not establish a successful production deployment.
