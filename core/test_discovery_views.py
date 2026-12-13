from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from . import discovery_provider
from .discovery_user_models import AcquisitionRequest, ExternalSavedBook
from .membership import profile_for
from .models import Book, BookCopy, Loan, SavedBook, WaitEntry
from .test_discovery_provider import record
from .tests import make_book


def world_book(number=1, **changes):
    return discovery_provider.normalize_book(record(number)) | changes


def world_result(books=None, **changes):
    books = books if books is not None else [world_book()]
    return {
        "books": books, "total": len(books), "status": "cached", "retry_after": 0,
        "error": "", "has_next": False, **changes,
    }


class DiscoveryPageTests(TestCase):
    def setUp(self):
        self.search = patch("core.discovery_cache.search", return_value=world_result()).start()
        self.detail = patch("core.discovery_cache.get_book", return_value={
            "book": world_book(), "status": "cached", "retry_after": 0, "error": "",
        }).start()
        self.addCleanup(patch.stopall)
        self.url = reverse("explore")
        self.detail_url = reverse("discovery_book", args=["OL1W"])

    def test_local_catalogue_home_and_reader_account_never_fetch_external_books(self):
        make_book()
        for url in (reverse("home"), self.url):
            self.assertEqual(self.client.get(url).status_code, 200)
        user = User.objects.create_user("local-reader")
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)
        self.search.assert_not_called()
        self.detail.assert_not_called()

    def test_world_landing_waits_for_a_human_query_and_does_not_create_stock(self):
        response = self.client.get(self.url, {"source": "world"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["q"], "")
        self.assertEqual(response.context["provider_status"], "idle")
        self.search.assert_not_called()
        self.assertContains(response, "Open Library")
        self.assertEqual((Book.objects.count(), BookCopy.objects.count()), (0, 0))

    def test_language_online_filter_and_pagination_stay_in_navigation(self):
        self.search.return_value = world_result(total=101, has_next=True)
        response = self.client.get(self.url, {"source": "world", "q": "Pride & Prejudice", "language": "en", "readable": "1", "page": "2"})
        self.search.assert_called_once_with("Pride & Prejudice", page=2, language="en", readable_only=True)
        self.assertEqual(parse_qs(urlsplit(response.context["clear_filters_url"]).query), {
            "source": ["world"], "q": ["Pride & Prejudice"], "readable": ["1"],
        })
        for key, number in (("next_url", "3"), ("prev_url", "1")):
            query = parse_qs(urlsplit(response.context[key]).query)
            self.assertEqual(query["source"], ["world"])
            self.assertEqual(query["q"], ["Pride & Prejudice"])
            self.assertEqual(query["language"], ["en"])
            self.assertEqual(query["readable"], ["1"])
            self.assertEqual(query.get("page", ["1"]), [number])

    def test_partial_uses_same_escaped_cards_without_a_full_document(self):
        self.search.return_value = world_result([world_book(title='<script>alert("x")</script>')])
        response = self.client.get(self.url, {"source": "world", "q": "Books", "partial": "1"})
        data = response.json()
        self.assertNotIn("<script>", data["html"])
        self.assertIn("&lt;script&gt;", data["html"])
        self.assertNotIn("<!DOCTYPE", data["html"])
        self.assertEqual((data["first"], data["last"], data["total"]), (1, 1, 1))
        self.assertIn("no-store", response["Cache-Control"])

    def test_invalid_query_page_or_language_does_not_hit_service(self):
        for extra in ({"q": "x"}, {"page": "201"}, {"language": "xx"}, {"q": "*:*"}):
            with self.subTest(extra=extra):
                response = self.client.get(self.url, {"source": "world", "q": "Books", "partial": "1", **extra})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["provider_status"], "invalid")
        self.search.assert_not_called()

    def test_busy_unavailable_and_stale_results_explain_retry_without_breaking_local_catalogue(self):
        for status, books in (("busy", []), ("unavailable", []), ("stale", [world_book()])):
            self.search.return_value = world_result(books, status=status, retry_after=15)
            with self.subTest(status=status):
                response = self.client.get(self.url, {"source": "world", "q": "Books", "partial": "1"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Retry-After"], "15")
                self.assertTrue(response.json()["message"])
                self.assertEqual(response.json()["provider_status"], status)
                self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_disabled_source_has_specific_copy(self):
        self.search.return_value = world_result([], status="unavailable", error="disabled")
        response = self.client.get(self.url, {"source": "world", "q": "Books", "partial": "1"})
        self.assertIn("turned off", response.json()["message"])

    def test_personalized_world_states_are_private_to_current_reader(self):
        reader = User.objects.create_user("owner")
        other = User.objects.create_user("other")
        ExternalSavedBook.objects.create(member=other, work_id="OL1W", title="Other reader's title")
        AcquisitionRequest.objects.create(member=other, work_id="OL1W", title="Other request", staff_note="Private staff discussion")
        self.client.force_login(reader)
        response = self.client.get(self.url, {"source": "world", "q": "Books"})
        self.assertFalse(response.context["books"][0]["saved"])
        self.assertEqual(response.context["books"][0]["requested_status"], "")
        ExternalSavedBook.objects.create(member=reader, work_id="OL1W", title="My title")
        AcquisitionRequest.objects.create(member=reader, work_id="OL1W", title="My request", staff_note="Private staff discussion")
        response = self.client.get(self.url, {"source": "world", "q": "Books"})
        self.assertTrue(response.context["books"][0]["saved"])
        self.assertEqual(response.context["books"][0]["requested_status"], "pending")
        detail = self.client.get(self.detail_url)
        self.assertNotIn("staff_note", detail.context["acquisition"])
        self.assertNotContains(detail, "Private staff discussion")

    def test_preview_falls_back_to_a_full_page_and_uses_only_real_local_matches(self):
        local = make_book("Book 1", copies=1)
        response = self.client.get(self.detail_url, {"preview": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<!DOCTYPE")
        self.assertContains(response, self.detail_url)
        self.assertEqual(list(response.context["related_books"]), [local])
        self.assertContains(self.client.get(self.detail_url), "<!DOCTYPE", html=False)
        self.assertEqual(BookCopy.objects.count(), 1)

    def test_no_public_edition_means_no_open_online_button(self):
        self.detail.return_value["book"] = world_book(ebook_access="borrowable", readable=False, read_url="")
        response = self.client.get(self.detail_url)
        self.assertNotContains(response, ">Open online<")
        self.assertContains(response, "https://openlibrary.org/works/OL1W")

    def test_invalid_or_missing_work_is_a_404(self):
        self.assertEqual(self.client.get(reverse("discovery_book", args=["not-a-book"])).status_code, 404)
        self.detail.assert_not_called()
        self.detail.return_value = {"book": None, "status": "not_found", "retry_after": 0}
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)

    def test_provider_failure_full_page_and_preview_do_not_crash(self):
        self.detail.return_value = {"book": None, "status": "unavailable", "retry_after": 60, "error": "unavailable"}
        for params in ({}, {"preview": "1"}):
            with self.subTest(params=params):
                response = self.client.get(self.detail_url, params)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response["Retry-After"], "60")
                self.assertContains(response, "temporarily unavailable", status_code=503)

    def test_twenty_four_cards_do_not_add_per_book_personalization_queries(self):
        self.client.force_login(User.objects.create_user("query-reader"))
        self.client.get(self.url, {"source": "world", "q": "Books"})
        counts = []
        for size in (1, 24):
            self.search.return_value = world_result([world_book(number) for number in range(1, size + 1)])
            with CaptureQueriesContext(connection) as captured:
                response = self.client.get(self.url, {"source": "world", "q": "Books", "partial": "1"})
                self.assertEqual(response.status_code, 200)
            counts.append(len(captured))
        self.assertEqual(counts[0], counts[1])


@override_settings(ALLOW_GUEST_BORROWING=True, REQUIRE_VERIFIED_MEMBERSHIP=False)
class QuickReaderActionTests(TestCase):
    def setUp(self):
        self.book = make_book("Quick reservation", copies=1)
        self.reader = User.objects.create_user("quick-reader", first_name="Ani", last_name="Reader")
        profile = profile_for(self.reader)
        profile.phone = "+37410123456"
        profile.save(update_fields=["phone"])
        self.client.force_login(self.reader)
        self.details = {"first_name": "Ani", "last_name": "Reader", "phone": "+37410123456"}
        self.reserve_url = reverse("reserve_book", args=[self.book.pk])
        self.book_url = reverse("book_detail", args=[self.book.pk])

    def test_preview_shows_prefilled_confirmation_and_scopes_form_ids(self):
        response = self.client.get(self.book_url, {"preview": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<!DOCTYPE")
        self.assertContains(response, "Confirm reservation")
        self.assertEqual(response.context["form"]["first_name"].value(), "Ani")
        self.assertEqual(response.context["form"]["phone"].id_for_label, f"reserve-{self.book.pk}-phone")
        self.assertTrue(response.context["profile_complete"])

    def test_json_confirmation_has_real_slip_and_deadline_and_prevents_duplicates(self):
        response = self.client.post(self.reserve_url, self.details, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        loan = Loan.objects.get(member=self.reader)
        self.assertTrue(data["ok"])
        self.assertEqual(data["code"], loan.transaction_code)
        self.assertIn(str(loan.borrow_token), data["slip_url"])
        self.assertEqual(data["pickup_deadline_iso"], loan.hold_expires_at.isoformat())
        self.assertEqual(data["available_copies"], 0)
        duplicate = self.client.post(self.reserve_url, self.details, HTTP_ACCEPT="application/json")
        self.assertEqual(duplicate.status_code, 409)
        self.assertFalse(duplicate.json()["ok"])
        self.assertEqual(Loan.objects.count(), 1)

    def test_json_field_errors_keep_stock_untouched(self):
        response = self.client.post(self.reserve_url, self.details | {"phone": "bad"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])
        self.assertIn("phone", response.json()["errors"])
        self.assertFalse(Loan.objects.exists())
        self.assertEqual(self.book.available_copies, 1)

    def test_quick_reservation_requires_csrf(self):
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.reader)
        self.assertEqual(protected.post(self.reserve_url, self.details, HTTP_ACCEPT="application/json").status_code, 403)
        self.assertFalse(Loan.objects.exists())

    def test_waiting_list_json_does_not_claim_a_reserved_copy(self):
        guest = Client()
        self.assertEqual(guest.post(self.reserve_url, self.details).status_code, 302)
        response = self.client.post(self.reserve_url, self.details | {"mode": "wait"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["queued"])
        self.assertNotIn("slip_url", response.json())
        self.assertTrue(WaitEntry.objects.filter(member=self.reader, book=self.book).exists())
        self.assertFalse(Loan.objects.filter(member=self.reader).exists())

    def test_save_json_updates_only_current_member_and_is_idempotent(self):
        url = reverse("save_book", args=[self.book.pk])
        for _ in range(2):
            response = self.client.post(url, {"state": "save"}, HTTP_ACCEPT="application/json")
            self.assertTrue(response.json()["saved"])
        self.assertEqual(SavedBook.objects.filter(member=self.reader).count(), 1)
        response = self.client.get(reverse("explore"))
        self.assertTrue(response.context["books"][0].is_saved)
        self.assertFalse(self.client.post(url, {"state": "remove"}, HTTP_ACCEPT="application/json").json()["saved"])
        self.assertFalse(SavedBook.objects.exists())

    def test_expired_save_session_is_json_and_bad_action_does_not_write(self):
        url = reverse("save_book", args=[self.book.pk])
        response = Client().post(url, {"state": "save"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 401)
        self.assertIn("login_url", response.json())
        invalid = self.client.post(url, {"state": "invalid"}, HTTP_ACCEPT="application/json")
        self.assertEqual(invalid.status_code, 400)
        self.assertFalse(invalid.json()["ok"])
        self.assertFalse(SavedBook.objects.exists())

    def test_save_and_cancel_return_to_safe_origin_and_ignore_external_redirects(self):
        save = reverse("save_book", args=[self.book.pk])
        origin = reverse("explore") + "?q=Quick&page=1"
        self.assertRedirects(self.client.post(save, {"state": "save", "next": origin}), origin, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(save, {"state": "remove", "next": "https://evil.example/"}), self.book_url, fetch_redirect_response=False)
        self.client.post(self.reserve_url, self.details)
        loan = Loan.objects.get()
        action = reverse("loan_action", args=[loan.borrow_token, "cancel"])
        shelf = reverse("account") + "?tab=loans"
        self.assertRedirects(self.client.post(action, {"next": shelf}), shelf, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(action, {"next": "//evil.example/"}), reverse("borrow_slip", args=[loan.borrow_token]), fetch_redirect_response=False)

    def test_account_default_is_overview_and_contains_real_saved_preview(self):
        SavedBook.objects.create(member=self.reader, book=self.book)
        response = self.client.get(reverse("account"))
        self.assertEqual(response.context["tab"], "overview")
        self.assertEqual(response.context["saved_preview"][0].book_id, self.book.pk)
        self.assertEqual(response.context["saved_count"], 1)
        self.assertEqual(self.client.get(reverse("account"), {"tab": "unknown"}).context["tab"], "overview")
