"""Online requests are holds; only a librarian's confirmation turns them into loans."""
import importlib
from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.apps import apps
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .barcode_utils import slip_summary
from .models import BookCopy, HolderLock, Loan
from .tests import STRONG_PASSWORD, borrow, make_book


def expire(loan, hours=1):
    Loan.objects.filter(pk=loan.pk).update(hold_expires_at=timezone.now() - timedelta(hours=hours))
    loan.refresh_from_db()
    return loan


class HoldLifecycleTests(TestCase):
    def setUp(self):
        self.book = make_book(copies=2)
        self.response = borrow(self.client, self.book)
        self.loan = Loan.objects.get()

    def test_a_request_sets_a_copy_aside_and_nothing_is_lent(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertEqual(self.loan.state, Loan.PENDING)
        self.assertEqual(self.loan.copy.status, "reserved")
        self.assertIsNone(self.loan.picked_up_at)
        self.assertEqual(self.book.available_copies, 1)
        self.assertEqual(Loan.objects.on_loan().count(), 0)
        self.assertEqual(Loan.objects.pending().count(), 1)
        self.assertEqual(self.response.json()["hold_hours"], 48)

    def test_the_hold_lasts_hold_hours(self):
        remaining = self.loan.hold_expires_at - timezone.now()
        self.assertGreater(remaining, timedelta(hours=47, minutes=55))
        self.assertLessEqual(remaining, timedelta(hours=48))

    @override_settings(HOLD_HOURS=3)
    def test_hold_hours_is_configurable(self):
        other = make_book("Other")
        borrow(self.client, other, phone="+37400000009")
        loan = Loan.objects.get(copy__book=other)
        self.assertLess(loan.hold_expires_at - timezone.now(), timedelta(hours=3, minutes=1))

    def test_confirming_the_pickup_starts_the_loan(self):
        self.assertTrue(self.loan.confirm_pickup())
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.state, Loan.ON_LOAN)
        self.assertEqual(self.loan.copy.status, "borrowed")
        self.assertEqual(self.loan.due_date, timezone.localdate() + timedelta(days=14))
        self.assertIsNotNone(self.loan.picked_up_at)

    def test_confirming_twice_changes_nothing(self):
        self.assertTrue(self.loan.confirm_pickup())
        picked = self.loan.picked_up_at
        self.assertFalse(self.loan.confirm_pickup())
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.picked_up_at, picked)

    def test_a_stale_copy_of_the_loan_cannot_override_a_cancellation(self):
        stale = Loan.objects.get(pk=self.loan.pk)
        self.assertTrue(self.loan.release_hold())
        self.assertFalse(stale.confirm_pickup())  # the row is locked and re-read: the hold is already gone
        self.assertEqual(stale.state, Loan.UNCLAIMED)
        self.assertEqual(stale.copy.status, "available")

    def test_an_expired_hold_cannot_be_picked_up(self):
        expire(self.loan)
        self.assertFalse(self.loan.confirm_pickup())
        self.loan.refresh_from_db()
        self.assertIsNone(self.loan.picked_up_at)
        self.assertEqual(self.loan.copy.status, "reserved")  # still set aside until it is released

    def test_expired_holds_are_released_and_the_copy_goes_back_on_the_shelf(self):
        expire(self.loan)
        self.assertEqual(Loan.objects.release_expired_holds(), 1)
        self.loan.refresh_from_db()
        self.loan.copy.refresh_from_db()
        self.assertEqual(self.loan.state, Loan.UNCLAIMED)
        self.assertEqual(self.loan.fine_amount, Decimal("0.00"))
        self.assertEqual(self.loan.copy.status, "available")
        self.assertEqual(Loan.objects.release_expired_holds(), 0)  # idempotent

    def test_a_live_hold_is_not_released_early(self):
        self.assertEqual(Loan.objects.release_expired_holds(), 0)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.state, Loan.PENDING)

    def test_pages_release_lapsed_holds_so_availability_is_honest(self):
        book = make_book("Single", copies=1)
        borrow(self.client, book, phone="+37400000005")
        lapsed = Loan.objects.get(copy__book=book)
        self.assertContains(self.client.get(reverse("book_detail", args=[book.pk])), "Currently unavailable")
        expire(lapsed)
        self.assertContains(self.client.get(reverse("book_detail", args=[book.pk])), "1 copy available")

    def test_a_new_request_can_take_a_copy_whose_hold_has_lapsed(self):
        book = make_book("Single", copies=1)
        borrow(self.client, book, phone="+37400000005")
        expire(Loan.objects.get(copy__book=book))
        self.assertEqual(borrow(self.client, book, phone="+37400000006").status_code, 200)

    def test_cancelling_a_hold_frees_the_copy_without_a_fine(self):
        self.assertTrue(self.loan.release_hold())
        self.loan.refresh_from_db()
        self.assertEqual((self.loan.state, self.loan.fine_amount), (Loan.UNCLAIMED, Decimal("0.00")))
        self.assertEqual(self.loan.copy.status, "available")
        self.assertFalse(self.loan.release_hold())

    def test_a_loan_that_was_picked_up_cannot_be_cancelled_as_a_hold(self):
        self.loan.confirm_pickup()
        self.assertFalse(self.loan.release_hold())
        self.assertEqual(self.loan.state, Loan.ON_LOAN)

    def test_a_hold_never_accrues_a_fine_or_counts_as_overdue(self):
        Loan.objects.filter(pk=self.loan.pk).update(due_date=timezone.localdate() - timedelta(days=30))
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.calculate_fine(), Decimal("0.00"))
        self.assertFalse(self.loan.is_overdue())
        self.assertEqual(Loan.objects.overdue().count(), 0)

    def test_a_hold_cannot_be_returned(self):
        self.assertFalse(self.loan.mark_returned())
        self.loan.refresh_from_db()
        self.assertEqual((self.loan.state, self.loan.copy.status), (Loan.PENDING, "reserved"))

    def test_a_withdrawn_copy_is_not_handed_over_and_stays_withdrawn_when_the_hold_ends(self):
        self.loan.copy.status = "damaged"
        self.loan.copy.save()
        self.assertFalse(self.loan.confirm_pickup())
        self.assertTrue(self.loan.release_hold())
        self.loan.copy.refresh_from_db()
        self.assertEqual(self.loan.copy.status, "damaged")

    def test_a_copy_cannot_be_held_twice(self):
        book = make_book("Single", copies=1)
        self.assertEqual(borrow(self.client, book, phone="+37400000005").status_code, 200)
        response = borrow(self.client, book, phone="+37400000006")
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "No copies are currently available", status_code=409)

    def test_the_same_borrower_cannot_hold_the_same_book_twice(self):
        response = borrow(self.client, self.book)
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "already have", status_code=409)
        self.assertEqual(Loan.objects.count(), 1)

    def test_the_whole_cycle(self):
        self.assertTrue(self.loan.confirm_pickup())
        self.assertTrue(self.loan.mark_returned())
        self.loan.refresh_from_db()
        self.assertEqual((self.loan.state, self.loan.copy.status), (Loan.RETURNED, "available"))
        self.assertEqual(borrow(self.client, self.book).status_code, 200)

    def test_expire_holds_command(self):
        for n in range(3):
            book = make_book(f"B{n}", copies=1)
            borrow(self.client, book, phone=f"+3740000010{n}")
        for loan in Loan.objects.exclude(pk=self.loan.pk)[:2]:
            expire(loan)
        out = StringIO()
        call_command("expire_holds", stdout=out)
        self.assertIn("Released 2 expired hold(s).", out.getvalue())
        self.assertEqual(Loan.objects.pending().count(), 2)  # the live ones are untouched


