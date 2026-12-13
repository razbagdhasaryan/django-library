from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import circulation, incidents, ledger, membership
from .forms import AccountDetailsForm
from .models import BookCopy, CopyIncident, FineSettlement, Loan
from .tests import make_book


@override_settings(REQUIRE_VERIFIED_MEMBERSHIP=False, BLOCK_BORROWING_ON_OVERDUE=False, BLOCK_BORROWING_ON_OUTSTANDING=False)
class MembershipTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("ani@example.com", email="ani@example.com", first_name="Ani", last_name="Reader")
        self.profile = membership.profile_for(self.member)
        self.book = make_book(copies=2)

    def reserve(self):
        return circulation.reserve(self.book.pk, self.member.pk, "Ani", "Reader", "+37410123456")

    def test_suspension_expiry_and_verification_are_enforced_before_allocation(self):
        self.profile.status = "suspended"
        self.profile.save()
        with self.assertRaisesMessage(circulation.CirculationError, "suspended"):
            self.reserve()
        self.profile.status = "active"
        self.profile.membership_expires_on = timezone.localdate() - timedelta(days=1)
        self.profile.save()
        with self.assertRaisesMessage(circulation.CirculationError, "expired"):
            self.reserve()
        self.profile.membership_expires_on = None
        self.profile.save()
        with override_settings(REQUIRE_VERIFIED_MEMBERSHIP=True):
            with self.assertRaisesMessage(circulation.CirculationError, "activate"):
                self.reserve()
            self.profile.verified_at = timezone.now()
            self.profile.save()
            self.assertTrue(self.reserve().is_pending)

    def test_suspended_reader_cannot_collect_an_earlier_hold(self):
        loan = self.reserve()
        self.profile.status = "suspended"
        self.profile.save()
        with self.assertRaises(circulation.CirculationError):
            loan.confirm_pickup()
        loan.refresh_from_db()
        self.assertTrue(loan.is_pending)
        self.assertEqual(loan.copy.status, "reserved")

    def test_overdue_policy_does_not_prevent_a_return(self):
        loan = self.reserve()
        loan.confirm_pickup()
        Loan.objects.filter(pk=loan.pk).update(due_date=timezone.localdate() - timedelta(days=2))
        another = make_book("Second title")
        with override_settings(BLOCK_BORROWING_ON_OVERDUE=True):
            with self.assertRaises(circulation.CirculationError):
                circulation.reserve(another.pk, self.member.pk, "Ani", "Reader", "+37410123456")
            self.assertTrue(loan.mark_returned())
            self.assertTrue(circulation.reserve(another.pk, self.member.pk, "Ani", "Reader", "+37410123456").is_pending)

    def test_phone_is_saved_and_prefilled(self):
        self.reserve()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.phone, "+37410123456")
        self.client.force_login(self.member)
        response = self.client.get(reverse("book_detail", args=[self.book.pk]))
        self.assertEqual(response.context["form"].initial["phone"], "+37410123456")

    def test_password_whitespace_is_preserved_for_change_and_confirmation(self):
        original, replacement = "  Lunar!River#9287  ", "  Indigo!River#8137  "
        self.member.set_password(original)
        form = AccountDetailsForm({
            "first_name": "Ani", "last_name": "Reader", "current_password": original,
            "new_password": replacement, "confirm_password": replacement,
        }, user=self.member)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["new_password"], replacement)
        self.assertEqual(form.cleaned_data["current_password"], original)

    @override_settings(MEMBER_RESERVATION_RATE_LIMIT=1)
    def test_member_reservation_churn_is_limited(self):
        self.client.force_login(self.member)
        data = {"book_id": self.book.pk, "first_name": "Ani", "last_name": "Reader", "phone": "+37410123456"}
        self.assertEqual(self.client.post(reverse("process_borrow"), data).status_code, 200)
        Loan.objects.get().release_hold(reason="cancelled")
        response = self.client.post(reverse("process_borrow"), data)
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)


