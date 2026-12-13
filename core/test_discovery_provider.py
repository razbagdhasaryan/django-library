import io
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from unittest import mock, skipUnless
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from django.db import DatabaseError, connection, connections, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from . import discovery_cache as cache
from . import discovery_provider as provider
from .discovery_models import DiscoveryCacheEntry, DiscoveryProviderState


def record(number=1, access="public"):
    return {
        "key": f"/works/OL{number}W", "title": f"Book {number}",
        "author_name": ["First Author", "Second Author"], "first_publish_year": 1813,
        "cover_i": 12345, "edition_count": 20, "ebook_access": access,
        "language": ["eng", "rus"], "first_sentence": ["A first sentence."],
        "editions": {"docs": [{
            "key": f"/books/OL{number}M", "ebook_access": access, "language": ["eng"],
            "ia": ["recording_librivox"],
        }]},
    }


def search_payload(count=1):
    return {
        "books": [provider.normalize_book(record(number)) for number in range(1, count + 1)],
        "total": count, "page": 1, "page_size": 24, "has_next": False,
        "max_page": 200, "truncated": False, "query": "A book", "language": "", "readable_only": False,
    }


class Response(io.BytesIO):
    def __init__(self, body, url, headers=None):
        super().__init__(body)
        self.url = url
        self.headers = headers or {"Content-Type": "application/json"}

    def geturl(self):
        return self.url


