from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import circulation
from .models import BookCopy, Loan, LoanEvent
from .tests import make_book


class WorkspaceTests(TestCase):
    def setUp(self):
        self.reader = User.objects.create_user("reader")
        self.clerk = User.objects.create_user("clerk", is_staff=True)
        self.book = make_book("A book", copies=2)
        self.loan = circulation.reserve(self.book.pk, self.reader.pk, "Ani", "Reader", "+37410123456")

    def staff(self, *codes):
        self.clerk.user_permissions.add(*Permission.objects.filter(content_type__app_label="core", codename__in=codes))
        self.client.force_login(self.clerk)

    def test_events_and_actor_are_recorded_once_per_transition(self):
        self.staff("view_loan", "change_loan")
        path = reverse("handover", args=[self.loan.pk])
        for operation in ("pickup", "pickup", "return", "return"):
            self.assertEqual(self.client.post(path, {"operation": operation}).status_code, 302)
        events = list(self.loan.events.order_by("pk").values_list("action", "actor_id"))
        self.assertEqual(events, [(LoanEvent.RESERVED, self.reader.pk), (LoanEvent.PICKUP, self.clerk.pk), (LoanEvent.RETURNED, self.clerk.pk)])
        self.assertContains(self.client.get(reverse("activity")), "Return recorded")

    def test_failed_event_write_rolls_back_handover(self):
        with patch("core.models.LoanEvent.record", side_effect=OperationalError("write failed")):
            with self.assertRaises(OperationalError):
                self.loan.confirm_pickup(actor=self.clerk)
        self.loan.refresh_from_db()
        self.assertTrue(self.loan.is_pending)
        self.assertEqual(self.loan.copy.status, "reserved")
        self.assertEqual(self.loan.events.count(), 1)

    def test_renewal_and_cancellation_have_history(self):
        self.loan.confirm_pickup(actor=self.clerk)
        old_due = self.loan.due_date
        renewed = circulation.renew(self.loan, actor=self.reader)
        self.assertGreater(renewed.due_date, old_due)
        event = self.loan.events.get(action=LoanEvent.RENEWED)
        self.assertEqual(event.due_date, renewed.due_date)
        self.assertEqual(event.actor_id, self.reader.pk)
        another = make_book("Other title", copies=1)
        hold = circulation.reserve(another.pk, self.reader.pk, "Ani", "Reader", "+37410123456")
        self.assertTrue(hold.release_hold(reason="cancelled", actor=self.reader))
        self.assertTrue(hold.events.filter(action=LoanEvent.CANCELLED, actor=self.reader).exists())

    def test_workspace_requires_specific_permissions(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse("inventory")).status_code, 302)
        self.client.force_login(self.clerk)
        for name in ("activity", "inventory", "desk"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        self.staff("view_bookcopy")
        self.assertContains(self.client.get(reverse("inventory")), self.book.title)
        self.assertEqual(self.client.get(reverse("activity")).status_code, 403)

    def test_inventory_filter_and_barcode(self):
        self.staff("view_bookcopy")
        response = self.client.get(reverse("inventory"), {"tab": "reserved"})
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertContains(response, self.loan.copy.barcode)
        response = self.client.get(reverse("inventory"), {"q": self.loan.copy.barcode})
        self.assertEqual(response.context["page"].paginator.count, 1)

    def test_inventory_search_folds_unicode(self):
        armenian = make_book("Անուշ", copies=1)
        self.staff("view_bookcopy")
        response = self.client.get(reverse("inventory"), {"q": "անուշ"})
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertContains(response, armenian.title)

    def test_audit_reports_but_never_repairs_mismatched_records(self):
        call_command("audit_circulation")
        BookCopy.objects.filter(pk=self.loan.copy_id).update(status="available")
        with self.assertRaises(CommandError):
            call_command("audit_circulation")
        self.assertEqual(BookCopy.objects.get(pk=self.loan.copy_id).status, "available")

    def test_due_today_does_not_include_pending_holds(self):
        self.staff("view_loan")
        Loan.objects.filter(pk=self.loan.pk).update(due_date=timezone.localdate())
        self.assertEqual(self.client.get(reverse("desk"), {"tab": "due"}).context["counts"]["due"], 0)
        self.loan.confirm_pickup(actor=self.clerk)
        Loan.objects.filter(pk=self.loan.pk).update(due_date=timezone.localdate())
        self.assertEqual(self.client.get(reverse("desk"), {"tab": "due"}).context["page"].paginator.count, 1)

    def test_related_titles_exclude_the_open_book(self):
        other = make_book("Related", copies=1)
        response = self.client.get(reverse("book_detail", args=[self.book.pk]))
        self.assertIn(other.pk, [b.pk for b in response.context["related_books"]])
        self.assertNotIn(self.book.pk, [b.pk for b in response.context["related_books"]])

    def test_recent_catalogue_sort(self):
        other = make_book("New arrival")
        response = self.client.get(reverse("explore"), {"sort": "recent"})
        self.assertEqual(response.context["books"][0].pk, other.pk)

    def test_health_endpoints(self):
        self.assertEqual(self.client.get(reverse("health_live")).json(), {"status": "ok"})
        self.assertEqual(self.client.get(reverse("health_ready")).status_code, 200)
        with patch("core.health.connection.cursor", side_effect=OperationalError("down")):
            self.assertEqual(self.client.get(reverse("health_ready")).status_code, 503)
        self.assertEqual(self.client.post(reverse("health_ready")).status_code, 405)