@override_settings(REQUIRE_VERIFIED_MEMBERSHIP=False, BLOCK_BORROWING_ON_OVERDUE=False, BLOCK_BORROWING_ON_OUTSTANDING=False)
class SettlementTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("reader")
        self.staff = User.objects.create_user("librarian", is_staff=True)
        self.book = make_book()
        self.loan = circulation.checkout(self.book.copies.first().pk, self.member.pk, "Ani", "Reader", "+37410123456")
        Loan.objects.filter(pk=self.loan.pk).update(due_date=timezone.localdate() - timedelta(days=10))
        self.loan.mark_returned()
        self.loan.refresh_from_db()

    def pay(self, amount="2.00", key=None, **kwargs):
        return ledger.settle(self.loan.pk, amount=amount, kind="paid", actor=self.staff, idempotency_key=key or uuid4(), **kwargs)

    def test_payments_and_waivers_reduce_balance_without_rewriting_assessment(self):
        self.assertEqual(self.loan.fine_amount, Decimal("5.00"))
        self.pay("2.00")
        ledger.settle(self.loan.pk, amount="1.00", kind="waived", actor=self.staff, idempotency_key=uuid4(), note="Approved hardship waiver")
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.fine_amount, Decimal("5.00"))
        self.assertEqual(self.loan.outstanding, Decimal("2.00"))
        balance = membership.member_balances(self.member.pk)
        self.assertEqual((balance["paid"], balance["waived"], balance["outstanding"]), (Decimal(2), Decimal(1), Decimal(2)))

    def test_duplicate_submission_is_idempotent_and_conflicting_reuse_is_refused(self):
        key = uuid4()
        first, created = self.pay(key=key)
        repeated, created_again = self.pay(key=key)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, repeated.pk)
        self.assertEqual(FineSettlement.objects.count(), 1)
        with self.assertRaises(ledger.LedgerError):
            self.pay("1.00", key=key)

    def test_overpayment_and_invalid_amounts_do_not_create_receipts(self):
        for amount in ("5.01", "-1", "0", "NaN", "1.005"):
            with self.subTest(amount=amount), self.assertRaises(ledger.LedgerError):
                self.pay(amount)
        self.assertFalse(FineSettlement.objects.exists())

    def test_active_loans_cannot_be_settled(self):
        current = circulation.checkout(self.book.copies.last().pk, self.member.pk, "Ani", "Reader", "+37410123456")
        with self.assertRaises(ledger.LedgerError):
            ledger.settle(current.pk, amount="1.00", kind="paid", actor=self.staff, idempotency_key=uuid4())

    def test_admin_cannot_reduce_assessment_below_existing_settlements(self):
        self.pay("4.00")
        self.loan.fine_amount = Decimal("3.00")
        with self.assertRaisesMessage(ValidationError, "recorded payments"):
            self.loan.full_clean()

    def test_balance_policy_clears_after_settlement(self):
        another = make_book("Another title")
        with override_settings(BLOCK_BORROWING_ON_OUTSTANDING=True, MAX_OUTSTANDING_BALANCE=Decimal("0")):
            with self.assertRaises(circulation.CirculationError):
                circulation.reserve(another.pk, self.member.pk, "Ani", "Reader", "+37410123456")
            self.pay("5.00")
            self.assertTrue(circulation.reserve(another.pk, self.member.pk, "Ani", "Reader", "+37410123456").is_pending)


@override_settings(REQUIRE_VERIFIED_MEMBERSHIP=False, BLOCK_BORROWING_ON_OVERDUE=False, BLOCK_BORROWING_ON_OUTSTANDING=False)
class IncidentTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("reader", email="reader@example.com")
        self.staff = User.objects.create_user("clerk", is_staff=True)
        self.book = make_book(copies=2)
        self.loan = circulation.reserve(self.book.pk, self.member.pk, "Ani", "Reader", "+37410123456")

    def record(self, action="damaged", amount="0.00", key=None):
        return incidents.record_incident(self.loan.copy_id, action=action, reason="Desk inspection", compensation_amount=amount, actor=self.staff, idempotency_key=key or uuid4())

    def test_withdrawn_pending_copy_is_replaced_without_changing_deadline(self):
        deadline = self.loan.hold_expires_at
        incident, created = self.record()
        self.loan.refresh_from_db()
        replacement = incident.replacement_loan
        self.assertTrue(created)
        self.assertEqual(self.loan.close_reason, "replaced")
        self.assertEqual(self.loan.copy.status, "damaged")
        self.assertEqual(replacement.hold_expires_at, deadline)
        self.assertEqual(replacement.member_id, self.member.pk)
        self.assertEqual(Loan.objects.active().count(), 1)
        self.assertEqual(replacement.copy.status, "reserved")

    def test_pending_reader_is_not_charged_for_a_copy_never_handed_over(self):
        with self.assertRaises(incidents.IncidentError):
            self.record(amount="20.00")
        self.assertEqual(BookCopy.objects.get(pk=self.loan.copy_id).status, "reserved")
        self.assertFalse(CopyIncident.objects.exists())

    def test_loss_closes_actual_loan_records_compensation_and_preserves_withdrawal(self):
        self.loan.confirm_pickup()
        Loan.objects.filter(pk=self.loan.pk).update(due_date=timezone.localdate() - timedelta(days=2))
        incident, _ = self.record(action="lost", amount="100.00")
        self.loan.refresh_from_db()
        self.assertTrue(self.loan.is_closed)
        self.assertEqual(self.loan.close_reason, "lost")
        self.assertEqual(self.loan.total_charge, Decimal("101.00"))
        self.assertEqual(self.loan.copy.status, "lost")
        self.assertIsNone(incident.replacement_loan)

    def test_duplicate_incident_never_creates_a_second_replacement(self):
        key = uuid4()
        first, _ = self.record(key=key)
        second, created = self.record(key=key)
        self.assertEqual(first.pk, second.pk)
        self.assertFalse(created)
        self.assertEqual(Loan.objects.count(), 2)

    def test_guest_replacement_stays_private_and_accessible_from_original_session(self):
        guest_book = make_book("Guest replacement", copies=2)
        response = self.client.post(reverse("process_borrow"), {
            "book_id": guest_book.pk, "first_name": "Guest", "last_name": "Reader", "phone": "+37455123456",
        })
        self.assertEqual(response.status_code, 200)
        original = Loan.objects.get(copy__book=guest_book)
        incident, _ = incidents.record_incident(
            original.copy_id, action="damaged", reason="Spine damaged", actor=self.staff, idempotency_key=uuid4(),
        )
        replacement_url = reverse("borrow_slip", args=[incident.replacement_loan.borrow_token])
        self.assertEqual(self.client.get(replacement_url).status_code, 200)
        from django.test import Client

        self.assertEqual(Client().get(replacement_url).status_code, 404)
        self.assertEqual(self.client.get(reverse("book_detail", args=[guest_book.pk])).context["my_loan"].pk, incident.replacement_loan_id)

    def test_restoration_is_not_allowed_while_a_copy_is_out(self):
        with self.assertRaises(incidents.IncidentError):
            self.record(action="restored")
        self.loan.confirm_pickup()
        self.record(action="lost")
        restored, _ = self.record(action="restored")
        self.assertEqual(BookCopy.objects.get(pk=self.loan.copy_id).status, "available")