class ProviderTests(SimpleTestCase):
    def test_search_is_one_request_with_a_bounded_field_whitelist_and_page_size(self):
        response = {"docs": [record(number) for number in range(1, 30)], "numFound": 100}
        with mock.patch.object(provider, "_request", return_value=response) as request:
            result = provider.search_books("A book", 2, "fra", True)
        request.assert_called_once()
        params = request.call_args.args[0]
        self.assertEqual(params["limit"], 24)
        self.assertEqual(params["page"], 2)
        self.assertEqual(params["lang"], "fr")
        self.assertIn("language:fre", params["q"])
        self.assertIn("ebook_access:public", params["q"])
        self.assertNotIn("*", params["fields"])
        self.assertNotIn("availability", params["fields"])
        self.assertEqual(len(result["books"]), 24)
        self.assertTrue(result["has_next"])

    def test_expensive_solr_input_is_only_literal_words(self):
        criteria = provider.normalize_search('name:(* OR *) /regex.*/ title:x^999 ~20')
        self.assertEqual(criteria["expression"], '"name" AND "OR" AND "regex" AND "title" AND "x" AND "999" AND "20"')
        self.assertEqual(provider.normalize_search("Преступление и наказание")["query"], "Преступление и наказание")

    def test_invalid_queries_pages_filters_and_ids_are_rejected_before_io(self):
        for query in ("", "a", "*:*", "x" * 121, "word " * 17, "ab\x00cd", "ab\ud800cd", None):
            with self.subTest(query=repr(query)), self.assertRaises(provider.DiscoveryValidationError):
                provider.normalize_search(query)
        for page in (0, -1, 201, "9999", "1.1", "../2", True, 1.5, None):
            with self.subTest(page=page), self.assertRaises(provider.DiscoveryValidationError):
                provider.normalize_search("A book", page)
        with self.assertRaises(provider.DiscoveryValidationError):
            provider.normalize_search("A book", language="zz")
        for work_id in ("../OL1W", "/works/OL1W", "https://evil.test/OL1W", "OL0W", "OL1M", "OL1W?x=1", "OL1W\n", None):
            with self.subTest(work_id=work_id), self.assertRaises(provider.DiscoveryValidationError):
                cache.get_book(work_id)

    def test_page_limit_does_not_offer_unbounded_crawling(self):
        with mock.patch.object(provider, "_request", return_value={"docs": [], "num_found": 50_000_000}):
            result = provider.search_books("A book", page=200)
        self.assertEqual(result["page_size"], 24)
        self.assertFalse(result["has_next"])
        self.assertTrue(result["truncated"])

    def test_selected_public_edition_uses_provider_page_even_for_audio(self):
        book = provider.normalize_book(record())
        self.assertTrue(book["readable"])
        self.assertEqual(book["read_url"], "https://openlibrary.org/books/OL1M")
        self.assertNotIn("archive.org", book["read_url"])
        self.assertEqual(book["authors"], ["First Author", "Second Author"])
        self.assertEqual(book["language_codes"], ["en", "ru"])
        self.assertEqual(book["language_names"], ["English", "Russian"])

    def test_borrowable_printdisabled_and_work_only_public_have_no_free_read_link(self):
        for access in ("borrowable", "printdisabled", "no_ebook", "unknown"):
            book = provider.normalize_book(record(access=access))
            self.assertFalse(book["readable"])
            self.assertEqual(book["read_url"], "")
        data = record()
        data["editions"] = {"docs": []}
        self.assertFalse(provider.normalize_book(data)["readable"])
        data["editions"] = {"docs": [{"key": "/books/OL2M", "ebook_access": "borrowable"}]}
        self.assertFalse(provider.normalize_book(data)["readable"])

    def test_malicious_records_cannot_supply_urls_or_invalid_utf8_to_cache(self):
        data = record()
        data.update({"title": "Good\x00title\ud800", "cover_i": "https://evil.test/image", "author_name": ["A\x00B", "x" * 1000] * 20})
        data["editions"]["docs"][0].update({"key": "/books/../../evil", "ia": ["https://evil.test"]})
        data["read_url"] = "javascript:alert(1)"
        book = provider.normalize_book(data)
        self.assertEqual(book["title"], "Good title")
        self.assertEqual(book["read_url"], "")
        self.assertEqual(book["source_url"], "https://openlibrary.org/works/OL1W")
        self.assertEqual(book["cover_url"], "")
        self.assertTrue(all(len(author) <= 160 for author in book["authors"]))
        json.dumps(book, ensure_ascii=False).encode("utf-8")
        for data in (None, [], {"key": "https://evil.test/OL1W", "title": "Bad"}, {"key": "/works/OL1W", "title": {}}, {"key": "/works/OL1W\n", "title": "Bad"}):
            self.assertIsNone(provider.normalize_book(data))

    def test_exact_work_lookup_checks_returned_identity(self):
        with mock.patch.object(provider, "_request", return_value={"docs": [record()]}) as request:
            self.assertEqual(provider.fetch_book("OL1W")["work_id"], "OL1W")
        self.assertEqual(request.call_args.args[0]["q"], 'key:"/works/OL1W"')
        self.assertEqual(request.call_args.args[0]["limit"], 1)
        with mock.patch.object(provider, "_request", return_value={"docs": [record(2)]}), self.assertRaises(provider.DiscoveryProviderError):
            provider.fetch_book("OL1W")

    @override_settings(DISCOVERY_CONTACT_EMAIL="admin@example.org", DISCOVERY_USER_AGENT="Folio/3.1", DISCOVERY_TIMEOUT_SECONDS=999)
    def test_transport_uses_only_fixed_https_endpoint_identified_headers_and_timeout(self):
        opened = []

        def respond(request, timeout):
            opened.append((request, timeout))
            return Response(b'{"docs": [], "numFound": 0}', request.full_url)

        with mock.patch.object(provider, "build_opener") as build:
            build.return_value.open.side_effect = respond
            provider.search_books("Any book")
        request, timeout = opened[0]
        self.assertEqual(urlsplit(request.full_url).netloc, "openlibrary.org")
        self.assertEqual(urlsplit(request.full_url).scheme, "https")
        self.assertEqual(urlsplit(request.full_url).path, "/search.json")
        self.assertEqual(parse_qs(urlsplit(request.full_url).query)["limit"], ["24"])
        self.assertIn("admin@example.org", request.get_header("User-agent"))
        self.assertEqual(request.get_header("Accept-encoding"), "identity")
        self.assertEqual(timeout, 10)

    def test_redirects_are_rejected_without_following_them(self):
        for url in ("https://evil.test/internal", "http://127.0.0.1/", "https://openlibrary.org/other"):
            body = io.BytesIO(b"redirect")
            with self.assertRaises(provider.DiscoveryProviderError) as error:
                provider._NoRedirect().redirect_request(None, body, 302, "Found", {}, url)
            self.assertEqual(error.exception.code, "redirect")
            self.assertTrue(body.closed)

    def test_timeout_429_malformed_and_oversized_responses_are_classified(self):
        cases = [
            (URLError("offline"), "unavailable"),
            (HTTPError(provider.SEARCH_URL, 429, "Limit", {"Retry-After": "90"}, io.BytesIO()), "rate_limited"),
        ]
        for failure, code in cases:
            with self.subTest(code=code), mock.patch.object(provider, "build_opener") as build:
                build.return_value.open.side_effect = failure
                with self.assertRaises(provider.DiscoveryProviderError) as error:
                    provider.search_books("Any book")
                self.assertEqual(error.exception.code, code)
                if code == "rate_limited":
                    self.assertEqual(error.exception.retry_after, 90)
        for body, code in ((b"not json", "invalid_response"), (b"[]", "invalid_response"), (b"x" * (provider.MAX_RESPONSE_BYTES + 1), "response_too_large")):
            with self.subTest(code=code), mock.patch.object(provider, "build_opener") as build:
                build.return_value.open.side_effect = lambda request, timeout: Response(body, request.full_url)
                with self.assertRaises(provider.DiscoveryProviderError) as error:
                    provider.search_books("Any book")
                self.assertEqual(error.exception.code, code)


