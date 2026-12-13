import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import discovery_actions as actions
from .discovery_user_models import AcquisitionRequest, ExternalSavedBook
from .models import Book, BookCopy
from .tests import make_book


def provider_book(work_id="OL1W", **changes):
    return {
        "book": {
            "work_id": work_id, "title": "A world catalogue title", "authors": ["A. Writer"],
            "first_publish_year": 1998, "cover_id": 1234, "ebook_access": "public",
            "source_url": "https://openlibrary.org/works/" + work_id,
            "read_url": "https://archive.org/details/example", **changes,
        },
        "status": "fresh", "retry_after": 0, "error": "",
    }


def grant(user, *codenames):
    user.user_permissions.add(*Permission.objects.filter(content_type__app_label="core", codename__in=codenames))
    return User.objects.get(pk=user.pk)


class DiscoveryReaderActionTests(TestCase):
    def setUp(self):
        self.reader = User.objects.create_user("world-reader", email="reader@example.test")
        self.other = User.objects.create_user("other-reader", email="other@example.test")
        self.client.force_login(self.reader)
        self.provider = patch("core.discovery_cache.get_book", side_effect=lambda work_id: provider_book(work_id)).start()
        self.addCleanup(patch.stopall)

    def test_save_uses_provider_snapshot_and_never_creates_local_copies(self):
        response = self.client.post(reverse("external_save", args=["OL1W"]), {
            "title": "Forged title", "authors": "Attacker", "cover_id": "999", "member_id": self.other.pk,
        }, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        saved = ExternalSavedBook.objects.get()
        self.assertEqual((saved.member_id, saved.title, saved.authors, saved.cover_id), (self.reader.pk, "A world catalogue title", ["A. Writer"], 1234))
        self.assertEqual(saved.source_url, "https://openlibrary.org/works/OL1W")
        self.assertEqual(Book.objects.count(), 0)
        self.assertEqual(BookCopy.objects.count(), 0)

    def test_save_and_remove_are_idempotent_and_scoped_to_current_reader(self):
        saved, created = actions.save_external_book(self.reader.pk, "OL1W")
        again, repeated = actions.save_external_book(self.reader.pk, "OL1W")
        self.assertTrue(created)
        self.assertFalse(repeated)
        self.assertEqual(saved.pk, again.pk)
        self.assertEqual(self.provider.call_count, 1)
        self.assertFalse(actions.remove_external_book(self.other.pk, "OL1W"))
        self.assertTrue(actions.remove_external_book(self.reader.pk, "OL1W"))
        self.assertFalse(actions.remove_external_book(self.reader.pk, "OL1W"))
        self.assertEqual(self.provider.call_count, 1)

    def test_client_supplied_links_are_not_persisted(self):
        self.provider.side_effect = None
        self.provider.return_value = provider_book(source_url="javascript:alert(1)", cover_url="https://untrusted.example/track", read_url="javascript:alert(2)")
        saved, _created = actions.save_external_book(self.reader.pk, "OL1W")
        self.assertEqual(saved.source_url, "https://openlibrary.org/works/OL1W")
        self.assertEqual(saved.cover_url, "https://covers.openlibrary.org/b/id/1234-M.jpg?default=false")
        self.assertFalse(hasattr(saved, "read_url"))

    def test_normalized_snapshots_remain_bounded(self):
        self.provider.side_effect = None
        self.provider.return_value = provider_book(title="T" * 1000, authors=["N" * 300] * 20, first_publish_year=99999, cover_id=-1, ebook_access="unrecognized")
        saved, _created = actions.save_external_book(self.reader.pk, "OL1W")
        self.assertEqual(len(saved.title), 255)
        self.assertEqual(len(saved.authors), 8)
        self.assertTrue(all(len(name) == 120 for name in saved.authors))
        self.assertIsNone(saved.first_publish_year)
        self.assertIsNone(saved.cover_id)
        self.assertEqual(saved.ebook_access, "unknown")

    def test_snapshot_strings_cannot_write_nul_or_surrogate_characters(self):
        self.provider.side_effect = None
        self.provider.return_value = provider_book(title="Safe\x00title", authors=["A\ud800Writer"])
        saved, _created = actions.save_external_book(self.reader.pk, "OL1W")
        self.assertEqual(saved.title, "Safe title")
        self.assertEqual(saved.authors, ["A Writer"])

    def test_invalid_or_mismatched_ids_never_create_records(self):
        with self.assertRaises(actions.DiscoveryActionError):
            actions.save_external_book(self.reader.pk, "https://untrusted.example/OL1W")
        self.provider.assert_not_called()
        self.provider.side_effect = None
        self.provider.return_value = provider_book("OL2W")
        with self.assertRaises(actions.DiscoveryActionError):
            actions.save_external_book(self.reader.pk, "OL1W")
        self.assertFalse(ExternalSavedBook.objects.exists())

    def test_provider_failure_returns_retry_information_and_no_write(self):
        self.provider.side_effect = None
        self.provider.return_value = {"book": None, "status": "unavailable", "retry_after": 30, "error": "upstream failed"}
        response = self.client.post(reverse("request_title", args=["OL1W"]), HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()["ok"])
        self.assertEqual(response["Retry-After"], "30")
        self.assertFalse(AcquisitionRequest.objects.exists())

    def test_stale_metadata_can_be_saved_without_claiming_a_reading_url(self):
        self.provider.side_effect = None
        self.provider.return_value = {**provider_book(), "status": "stale"}
        saved, created = actions.save_external_book(self.reader.pk, "OL1W")
        self.assertTrue(created)
        self.assertFalse(hasattr(saved, "read_url"))

    @override_settings(EXTERNAL_SAVED_LIMIT=1)
    def test_saved_limit_is_enforced_before_fetch_and_duplicate_is_allowed(self):
        actions.save_external_book(self.reader.pk, "OL1W")
        with self.assertRaises(actions.DiscoveryActionError) as failure:
            actions.save_external_book(self.reader.pk, "OL2W")
        self.assertEqual(failure.exception.status, 409)
        self.assertFalse(actions.save_external_book(self.reader.pk, "OL1W")[1])
        self.assertEqual(self.provider.call_count, 1)

    @override_settings(ACQUISITION_DAILY_LIMIT=1, ACQUISITION_OPEN_LIMIT=10)
    def test_requests_are_deduplicated_and_daily_rate_is_bounded(self):
        first, _created = actions.request_external_title(self.reader.pk, "OL1W")
        repeated, created = actions.request_external_title(self.reader.pk, "OL1W")
        self.assertEqual(first.pk, repeated.pk)
        self.assertFalse(created)
        response = self.client.post(reverse("request_title", args=["OL2W"]), HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)
        self.assertEqual(self.provider.call_count, 1)
        AcquisitionRequest.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(days=2))
        self.assertTrue(actions.request_external_title(self.reader.pk, "OL2W")[1])

    @override_settings(ACQUISITION_DAILY_LIMIT=20, ACQUISITION_OPEN_LIMIT=1)
    def test_open_request_limit_is_separate_from_daily_limit(self):
        actions.request_external_title(self.reader.pk, "OL1W")
        with self.assertRaises(actions.DiscoveryActionError) as failure:
            actions.request_external_title(self.reader.pk, "OL2W")
        self.assertEqual(failure.exception.status, 409)

    def test_authentication_csrf_and_post_only_are_required(self):
        path = reverse("external_save", args=["OL1W"])
        self.assertEqual(Client().post(path).status_code, 302)
        self.assertEqual(self.client.get(path).status_code, 405)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.reader)
        self.assertEqual(protected.post(path, {"action": "save"}).status_code, 403)
        self.provider.assert_not_called()

    def test_expired_json_session_returns_login_url_instead_of_html(self):
        response = Client().post(reverse("external_save", args=["OL1W"]), {"next": "https://untrusted.example/"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(response.json()["ok"])
        self.assertTrue(response.json()["login_url"].startswith(reverse("login") + "?"))
        self.assertNotIn("untrusted.example", response.json()["login_url"])
        self.provider.assert_not_called()

    def test_redirects_cannot_leave_the_current_origin(self):
        response = self.client.post(reverse("external_save", args=["OL1W"]), {"next": "https://untrusted.example/phish"})
        self.assertRedirects(response, reverse("account") + "?tab=saved", fetch_redirect_response=False)
        response = self.client.post(reverse("external_save", args=["OL1W"]), {"action": "remove", "next": "/explore/?source=world"})
        self.assertRedirects(response, "/explore/?source=world", fetch_redirect_response=False)

    def test_user_context_is_paginated_private_and_has_no_staff_notes(self):
        ExternalSavedBook.objects.bulk_create([ExternalSavedBook(member=self.reader, work_id=f"OL{number}W", title=f"Title {number}") for number in range(1, 27)])
        ExternalSavedBook.objects.create(member=self.other, work_id="OL99W", title="Another reader's title")
        record = AcquisitionRequest.objects.create(member=self.reader, work_id="OL1W", title="Requested title", staff_note="Private internal discussion")
        AcquisitionRequest.objects.create(member=self.other, work_id="OL2W", title="Other request")
        request = RequestFactory().get("/account/", {"digital_page": "3"})
        request.user = self.reader
        context = actions.account_discovery_context(request)
        self.assertEqual(context["external_saved_count"], 26)
        self.assertEqual(len(context["digital_saved_preview"]), 4)
        self.assertEqual(len(context["external_saved_page"]), 2)
        public = list(context["acquisition_page"])
        self.assertEqual([item["id"] for item in public], [record.pk])
        self.assertNotIn("staff_note", public[0])
        self.assertNotIn("handled_by", public[0])


class AcquisitionDecisionTests(TestCase):
    def setUp(self):
        self.reader = User.objects.create_user("acquisition-reader")
        self.staff = User.objects.create_user("acquisition-staff", is_staff=True)
        self.staff = grant(self.staff, "view_acquisitionrequest", "change_acquisitionrequest")
        self.record = AcquisitionRequest.objects.create(member=self.reader, work_id="OL1W", title="Requested title")
        self.local = make_book("Requested title", copies=1)

    def decide(self, **changes):
        values = {"actor": self.staff, "status": "reviewing", "staff_note": "Checking the catalogue", "matched_book_id": None, "revision": self.record.revision}
        values.update(changes)
        return actions.update_acquisition(self.record.pk, **values)

    def test_staff_permissions_are_enforced_by_view_and_service(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("acquisition_update", args=[self.record.pk]), {}).status_code, 302)
        viewer = User.objects.create_user("request-viewer", is_staff=True)
        viewer = grant(viewer, "view_acquisitionrequest")
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(reverse("acquisition_update", args=[self.record.pk]), {}).status_code, 403)
        with self.assertRaises(PermissionDenied):
            self.decide(actor=viewer)

    def test_fulfillment_needs_a_real_existing_local_title(self):
        for selected in (None, "not-an-id", 999999):
            with self.subTest(selected=selected), self.assertRaises(actions.DiscoveryActionError):
                self.decide(status="fulfilled", matched_book_id=selected)
        self.record.refresh_from_db()
        self.assertEqual(self.record.status, "pending")
        record, changed = self.decide(status="fulfilled", matched_book_id=self.local.pk)
        self.assertTrue(changed)
        self.assertEqual(record.matched_book_id, self.local.pk)
        self.assertEqual(record.handled_by_id, self.staff.pk)
        self.assertIsNotNone(record.handled_at)
        self.assertEqual(Book.objects.count(), 1)
        self.assertEqual(BookCopy.objects.count(), 1)

    def test_duplicate_decision_is_noop_and_stale_different_edits_are_rejected(self):
        first, _changed = self.decide()
        repeated, changed = self.decide()
        self.assertFalse(changed)
        self.assertEqual((repeated.revision, repeated.handled_at), (first.revision, first.handled_at))
        with self.assertRaises(actions.DiscoveryActionError) as error:
            self.decide(status="declined", staff_note="Changed from stale form")
        self.assertEqual(error.exception.status, 409)

    def test_terminal_decision_requires_explicit_reopening(self):
        record, _changed = self.decide(status="fulfilled", matched_book_id=self.local.pk)
        with self.assertRaises(actions.DiscoveryActionError):
            self.decide(status="declined", revision=record.revision)
        reopened, _changed = self.decide(status="reviewing", revision=record.revision)
        self.assertIsNone(reopened.matched_book_id)
        self.assertEqual(reopened.status, "reviewing")

    def test_database_rejects_fulfilled_request_without_match(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            AcquisitionRequest.objects.filter(pk=self.record.pk).update(status="fulfilled")

    def test_duplicate_requests_remain_unique_at_database_level(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            AcquisitionRequest.objects.create(member=self.reader, work_id="OL1W", title="Duplicate")

    def test_fulfilled_match_is_protected_and_decision_survives_account_deletion(self):
        record, _changed = self.decide(status="fulfilled", matched_book_id=self.local.pk)
        with self.assertRaises(ProtectedError):
            self.local.delete()
        self.reader.delete()
        record.refresh_from_db()
        self.assertIsNone(record.member_id)
        self.assertEqual((record.status, record.matched_book_id), ("fulfilled", self.local.pk))

    def test_staff_match_suggestion_query_count_does_not_grow_per_row(self):
        def measured():
            request = RequestFactory().get("/desk/requests/")
            request.user = User.objects.get(pk=self.staff.pk)
            with patch("core.discovery_actions.render", return_value=HttpResponse("queue")) as rendered:
                with CaptureQueriesContext(connection) as queries:
                    actions.acquisition_requests(request)
                context = rendered.call_args.args[2]
                return len(queries), context

        before, _context = measured()
        AcquisitionRequest.objects.bulk_create([
            AcquisitionRequest(member=self.reader, work_id=f"OL{number}W", title="Requested title")
            for number in range(2, 21)
        ])
        after, context = measured()
        self.assertEqual(after, before)
        self.assertEqual(len(context["page"]), 20)
        self.assertTrue(all(row.local_matches[0]["id"] == self.local.pk for row in context["page"]))
        self.assertEqual(context["tab"], "requests")

    def test_batched_suggestions_keep_different_unicode_titles_separate(self):
        armenian = make_book("Անուշ", copies=1)
        other = AcquisitionRequest.objects.create(member=self.reader, work_id="OL2W", title="անուշ")
        request = RequestFactory().get("/desk/requests/")
        request.user = self.staff
        with patch("core.discovery_actions.render", return_value=HttpResponse("queue")) as rendered:
            actions.acquisition_requests(request)
        rows = {row.pk: row for row in rendered.call_args.args[2]["page"]}
        self.assertEqual([book["id"] for book in rows[self.record.pk].local_matches], [self.local.pk])
        self.assertEqual([book["id"] for book in rows[other.pk].local_matches], [armenian.pk])


class DiscoveryActionTransactionTests(TransactionTestCase):
    def test_provider_fetch_runs_outside_database_transaction(self):
        member = User.objects.create_user("fetch-reader")

        def fetch(work_id):
            self.assertFalse(connection.in_atomic_block)
            return provider_book(work_id)

        with patch("core.discovery_cache.get_book", side_effect=fetch):
            actions.save_external_book(member.pk, "OL1W")
            actions.request_external_title(member.pk, "OL2W")

    @skipUnless(connection.vendor == "postgresql", "Concurrent quota checks require PostgreSQL")
    @override_settings(ACQUISITION_DAILY_LIMIT=2, ACQUISITION_OPEN_LIMIT=10)
    def test_parallel_requests_cannot_exceed_daily_quota(self):
        member = User.objects.create_user("parallel-request-reader")
        barrier = threading.Barrier(6)

        def create(number):
            try:
                barrier.wait(timeout=15)
                actions.request_external_title(member.pk, f"OL{number + 1}W")
                return True
            except actions.DiscoveryActionError as error:
                self.assertEqual(error.status, 429)
                return False
            finally:
                connections.close_all()

        with patch("core.discovery_cache.get_book", side_effect=lambda work_id: provider_book(work_id)):
            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(create, range(6)))
        self.assertEqual(sum(results), 2)
        self.assertEqual(AcquisitionRequest.objects.filter(member=member).count(), 2)
