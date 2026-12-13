from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import circulation, incidents, ledger, throttle
from .models import ContactMessage, Loan, ThrottleEvent
from .tests import make_book


@override_settings(REQUIRE_VERIFIED_MEMBERSHIP=False, BLOCK_BORROWING_ON_OVERDUE=False, BLOCK_BORROWING_ON_OUTSTANDING=False)
class AccountingIdentityTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("first")
        self.other = User.objects.create_user("second")
        self.staff = User.objects.create_user("staff", is_staff=True)
        self.book = make_book()
        self.loan = circulation.checkout(self.book.copies.first().pk, self.member.pk, "Ani", "Reader", "+37410123456")
        Loan.objects.filter(pk=self.loan.pk).update(due_date=timezone.localdate() - timedelta(days=10))
        self.loan.mark_returned()

    def settle(self):
        ledger.settle(self.loan.pk, amount="1.00", kind="paid", actor=self.staff, idempotency_key=uuid4())

    def test_settled_loan_cannot_be_moved_to_another_reader(self):
        self.settle()
        self.loan.member = self.other
        with self.assertRaisesMessage(ValidationError, "Borrower identity is locked"):
            self.loan.full_clean()
        self.assertEqual(Loan.objects.get(pk=self.loan.pk).member_id, self.member.pk)

    def test_receipt_identity_cannot_be_rewritten_through_phone_or_name(self):
        self.settle()
        for field, value in (("borrower_phone", "+37455999999"), ("borrower_first_name", "Another")):
            loan = Loan.objects.get(pk=self.loan.pk)
            setattr(loan, field, value)
            with self.subTest(field=field), self.assertRaisesMessage(ValidationError, "Borrower identity is locked"):
                loan.full_clean()

    def test_assessment_is_locked_after_receipts_even_when_balance_would_stay_positive(self):
        self.settle()
        self.loan.fine_amount = Decimal("6.00")
        with self.assertRaisesMessage(ValidationError, "assessed fine is locked"):
            self.loan.full_clean()

    def test_incident_and_replacement_ownership_are_both_locked(self):
        hold = circulation.reserve(self.book.pk, self.member.pk, "Ani", "Reader", "+37410123456")
        incident, _ = incidents.record_incident(hold.copy_id, action="damaged", reason="Inspection", actor=self.staff, idempotency_key=uuid4())
        self.assertIsNotNone(incident.replacement_loan)
        for loan in (incident.loan, incident.replacement_loan):
            loan.member = self.other
            with self.subTest(loan=loan.pk), self.assertRaisesMessage(ValidationError, "Borrower identity is locked"):
                loan.full_clean()

    def test_admin_exposes_receipt_identity_as_read_only(self):
        self.settle()
        request = RequestFactory().get("/admin/core/loan/")
        request.user = self.staff
        readonly = admin.site._registry[Loan].get_readonly_fields(request, self.loan)
        self.assertTrue({"member", "borrower_first_name", "borrower_last_name", "borrower_phone", "fine_amount"}.issubset(readonly))


class ContactInboxTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("desk", is_staff=True)
        self.message = ContactMessage.objects.create(
            first_name="Ani", last_name="Reader", email="ani+library@example.com",
            subject="Book Borrowing", message="Can I renew this title?",
        )

    def test_public_submission_cannot_set_staff_workflow_fields(self):
        response = self.client.post(reverse("contact"), {
            "first_name": "New", "last_name": "Reader", "email": "new@example.com", "subject": "Other",
            "message": "A public question", "status": "resolved", "staff_note": "Injected note", "handled_by": self.staff.pk,
        })
        self.assertEqual(response.status_code, 302)
        saved = ContactMessage.objects.get(email="new@example.com")
        self.assertEqual(saved.status, "open")
        self.assertEqual(saved.staff_note, "")
        self.assertIsNone(saved.handled_by_id)

    def test_reply_url_encodes_mailbox_and_subject_without_extra_headers(self):
        self.message.subject = "Question &bcc=someone@example.com\nHeader"
        parts = urlsplit(self.message.reply_url)
        self.assertEqual(parts.scheme, "mailto")
        self.assertEqual(parts.path, "ani%2Blibrary@example.com")
        query = parse_qs(parts.query)
        self.assertEqual(set(query), {"subject"})
        self.assertNotIn("\n", query["subject"][0])
        self.message.email = "reader@example.com\nbcc:another@example.com"
        self.assertEqual(self.message.reply_url, "")

    def test_admin_resolution_stamps_actor_and_reopening_clears_resolution_time(self):
        request = RequestFactory().post("/admin/core/contactmessage/")
        request.user = self.staff
        model_admin = admin.site._registry[ContactMessage]
        queryset = ContactMessage.objects.filter(pk=self.message.pk)
        with patch.object(model_admin, "message_user"):
            model_admin.mark_resolved(request, queryset)
            self.message.refresh_from_db()
            self.assertEqual(self.message.status, "resolved")
            self.assertEqual(self.message.handled_by_id, self.staff.pk)
            self.assertIsNotNone(self.message.handled_at)
            model_admin.reopen(request, queryset)
        self.message.refresh_from_db()
        self.assertEqual(self.message.status, "open")
        self.assertIsNone(self.message.handled_at)


class MemberThrottleRetentionTests(TestCase):
    @override_settings(MEMBER_RESERVATION_RATE_WINDOW_MINUTES=60 * 48)
    def test_long_member_window_is_not_pruned_early(self):
        event = ThrottleEvent.objects.create(scope="member-reserve", key="member", created_at=timezone.now() - timedelta(hours=36))
        self.assertGreaterEqual(throttle.retention(), timedelta(hours=48))
        throttle.prune()
        self.assertTrue(ThrottleEvent.objects.filter(pk=event.pk).exists())