@override_settings(DISCOVERY_ENABLED=True, DISCOVERY_CACHE_TTL_SECONDS=21_600,
                   DISCOVERY_STALE_MAX_SECONDS=604_800, DISCOVERY_MIN_INTERVAL_SECONDS=1,
                   DISCOVERY_CACHE_MAX_ENTRIES=1500, DISCOVERY_CACHE_FAILURE_TTL_SECONDS=60)
class DiscoveryCacheTests(TransactionTestCase):
    def setUp(self):
        self.now = timezone.now()
        clock = mock.patch.object(cache.timezone, "now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)

    def test_search_cache_hit_and_warmed_detail_use_no_more_network_or_local_stock(self):
        from .models import Book, BookCopy

        with mock.patch.object(provider, "search_books", return_value=search_payload(24)) as fetch, mock.patch.object(provider, "fetch_book") as detail:
            first = cache.search("A book")
            second = cache.search("a BOOK")
            work = cache.get_work("OL1W")
        self.assertEqual(first["status"], "fresh")
        self.assertEqual(second["status"], "cached")
        self.assertEqual(second["query"], "a BOOK")
        self.assertEqual(work["status"], "cached")
        self.assertEqual(work["book"]["authors"], ["First Author", "Second Author"])
        fetch.assert_called_once()
        detail.assert_not_called()
        self.assertEqual(DiscoveryCacheEntry.objects.count(), 25)
        self.assertEqual(Book.objects.count(), 0)
        self.assertEqual(BookCopy.objects.count(), 0)

    def test_network_runs_outside_every_database_transaction(self):
        def fetch(*args):
            self.assertFalse(connection.in_atomic_block)
            self.assertTrue(connection.get_autocommit())
            return search_payload()

        with mock.patch.object(provider, "search_books", side_effect=fetch):
            self.assertEqual(cache.search("A book")["status"], "fresh")
        with transaction.atomic(), mock.patch.object(provider, "fetch_book") as fetch:
            self.assertEqual(cache.get_book("OL1W")["status"], "cached")
            result = cache.get_book("OL100W")
        self.assertEqual(result["status"], "busy")
        self.assertEqual(result["error"], "transaction_open")
        fetch.assert_not_called()

    def test_new_public_search_upgrades_an_already_fresh_nonpublic_work_preview(self):
        initial = search_payload()
        initial["books"] = [provider.normalize_book(record(access="borrowable"))]
        with mock.patch.object(provider, "search_books", return_value=initial):
            cache.search("First search")
        self.assertFalse(cache.get_book("OL1W")["book"]["readable"])
        self.advance(2)
        with mock.patch.object(provider, "search_books", return_value=search_payload()), mock.patch.object(provider, "fetch_book") as fetch:
            result = cache.search("Second search", readable_only=True)
            preview = cache.get_book("OL1W")
        self.assertEqual(preview["status"], "cached")
        self.assertTrue(preview["book"]["readable"])
        self.assertEqual(preview["book"]["read_url"], result["books"][0]["read_url"])
        fetch.assert_not_called()

    def test_later_nonpublic_search_does_not_hide_a_fresh_public_work_option(self):
        with mock.patch.object(provider, "search_books", return_value=search_payload()):
            original = cache.search("First search", readable_only=True)
        self.advance(2)
        later = search_payload()
        later["books"] = [provider.normalize_book(record(access="borrowable"))]
        with mock.patch.object(provider, "search_books", return_value=later), mock.patch.object(provider, "fetch_book") as fetch:
            result = cache.search("Second search", language="fr")
            preview = cache.get_book("OL1W")
        self.assertFalse(result["books"][0]["readable"])
        self.assertEqual(preview["status"], "cached")
        self.assertTrue(preview["book"]["readable"])
        self.assertEqual(preview["book"]["read_url"], original["books"][0]["read_url"])
        fetch.assert_not_called()

    def test_a_new_positive_search_result_replaces_a_cached_not_found_work(self):
        with mock.patch.object(provider, "fetch_book", return_value=None):
            self.assertEqual(cache.get_book("OL1W")["status"], "not_found")
        self.advance(2)
        found = search_payload()
        found["books"] = [provider.normalize_book(record(access="no_ebook"))]
        with mock.patch.object(provider, "search_books", return_value=found), mock.patch.object(provider, "fetch_book") as fetch:
            cache.search("Newly indexed title")
            preview = cache.get_book("OL1W")
        self.assertEqual(preview["status"], "cached")
        self.assertEqual(preview["book"]["work_id"], "OL1W")
        fetch.assert_not_called()

    @override_settings(DISCOVERY_MIN_INTERVAL_SECONDS=0)
    def test_global_pacing_cannot_be_configured_below_one_second(self):
        with mock.patch.object(provider, "search_books", return_value=search_payload()) as fetch:
            self.assertEqual(cache.search("First query")["status"], "fresh")
            self.assertEqual(cache.search("Second query")["status"], "busy")
            self.advance(0.9)
            self.assertEqual(cache.search("Third query")["status"], "busy")
            self.advance(0.2)
            self.assertEqual(cache.search("Second query")["status"], "fresh")
        self.assertEqual(fetch.call_count, 2)

    def test_stale_results_survive_outage_without_extending_stale_lifetime(self):
        with mock.patch.object(provider, "search_books", return_value=search_payload()):
            cache.search("A book")
        original = DiscoveryCacheEntry.objects.get(kind="search")
        self.advance(21_601)
        with mock.patch.object(provider, "search_books", side_effect=provider.DiscoveryProviderError()) as fetch:
            stale = cache.search("A book")
            repeated = cache.search("A book")
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["books"][0]["work_id"], "OL1W")
        self.assertEqual(repeated["status"], "stale")
        fetch.assert_called_once()
        original.refresh_from_db()
        self.assertEqual(original.stale_until, self.now - timedelta(seconds=21_601) + timedelta(days=7))
        self.advance(604_800)
        with mock.patch.object(provider, "search_books", side_effect=provider.DiscoveryProviderError()):
            expired = cache.search("A book")
        self.assertEqual(expired["status"], "unavailable")
        self.assertEqual(expired["books"], [])

    def test_429_sets_a_shared_cooldown_for_other_queries_and_then_recovers(self):
        with mock.patch.object(provider, "search_books", side_effect=provider.DiscoveryProviderError("rate_limited", 90)) as fetch:
            first = cache.search("First query")
            second = cache.search("Another query")
        self.assertEqual(first["status"], "unavailable")
        self.assertEqual(first["retry_after"], 90)
        self.assertEqual(second["error"], "rate_limited")
        self.assertEqual(second["retry_after"], 90)
        fetch.assert_called_once()
        self.advance(91)
        with mock.patch.object(provider, "search_books", return_value=search_payload()):
            self.assertEqual(cache.search("Another query")["status"], "fresh")
        self.assertIsNone(DiscoveryProviderState.objects.get().cooldown_until)

    def test_not_found_is_negatively_cached_but_not_repeated_as_fact_during_outage(self):
        with mock.patch.object(provider, "fetch_book", return_value=None) as fetch:
            self.assertEqual(cache.get_book("OL987W")["status"], "not_found")
            self.assertEqual(cache.get_book("OL987W")["status"], "not_found")
        fetch.assert_called_once()
        self.advance(21_601)
        with mock.patch.object(provider, "fetch_book", side_effect=provider.DiscoveryProviderError()):
            result = cache.get_book("OL987W")
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["book"])

    def test_shared_lease_coalesces_cold_misses_and_can_recover_after_a_crashed_worker(self):
        DiscoveryProviderState.objects.create(
            lease=uuid.uuid4(), lease_until=self.now + timedelta(seconds=20), next_request_at=self.now,
        )
        with mock.patch.object(provider, "fetch_book", return_value=provider.normalize_book(record())) as fetch:
            result = cache.get_book("OL1W")
            self.assertEqual(result["status"], "busy")
            self.assertEqual(result["retry_after"], 1)
            fetch.assert_not_called()
            self.advance(21)
            self.assertEqual(cache.get_book("OL1W")["status"], "fresh")
        fetch.assert_called_once()

    def test_cache_database_failure_never_bypasses_the_global_network_gate(self):
        with mock.patch.object(DiscoveryCacheEntry.objects, "filter", side_effect=DatabaseError()), mock.patch.object(provider, "fetch_book") as fetch:
            result = cache.get_book("OL1W")
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["error"], "cache_unavailable")
        fetch.assert_not_called()

    @override_settings(DISCOVERY_ENABLED=False)
    def test_disabled_provider_does_not_fetch(self):
        with mock.patch.object(provider, "fetch_book") as fetch:
            result = cache.get_book("OL1W")
        self.assertEqual(result["error"], "disabled")
        fetch.assert_not_called()

    @override_settings(DISCOVERY_CACHE_MAX_ENTRIES=3)
    def test_search_warming_and_later_queries_never_exceed_cache_capacity(self):
        with mock.patch.object(provider, "search_books", return_value=search_payload(24)):
            self.assertEqual(cache.search("First query")["status"], "fresh")
            self.assertEqual(DiscoveryCacheEntry.objects.count(), 3)
            self.advance(2)
            self.assertEqual(cache.search("Second query")["status"], "fresh")
            self.assertLessEqual(DiscoveryCacheEntry.objects.count(), 3)

    def test_worker_prunes_expired_data_without_deleting_an_active_refresh(self):
        DiscoveryCacheEntry.objects.create(
            key="a" * 64, kind="work", fetched_at=self.now - timedelta(days=8),
            expires_at=self.now - timedelta(days=7), stale_until=self.now - timedelta(days=1),
        )
        DiscoveryCacheEntry.objects.create(
            key="b" * 64, kind="work", refresh_token=uuid.uuid4(), refresh_until=self.now + timedelta(seconds=20),
        )
        self.assertEqual(cache.prune_cache(), 1)
        self.assertEqual(list(DiscoveryCacheEntry.objects.values_list("key", flat=True)), ["b" * 64])

    @override_settings(DISCOVERY_CACHE_TTL_SECONDS=1)
    def test_cache_ttl_is_at_least_six_hours(self):
        with mock.patch.object(provider, "fetch_book", return_value=provider.normalize_book(record())):
            cache.get_book("OL1W")
        entry = DiscoveryCacheEntry.objects.get(kind="work")
        self.assertEqual(entry.expires_at - entry.fetched_at, timedelta(hours=6))