class HolderLockTests(TestCase):
    def test_acquire_is_idempotent_and_keys_hide_the_phone_number(self):
        make_book()
        borrow(self.client, make_book("Other"), phone="+37455512345")
        borrow(self.client, make_book("Third"), phone="+37455512345")
        keys = list(HolderLock.objects.values_list("key", flat=True))
        self.assertEqual(len(keys), 1)  # one row per borrower, reused
        self.assertNotIn("55512345", keys[0])


class SlipAndAccountTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD,
                                               first_name="Ani", last_name="Sargsyan")
        self.client.force_login(self.member)
        self.book = make_book("Held Book", copies=1)
        borrow(self.client, self.book)
        self.loan = Loan.objects.get()

    def slip(self):
        return self.client.get(reverse("borrow_slip", args=[self.loan.borrow_token]))

    def test_the_slip_of_a_hold_says_it_is_not_a_loan(self):
        page = self.slip()
        self.assertContains(page, "Your reservation")
        self.assertContains(page, "not a loan yet")
        self.assertContains(page, "Pick up by")
        self.assertNotContains(page, "Due date")

    def test_the_slip_changes_with_the_state(self):
        self.loan.confirm_pickup()
        page = self.slip()
        self.assertContains(page, "Your borrow slip")
        self.assertContains(page, "Due date")
        self.loan.mark_returned()
        self.assertContains(self.slip(), '<span class="badge">Returned</span>', html=True)
        self.assertContains(self.slip(), "Closed on")

    def test_the_slip_of_a_lapsed_hold(self):
        expire(self.loan)
        page = self.slip()  # the page releases the hold first
        self.assertContains(page, "Hold lapsed")
        self.assertContains(page, "Reserve again")

    def test_pdf_slips_for_every_state(self):
        for step in (lambda: None, self.loan.confirm_pickup, self.loan.mark_returned):
            step()
            response = self.client.get(reverse("borrow_slip_pdf", args=[self.loan.borrow_token]))
            self.assertEqual(response.status_code, 200)
            self.assertTrue(b"".join(response.streaming_content if response.streaming else [response.content]).startswith(b"%PDF"))

    def test_slip_summaries(self):
        heading, lines, note = slip_summary(self.loan)
        self.assertIn("NOT a loan yet", heading)
        self.assertTrue(any(line.startswith("Pick up by:") for line in lines))
        self.assertFalse(any("Due date" in line for line in lines))
        self.loan.confirm_pickup()
        self.assertTrue(any("Due date" in line for line in slip_summary(self.loan)[1]))

    def test_account_lists_the_hold_but_does_not_count_it_as_a_loan(self):
        page = self.client.get(reverse("account"))
        self.assertContains(page, "Held Book")
        self.assertContains(page, "On hold")
        self.assertEqual(page.context["stats"]["holds"], 1)
        self.assertEqual((page.context["stats"]["current"], page.context["stats"]["total"]), (0, 0))

    def test_account_counts_it_once_it_is_picked_up(self):
        self.loan.confirm_pickup()
        stats = self.client.get(reverse("account")).context["stats"]
        self.assertEqual((stats["holds"], stats["current"], stats["total"], stats["this_year"]), (0, 1, 1, 1))

    def test_a_lapsed_hold_is_shown_as_not_collected_and_is_not_a_loan(self):
        expire(self.loan)
        page = self.client.get(reverse("account"))
        self.assertEqual(page.context["stats"]["total"], 0)
        self.assertEqual(page.context["current_loans"], [])
        self.assertContains(self.client.get(reverse("account"), {"tab": "history"}), "Hold lapsed")

    def test_book_page_explains_the_hold(self):
        other = make_book("Another")
        page = self.client.get(reverse("book_detail", args=[other.pk]))
        self.assertContains(page, "Confirm reservation")
        self.assertContains(page, "48 hours")
        self.assertContains(page, "loan starts when you collect it")


class AdminDeskTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", STRONG_PASSWORD)
        self.client.force_login(self.admin)
        self.book = make_book(copies=2)
        borrow(self.client_class(), self.book)
        self.loan = Loan.objects.get()
        self.url = reverse("admin:core_loan_changelist")

    def act(self, action, *loans):
        return self.client.post(self.url, {"action": action, "_selected_action": [l.pk for l in loans]}, follow=True)

    def test_confirm_pickup_action(self):
        response = self.act("confirm_pickup", self.loan)
        self.assertContains(response, "1 pickup(s) confirmed.")
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.state, Loan.ON_LOAN)

    def test_confirm_pickup_skips_what_is_not_a_live_hold(self):
        expire(self.loan)
        response = self.act("confirm_pickup", self.loan)
        self.assertContains(response, "1 skipped")
        self.assertNotContains(response, "pickup(s) confirmed")

    def test_cancel_hold_action(self):
        self.assertContains(self.act("cancel_hold", self.loan), "1 hold(s) cancelled.")
        self.loan.refresh_from_db()
        self.assertEqual((self.loan.state, self.loan.copy.status), (Loan.UNCLAIMED, "available"))

    def test_return_action_skips_holds(self):
        response = self.act("mark_as_returned", self.loan)
        self.assertContains(response, "1 skipped")
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.state, Loan.PENDING)

    def test_status_filter_and_list_columns(self):
        other = make_book("Out", copies=1)
        borrow(self.client_class(), other, phone="+37400000044")
        Loan.objects.get(copy__book=other).confirm_pickup()
        pending = self.client.get(self.url, {"state": "pending"})
        self.assertEqual([l.pk for l in pending.context["cl"].result_list], [self.loan.pk])
        on_loan = self.client.get(self.url, {"state": "on_loan"})
        self.assertEqual([l.copy.book.title for l in on_loan.context["cl"].result_list], ["Out"])
        self.assertContains(pending, "Awaiting pickup")

    def test_changelist_releases_lapsed_holds(self):
        expire(self.loan)
        self.client.get(self.url)
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.state, Loan.UNCLAIMED)

    def test_a_loan_entered_at_the_desk_is_a_handover(self):
        copy = BookCopy.objects.filter(status="available").first()
        response = self.client.post(reverse("admin:core_loan_add"), {
            "copy": copy.pk, "borrower_first_name": "Ara", "borrower_last_name": "P", "borrower_phone": "+37400000077",
            "due_date": (timezone.localdate() + timedelta(days=14)).isoformat(), "fine_amount": "0.00",
        })
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["adminform"].errors)
        loan = Loan.objects.get(borrower_phone="+37400000077")
        copy.refresh_from_db()
        self.assertEqual((loan.state, copy.status), (Loan.ON_LOAN, "borrowed"))

    def test_history_inlines_are_read_only(self):
        copy_page = self.client.get(reverse("admin:core_bookcopy_change", args=[self.loan.copy_id]))
        self.assertEqual(copy_page.status_code, 200)
        self.assertNotContains(copy_page, "loans-0-return_date")  # shown as text, not as an editable input


class MigrationBackfillTests(TestCase):
    def test_loans_that_existed_before_the_hold_stage_count_as_picked_up(self):
        book = make_book(copies=2)
        old = Loan.objects.create(copy=book.copies.first(), due_date=timezone.localdate(), transaction_code="OLD000000001")
        Loan.objects.filter(pk=old.pk).update(picked_up_at=None)
        migration = importlib.import_module("core.migrations.0007_pickup_holds_and_holder_lock")
        migration.backfill_pickups(apps, None)
        old.refresh_from_db()
        self.assertIsNotNone(old.picked_up_at)
        self.assertEqual(old.state, Loan.ON_LOAN)
        self.assertEqual(timezone.localtime(old.picked_up_at).date(), old.loan_date)
