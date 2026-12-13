from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .discovery_user_models import ExternalSavedBook
from .models import Book, BookCopy
from .test_discovery_views import world_book, world_result
from .tests import make_book


class UnifiedSearchTests(TestCase):
    def setUp(self):
        self.url = reverse("explore")
        self.local = make_book("Fahrenheit 451", copies=1)
        self.local.author = "Ray Bradbury"
        self.local.save(update_fields=["author"])
        self.external = world_book(451, title="Thus Spoke Zarathustra", authors=["Friedrich Nietzsche"])
        self.search = patch("core.discovery_cache.search", return_value=world_result([self.external])).start()
        self.addCleanup(patch.stopall)

    def test_default_query_searches_beyond_the_local_collection_without_javascript(self):
        for query in ("Friedrich Nietzsche", "friedrich nietzsche", "FRIEDRICH NIETZSCHE"):
            with self.subTest(query=query):
                response = self.client.get(self.url, {"q": query})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["source"], "all")
                self.assertEqual(response.context["total"], 0)
                self.assertEqual(response.context["empty_kind"], "not_held")
                self.assertEqual(response.context["external"]["total"], 1)
                self.assertContains(response, "Thus Spoke Zarathustra")
        self.assertEqual(self.search.call_count, 3)
        self.assertEqual((Book.objects.count(), BookCopy.objects.count()), (1, 1))

    def test_partial_search_returns_local_results_before_any_external_request(self):
        response = self.client.get(self.url, {"q": "Friedrich Nietzsche", "partial": "1"})
        data = response.json()
        self.search.assert_not_called()
        self.assertEqual(data["source"], "all")
        self.assertEqual((data["total"], data["empty_kind"]), (0, "not_held"))
        remote = parse_qs(urlsplit(data["remote_url"]).query)
        self.assertEqual(remote, {"source": ["world"], "q": ["Friedrich Nietzsche"], "partial": ["1"]})
        progressive = self.client.get(self.url, {"source": "all", "q": "Fahrenheit 451", "progressive": "1"})
        self.assertEqual(progressive.status_code, 200)
        self.assertEqual([book.pk for book in progressive.context["books"]], [self.local.pk])
        self.assertContains(progressive, "Fahrenheit 451")
        self.assertEqual(progressive.context["external"]["provider_status"], "pending")
        self.assertContains(progressive, 'data-provider-status="pending"')
        self.assertTrue(progressive.context["remote_url"])
        self.assertNotIn("progressive", parse_qs(urlsplit(progressive.context["catalogue_url"]).query))
        self.search.assert_not_called()
        external = self.client.get(data["remote_url"])
        self.assertEqual(external.json()["source"], "world")
        self.assertIn("Thus Spoke Zarathustra", external.json()["html"])
        self.search.assert_called_once_with("Friedrich Nietzsche", page=1, language="", readable_only=False)

    def test_blank_query_never_calls_external_service_in_any_scope(self):
        for source in ("all", "local", "world", "unknown"):
            for partial in ("", "1"):
                response = self.client.get(self.url, {"source": source, "q": "   ", "partial": partial})
                self.assertEqual(response.status_code, 200)
        self.search.assert_not_called()

    def test_local_scope_has_actionable_query_preserving_global_link(self):
        response = self.client.get(self.url, {"source": "local", "q": "Friedrich Nietzsche", "language": "German"})
        self.search.assert_not_called()
        self.assertEqual(response.context["source"], "local")
        self.assertEqual(response.context["empty_kind"], "not_held")
        query = parse_qs(urlsplit(response.context["global_search_url"]).query)
        self.assertEqual(query, {"source": ["all"], "q": ["Friedrich Nietzsche"], "language": ["de"]})
        self.assertContains(response, 'id="globalSearchLink"')

    def test_filters_that_hide_existing_local_matches_have_a_different_recovery(self):
        response = self.client.get(self.url, {"source": "local", "q": "Fahrenheit", "language": "hy"})
        self.assertEqual(response.context["empty_kind"], "filtered")
        cleared = parse_qs(urlsplit(response.context["clear_filters_url"]).query)
        self.assertEqual(cleared, {"source": ["local"], "q": ["Fahrenheit"]})
        recovered = self.client.get(response.context["clear_filters_url"])
        self.assertEqual(recovered.context["total"], 1)
        self.search.assert_not_called()

    def test_language_aliases_work_for_local_and_world_navigation(self):
        make_book("Գիքոր", language="Armenian", copies=1)
        for language in ("Armenian", "hy", "hye", "arm"):
            with self.subTest(language=language):
                response = self.client.get(self.url, {"source": "all", "q": "ԳԻՔՈՐ", "language": language})
                self.assertEqual([book.title for book in response.context["books"]], ["Գիքոր"])
                self.assertEqual(response.context["language"], "hy")
                self.search.assert_called_with("ԳԻՔՈՐ", page=1, language="hy", readable_only=False)
                self.assertEqual(parse_qs(urlsplit(response.context["online_search_url"]).query)["language"], ["hy"])
        self.client.get(self.url, {"source": "world", "q": "Գիքոր", "language": "Armenian"})
        self.search.assert_called_with("Գիքոր", page=1, language="hy", readable_only=False)

    def test_decorated_isbns_find_the_same_local_book_and_use_canonical_remote_lookup(self):
        self.local.isbn = "9780140328721"
        self.local.save(update_fields=["isbn"])
        for query in ("9780140328721", "978-0-14-032872-1", "ISBN-13: 978–0–14–032872–1", "ISBN 10: 0-14-032872-6"):
            with self.subTest(query=query):
                response = self.client.get(self.url, {"q": query})
                self.assertEqual([book.pk for book in response.context["books"]], [self.local.pk])
                self.search.assert_called_with("9780140328721", page=1, language="", readable_only=False)
                self.assertEqual(response.context["q"], query)

    def test_cold_provider_failure_keeps_local_results_and_reports_external_failure(self):
        self.search.return_value = world_result([], status="unavailable", error="timeout", retry_after=30)
        response = self.client.get(self.url, {"q": "Fahrenheit"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Fahrenheit 451")
        self.assertEqual(response.context["external"]["provider_status"], "unavailable")
        self.assertTrue(response.context["external"]["provider_error"])
        self.assertEqual(response.context["external"]["retry_after"], 30)

    def test_local_and_external_pagination_keep_separate_sources_and_pages(self):
        for index in range(26):
            make_book(f"Book {index:02}", copies=1)
        self.search.return_value = world_result([self.external], total=100, has_next=True)
        response = self.client.get(self.url, {"q": "Book"})
        local_next = parse_qs(urlsplit(response.context["next_url"]).query)
        external_next = parse_qs(urlsplit(response.context["external"]["next_url"]).query)
        self.assertEqual(local_next, {"source": ["all"], "q": ["Book"], "page": ["2"]})
        self.assertEqual(external_next, {"source": ["world"], "q": ["Book"], "page": ["2"]})
        partial = self.client.get(response.context["next_url"] + "&partial=1").json()
        self.assertEqual((partial["source"], partial["first"], partial["last"]), ("all", 25, 26))
        self.assertEqual(self.search.call_count, 1)
        local = self.client.get(self.url, {"source": "local", "q": "Book"})
        self.assertEqual(parse_qs(urlsplit(local.context["next_url"]).query)["source"], ["local"])

    def test_personalization_stays_private_in_combined_responses(self):
        owner = User.objects.create_user("search-owner")
        other = User.objects.create_user("search-other")
        ExternalSavedBook.objects.create(member=owner, work_id=self.external["work_id"], title=self.external["title"])
        self.client.force_login(owner)
        owner_page = self.client.get(self.url, {"q": "Nietzsche"})
        self.assertTrue(owner_page.context["external"]["books"][0]["saved"])
        self.assertIn("no-store", owner_page["Cache-Control"])
        self.client.force_login(other)
        other_page = self.client.get(self.url, {"q": "Nietzsche"})
        self.assertFalse(other_page.context["external"]["books"][0]["saved"])
        self.assertIn("no-store", other_page["Cache-Control"])

    def test_local_relevance_prefers_exact_title_to_author_or_partial_title(self):
        partial = make_book("About Fahrenheit", copies=1)
        partial.author = "Fahrenheit"
        partial.save(update_fields=["author"])
        exact = make_book("Fahrenheit", copies=1)
        response = self.client.get(self.url, {"source": "local", "q": "fahrenheit"})
        self.assertEqual(response.context["books"][0].pk, exact.pk)
        self.search.assert_not_called()

    def test_suggestions_are_bounded_local_records_and_can_recover_a_typo(self):
        for index in range(9):
            make_book(f"Fahrenheit reader {index}", copies=1)
        exact = self.client.get(self.url, {"suggest": "1", "q": "fAhReNhEiT"}).json()
        self.assertEqual(len(exact["suggestions"]), 6)
        typo = self.client.get(self.url, {"suggest": "1", "q": "Fahrenhet"}).json()
        self.assertTrue(any(item["url"] == reverse("book_detail", args=[self.local.pk]) for item in typo["suggestions"]))
        self.assertLessEqual(len(typo["suggestions"]), 6)
        self.assertEqual(self.client.get(self.url, {"suggest": "1", "q": "x"}).json()["suggestions"], [])
        self.assertEqual(self.client.get(self.url, {"suggest": "1", "q": "Friedrich Nietzsche"}).json()["suggestions"], [])
        self.search.assert_not_called()