@skipUnless(connection.vendor == "postgresql", "requires PostgreSQL parallel row-lock semantics")
@override_settings(DISCOVERY_ENABLED=True)
class DiscoveryParallelTests(TransactionTestCase):
    def test_many_simultaneous_cold_queries_make_only_one_outgoing_request(self):
        # Seed the singleton to focus on independent request connections racing
        # for its NOWAIT lock rather than test-database connection startup.
        DiscoveryProviderState.objects.create()
        barrier, started, release = threading.Barrier(8), threading.Event(), threading.Event()
        calls = []

        def fetch(*args):
            self.assertFalse(connection.in_atomic_block)
            calls.append(args)
            started.set()
            release.wait(timeout=10)
            return search_payload()

        def worker(index):
            try:
                barrier.wait(timeout=10)
                return cache.search(f"Human query {index}")
            finally:
                connections.close_all()

        with mock.patch.object(provider, "search_books", side_effect=fetch), ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(worker, index) for index in range(8)]
            try:
                self.assertTrue(started.wait(timeout=5))
                done, pending = wait(futures, timeout=2)
                self.assertEqual(len(done), 7)
                self.assertEqual(len(pending), 1)
            finally:
                release.set()
            results = [future.result(timeout=5) for future in futures]
        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(result["status"] == "fresh" for result in results), 1)
        self.assertEqual(sum(result["status"] == "busy" for result in results), 7)
