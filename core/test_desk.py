from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse

from . import circulation
from .models import Loan
from .tests import make_book


class DeskTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("reader")
        self.staff = User.objects.create_user("clerk", is_staff=True)
        self.book = make_book(copies=1)
        self.loan = circulation.reserve(self.book.pk, self.member.pk, "Ani", "Reader", "+37410123456")
        self.change = reverse("handover", args=[self.loan.pk])

    def grant(self, *permissions):
        self.staff.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="core", codename__in=permissions)
        )
        self.client.force_login(self.staff)

    def test_staff_membership_and_loan_permissions(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("desk")).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("desk")).status_code, 403)
        self.grant("view_loan")
        self.assertContains(self.client.get(reverse("desk")), self.book.title)
        self.assertEqual(self.client.post(self.change, {"operation": "pickup"}).status_code, 403)
        self.assertTrue(Loan.objects.get().is_pending)

    def test_search_by_slip_or_physical_barcode(self):
        self.grant("view_loan")
        for code in (self.loan.transaction_code.lower(), self.loan.copy.barcode):
            response = self.client.get(reverse("desk"), {"q": code})
            self.assertContains(response, self.book.title)
            self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertContains(self.client.get(reverse("desk"), {"q": "unknown"}), "No matching record")

    def test_handover_and_return_are_idempotent(self):
        self.grant("view_loan", "change_loan")
        self.assertEqual(self.client.get(self.change).status_code, 405)
        for action in ("pickup", "pickup", "return", "return"):
            self.client.post(self.change, {"operation": action, "q": self.loan.transaction_code})
        self.loan.refresh_from_db()
        self.assertTrue(self.loan.is_returned)
        self.assertEqual(self.book.available_copies, 1)
        self.assertEqual(Loan.objects.count(), 1)

    def test_closed_slip_stays_searchable(self):
        self.grant("view_loan")
        self.loan.release_hold(reason="cancelled")
        self.assertEqual(self.client.get(reverse("desk")).context["page"].paginator.count, 0)
        self.assertContains(
            self.client.get(reverse("desk"), {"q": self.loan.transaction_code}), "Cancelled"
        )