@override_settings(REQUIRE_VERIFIED_MEMBERSHIP=False)
class StaffPolicyTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("ani@example.com", email="ani@example.com", first_name="Ani", last_name="Reader")
        self.staff = User.objects.create_user("clerk", is_staff=True)
        self.book = make_book()
        self.profile = membership.profile_for(self.member)
        self.loan = circulation.reserve(self.book.pk, self.member.pk, "Ani", "Reader", "+37410123456")

    def grant(self, *names):
        self.staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="core", codename__in=names))
        self.client.force_login(self.staff)

    def test_reader_directory_and_membership_changes_have_separate_permissions(self):
        self.grant("view_loan", "view_readerprofile")
        response = self.client.get(reverse("readers"), {"q": self.profile.card_number})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertEqual(self.client.post(reverse("reader_update", args=[self.member.pk]), {}).status_code, 403)

    def test_financial_and_incident_actions_need_specific_permissions(self):
        self.grant("view_loan", "change_loan")
        self.assertEqual(self.client.post(reverse("settle_loan", args=[self.loan.pk]), {}).status_code, 403)
        self.assertEqual(self.client.post(reverse("copy_incident", args=[self.loan.copy_id]), {}).status_code, 403)

    def test_membership_update_records_verification_and_normalized_phone(self):
        self.grant("view_loan", "view_readerprofile", "change_readerprofile")
        response = self.client.post(reverse("reader_update", args=[self.member.pk]), {
            "phone": "+374 (10) 123-456", "status": "suspended", "verified": "on",
            "membership_expires_on": "2030-12-31", "staff_note": "Membership checked at the desk",
        })
        self.assertEqual(response.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.phone, "+37410123456")
        self.assertTrue(self.profile.is_verified)
        self.assertEqual(self.profile.status, "suspended")

    def test_desk_search_finds_names_phones_cards_and_book_titles(self):
        self.grant("view_loan")
        for q in ("Ani Reader", "+37410123456", self.profile.card_number, self.book.title):
            with self.subTest(q=q):
                response = self.client.get(reverse("desk"), {"q": q})
                self.assertEqual(response.context["page"].paginator.count, 1)

    def test_dedicated_checkout_records_walk_in_and_no_second_copy_issue(self):
        self.loan.release_hold(reason="cancelled")
        self.grant("view_loan", "add_loan")
        data = {"copy_code": self.loan.copy.barcode, "reader": self.profile.card_number}
        response = self.client.post(reverse("walkin_checkout"), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Loan.objects.on_loan().count(), 1)
        repeated = self.client.post(reverse("walkin_checkout"), data)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(Loan.objects.on_loan().count(), 1)


from .test_concurrency import needs_postgres, run_parallel


@needs_postgres
@override_settings(REQUIRE_VERIFIED_MEMBERSHIP=False, BLOCK_BORROWING_ON_OVERDUE=False, BLOCK_BORROWING_ON_OUTSTANDING=False)
class LedgerConcurrencyTests(TransactionTestCase):
    def test_simultaneous_payments_cannot_exceed_the_closed_loan_balance(self):
        member = User.objects.create_user("reader")
        staff = User.objects.create_user("desk", is_staff=True)
        copy = make_book("Concurrent settlement", copies=1).copies.get()
        loan = circulation.checkout(copy.pk, member.pk, "A", "Reader", "+37410123456")
        Loan.objects.filter(pk=loan.pk).update(due_date=timezone.localdate() - timedelta(days=10))
        loan.mark_returned()

        def pay(index):
            try:
                ledger.settle(loan.pk, amount="3.00", kind="paid", actor=staff, idempotency_key=uuid4())
                return True
            except ledger.LedgerError:
                return False

        self.assertEqual(sorted(run_parallel(2, pay)), [False, True])
        loan.refresh_from_db()
        self.assertEqual(loan.outstanding, Decimal("2.00"))
        self.assertEqual(FineSettlement.objects.count(), 1)
