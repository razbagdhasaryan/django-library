"""Django admin integrity: loan-related fields cannot be edited without the matching state transition.

The rule these tests pin down: a copy's status and a loan's state/dates change only through
``Loan.confirm_pickup`` / ``release_hold`` / ``mark_returned`` (the actions on the Loans list). The admin forms
may correct descriptive fields, and nothing a form can post may leave a copy marked differently from its loan.
"""
import uuid
from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib import admin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from .admin import BookAdmin
from .models import Book, BookCopy, Loan
from .tests import STRONG_PASSWORD, make_book

TODAY = timezone.localdate


def open_hold(copy, phone="+37400000001"):
    """A hold exactly as the site places it: copy set aside, nothing handed over."""
    loan = Loan.objects.create(
        copy=copy, borrower_first_name="Ann", borrower_last_name="Reader", borrower_phone=phone,
        due_date=TODAY() + timedelta(days=14), hold_expires_at=timezone.now() + timedelta(hours=48),
        transaction_code=Loan.new_transaction_code())
    BookCopy.objects.filter(pk=copy.pk).update(status="reserved")
    return loan


def loan_in_state(copy, state):
    loan = open_hold(copy)
    if state == Loan.PENDING:
        return loan
    if state == Loan.UNCLAIMED:
        assert loan.release_hold()
        return loan
    assert loan.confirm_pickup()
    if state == Loan.RETURNED:
        # Two days late, so a fine is stored and there is something to adjust.
        Loan.objects.filter(pk=loan.pk).update(due_date=TODAY() - timedelta(days=2))
        loan.refresh_from_db()
        assert loan.mark_returned()
    loan.refresh_from_db()
    return loan


def _value(bound_field):
    value = bound_field.value()
    return "" if value is None else str(value)


def form_data(form, **overrides):
    """What a browser would send back for this admin form, untouched, plus the given changes."""
    data = {name: _value(form[name]) for name in form.fields}
    data.update(overrides)
    return data


def page_data(page, **overrides):
    """Same for a whole change page: the main form plus the management data and rows of its inline formsets."""
    data = form_data(page.context["adminform"].form)
    for inline in page.context["inline_admin_formsets"]:
        formset = inline.formset
        for name, value in formset.management_form.initial.items():
            data[f"{formset.prefix}-{name}"] = str(value)
        for form in formset.forms:
            for name in form.fields:
                data[form.add_prefix(name)] = _value(form[name])
    data.update(overrides)
    return data


class AdminCase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", "a@example.com", STRONG_PASSWORD)
        self.client.force_login(self.admin)
        self.book = make_book("Integrity", copies=3)
        self.copy, self.other_copy, self.spare = self.book.copies.order_by("pk")

    def snapshot(self, loan):
        loan.refresh_from_db()
        return {
            "copy": loan.copy_id, "state": loan.state, "copy_status": BookCopy.objects.get(pk=loan.copy_id).status,
            "other_copy_status": BookCopy.objects.get(pk=self.other_copy.pk).status,
            "code": loan.transaction_code, "token": loan.borrow_token, "return_date": loan.return_date,
            "picked_up_at": loan.picked_up_at, "hold_expires_at": loan.hold_expires_at,
            "loan_date": loan.loan_date,
        }

    def change_url(self, loan):
        return reverse("admin:core_loan_change", args=[loan.pk])

    def change_form(self, loan):
        page = self.client.get(self.change_url(loan))
        self.assertEqual(page.status_code, 200)
        return page, page.context["adminform"].form

    def post_change(self, loan, **overrides):
        _, form = self.change_form(loan)
        return self.client.post(self.change_url(loan), form_data(form, **overrides))


class ExistingLoanTests(AdminCase):
    """The hole that was reported: changing the copy of an existing loan."""

    def test_the_copy_of_an_existing_loan_cannot_be_changed(self):
        for state in (Loan.PENDING, Loan.ON_LOAN, Loan.RETURNED, Loan.UNCLAIMED):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                before = self.snapshot(loan)

                page, form = self.change_form(loan)
                self.assertNotIn("copy", form.fields)  # shown as text, not as a dropdown

                self.post_change(loan, copy=self.other_copy.pk)  # a hand-made POST gets the same answer
                self.assertEqual(self.snapshot(loan), before)

    def test_the_model_refuses_a_different_copy_for_any_form(self):
        # Not only the admin: any ModelForm over Loan that exposes the copy is refused by Loan.clean().
        loan = loan_in_state(self.copy, Loan.ON_LOAN)
        Form = forms.modelform_factory(Loan, fields=["copy", "due_date"])
        form = Form({"copy": self.other_copy.pk, "due_date": loan.due_date.isoformat()}, instance=loan)
        self.assertFalse(form.is_valid())
        self.assertIn("copy of an existing hold or loan cannot be changed", form.non_field_errors()[0])
        # The same form with the copy unchanged is fine.
        same = Form({"copy": self.copy.pk, "due_date": loan.due_date.isoformat()}, instance=loan)
        self.assertTrue(same.is_valid(), same.errors)

    def test_full_clean_refuses_a_changed_copy_in_every_state(self):
        for state in (Loan.PENDING, Loan.ON_LOAN, Loan.RETURNED, Loan.UNCLAIMED):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                loan.copy = self.other_copy
                with self.assertRaises(ValidationError):
                    loan.full_clean()

    def test_the_transaction_code_cannot_be_changed(self):
        loan = loan_in_state(self.copy, Loan.PENDING)
        before = self.snapshot(loan)
        _, form = self.change_form(loan)
        self.assertNotIn("transaction_code", form.fields)
        self.post_change(loan, transaction_code="HACKED01")
        self.assertEqual(self.snapshot(loan), before)
        loan.transaction_code = "HACKED01"
        with self.assertRaises(ValidationError):
            loan.full_clean()

    def test_state_and_date_stamps_cannot_be_posted_in(self):
        # Setting return_date by hand would close the loan without freeing the copy; picked_up_at would start a
        # loan without marking the copy as borrowed. Neither is a form field, so neither can be posted.
        stamps = {
            "return_date": TODAY().isoformat(),
            "picked_up_at": timezone.now().isoformat(),
            "hold_expires_at": (timezone.now() - timedelta(days=3)).isoformat(),
            "loan_date": "2001-01-01",
            "borrow_token": str(uuid.uuid4()),
        }
        for state in (Loan.PENDING, Loan.ON_LOAN, Loan.RETURNED, Loan.UNCLAIMED):
            BookCopy.objects.all().update(status="available")
            Loan.objects.all().delete()
            loan = loan_in_state(self.copy, state)
            before = self.snapshot(loan)
            _, form = self.change_form(loan)
            for name, value in stamps.items():
                with self.subTest(state=state, field=name):
                    self.assertNotIn(name, form.fields)
                    self.post_change(loan, **{name: value})
                    self.assertEqual(self.snapshot(loan), before)

    def test_every_loan_field_posted_in_every_state_keeps_copy_and_loan_in_step(self):
        """Attack matrix: tamper with each field in turn; state, copy and copy status never move."""
        tampered = {
            "copy": self.other_copy.pk, "member": self.admin.pk, "transaction_code": "HACKED01",
            "borrow_token": str(uuid.uuid4()), "loan_date": "2001-01-01", "due_date": "2001-01-01",
            "return_date": TODAY().isoformat(), "picked_up_at": timezone.now().isoformat(),
            "hold_expires_at": "2001-01-01T00:00:00Z", "fine_amount": "99.00",
        }
        for state in (Loan.PENDING, Loan.ON_LOAN, Loan.RETURNED, Loan.UNCLAIMED):
            for field, value in tampered.items():
                with self.subTest(state=state, field=field):
                    BookCopy.objects.all().update(status="available")
                    Loan.objects.all().delete()
                    loan = loan_in_state(self.copy, state)
                    before = self.snapshot(loan)
                    self.post_change(loan, **{field: value})
                    self.assertEqual(self.snapshot(loan), before)

    def test_descriptive_fields_can_still_be_corrected(self):
        for state in (Loan.PENDING, Loan.ON_LOAN, Loan.RETURNED, Loan.UNCLAIMED):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                before = self.snapshot(loan)
                response = self.post_change(loan, borrower_phone="+37411223344", borrower_last_name="Corrected")
                self.assertEqual(response.status_code, 302)
                loan.refresh_from_db()
                self.assertEqual((loan.borrower_phone, loan.borrower_last_name), ("+37411223344", "Corrected"))
                self.assertEqual(self.snapshot(loan), before)  # same copy, same state, same stamps


class DueDateAndFineTests(AdminCase):
    def test_due_date_is_editable_only_while_on_loan(self):
        for state, editable in ((Loan.PENDING, False), (Loan.ON_LOAN, True), (Loan.RETURNED, False),
                                (Loan.UNCLAIMED, False)):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                original = loan.due_date
                new = TODAY() + timedelta(days=30)
                _, form = self.change_form(loan)
                self.assertEqual("due_date" in form.fields, editable)
                self.post_change(loan, due_date=new.isoformat())
                loan.refresh_from_db()
                self.assertEqual(loan.due_date, new if editable else original)

    def test_the_model_refuses_a_due_date_change_outside_a_loan(self):
        for state in (Loan.PENDING, Loan.RETURNED, Loan.UNCLAIMED):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                loan.due_date = loan.due_date + timedelta(days=9)
                with self.assertRaises(ValidationError):
                    loan.full_clean()

    def test_a_due_date_before_the_pickup_day_is_refused(self):
        loan = loan_in_state(self.copy, Loan.ON_LOAN)
        response = self.post_change(loan, due_date=(TODAY() - timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 200)  # form shown again with the error
        self.assertContains(response, "cannot be before the day the book was picked up")
        loan.refresh_from_db()
        self.assertEqual(loan.due_date, TODAY() + timedelta(days=14))

    def test_fine_is_editable_only_on_a_returned_loan(self):
        for state, editable in ((Loan.PENDING, False), (Loan.ON_LOAN, False), (Loan.RETURNED, True),
                                (Loan.UNCLAIMED, False)):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                original = loan.fine_amount
                _, form = self.change_form(loan)
                self.assertEqual("fine_amount" in form.fields, editable)
                self.post_change(loan, fine_amount="1.50")
                loan.refresh_from_db()
                self.assertEqual(loan.fine_amount, Decimal("1.50") if editable else original)

    def test_a_returned_loan_keeps_the_fine_it_was_given_and_can_be_waived(self):
        loan = loan_in_state(self.copy, Loan.RETURNED)
        self.assertEqual(loan.fine_amount, Decimal("1.00"))  # 2 days late at 0.50
        self.assertEqual(self.post_change(loan, fine_amount="0.00").status_code, 302)
        loan.refresh_from_db()
        self.assertEqual(loan.fine_amount, Decimal("0.00"))

    def test_a_negative_fine_is_refused(self):
        loan = loan_in_state(self.copy, Loan.RETURNED)
        response = self.post_change(loan, fine_amount="-5.00")
        self.assertEqual(response.status_code, 200)
        loan.refresh_from_db()
        self.assertEqual(loan.fine_amount, Decimal("1.00"))
        loan.fine_amount = Decimal("-5.00")
        with self.assertRaises(ValidationError):
            loan.full_clean()

    def test_the_model_refuses_a_fine_on_a_hold_or_a_loan_in_progress(self):
        for state in (Loan.PENDING, Loan.ON_LOAN, Loan.UNCLAIMED):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                loan.fine_amount = Decimal("3.00")
                with self.assertRaises(ValidationError):
                    loan.full_clean()


class LoanDeletionTests(AdminCase):
    def delete_url(self, loan):
        return reverse("admin:core_loan_delete", args=[loan.pk])

    def test_an_open_hold_or_loan_cannot_be_deleted(self):
        for state in (Loan.PENDING, Loan.ON_LOAN):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                before = self.snapshot(loan)
                self.assertEqual(self.client.get(self.delete_url(loan)).status_code, 403)
                self.assertEqual(self.client.post(self.delete_url(loan), {"post": "yes"}).status_code, 403)
                self.assertTrue(Loan.objects.filter(pk=loan.pk).exists())
                self.assertEqual(self.snapshot(loan), before)  # the copy is still marked as taken, by its loan
                change_page = self.client.get(self.change_url(loan))
                self.assertFalse(change_page.context["show_delete_link"])
                self.assertNotContains(change_page, 'class="deletelink"')

    def test_there_is_no_bulk_delete(self):
        loan = loan_in_state(self.copy, Loan.ON_LOAN)
        before = self.snapshot(loan)
        url = reverse("admin:core_loan_changelist")
        page = self.client.get(url)
        choices = [value for value, _ in page.context["action_form"].fields["action"].choices]
        self.assertNotIn("delete_selected", choices)
        self.assertEqual(set(choices) - {""}, {"confirm_pickup", "cancel_hold", "mark_as_returned"})
        self.client.post(url, {"action": "delete_selected", "_selected_action": [loan.pk], "post": "yes"})
        self.assertTrue(Loan.objects.filter(pk=loan.pk).exists())
        self.assertEqual(self.snapshot(loan), before)

    def test_a_closed_record_can_be_deleted_and_the_copy_is_left_alone(self):
        # History of a copy that has since been lent again: deleting the old record must not free the copy.
        old = loan_in_state(self.copy, Loan.RETURNED)
        current = open_hold(self.copy, phone="+37400000002")
        self.assertEqual(self.client.get(self.delete_url(old)).status_code, 200)
        self.assertEqual(self.client.post(self.delete_url(old), {"post": "yes"}).status_code, 302)
        self.assertFalse(Loan.objects.filter(pk=old.pk).exists())
        self.assertTrue(Loan.objects.filter(pk=current.pk).exists())
        self.copy.refresh_from_db()
        self.assertEqual(self.copy.status, "reserved")

    def test_a_lapsed_hold_can_be_deleted(self):
        lapsed = loan_in_state(self.copy, Loan.UNCLAIMED)
        self.assertEqual(self.client.post(self.delete_url(lapsed), {"post": "yes"}).status_code, 302)
        self.assertFalse(Loan.objects.filter(pk=lapsed.pk).exists())
        self.copy.refresh_from_db()
        self.assertEqual(self.copy.status, "available")


class DeskLoanTests(AdminCase):
    """A loan typed in at the admin is a handover at the desk."""

    add_url = property(lambda self: reverse("admin:core_loan_add"))

    def post_add(self, copy, **extra):
        data = {"copy": copy.pk, "borrower_first_name": "Ara", "borrower_last_name": "P",
                "borrower_phone": "+37400000077", "due_date": (TODAY() + timedelta(days=14)).isoformat()}
        data.update(extra)
        return self.client.post(self.add_url, data)

    def test_only_copies_on_the_shelf_are_offered(self):
        for copy, status in ((self.other_copy, "reserved"), (self.spare, "borrowed")):
            BookCopy.objects.filter(pk=copy.pk).update(status=status)
        BookCopy.objects.create(book=self.book, barcode="LOST-1", location="Hall", status="lost")
        BookCopy.objects.create(book=self.book, barcode="DMG-1", location="Hall", status="damaged")
        page = self.client.get(self.add_url)
        self.assertEqual(page.status_code, 200)
        offered = set(page.context["adminform"].form.fields["copy"].queryset.values_list("pk", flat=True))
        self.assertEqual(offered, {self.copy.pk})  # not reserved, borrowed, lost or damaged ones

    def test_a_copy_that_is_not_on_the_shelf_is_refused(self):
        for status in ("reserved", "borrowed", "lost", "damaged"):
            with self.subTest(status=status):
                BookCopy.objects.filter(pk=self.copy.pk).update(status=status)
                response = self.post_add(self.copy)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(Loan.objects.exists())
                self.copy.refresh_from_db()
                self.assertEqual(self.copy.status, status)

    def test_a_desk_loan_starts_the_loan_and_marks_the_copy(self):
        response = self.post_add(self.copy)
        self.assertEqual(response.status_code, 302)
        loan = Loan.objects.get()
        self.copy.refresh_from_db()
        self.assertEqual((loan.state, self.copy.status), (Loan.ON_LOAN, "borrowed"))
        self.assertIsNotNone(loan.picked_up_at)
        self.assertRegex(loan.transaction_code, r"^[0-9A-F]{8}$")
        self.assertIsNone(loan.return_date)

    def test_a_desk_loan_cannot_be_given_a_code_a_fine_or_a_return_date(self):
        response = self.post_add(self.copy, transaction_code="MYCODE", fine_amount="50.00",
                                 return_date=TODAY().isoformat(), picked_up_at="", hold_expires_at="2001-01-01T00:00:00Z")
        self.assertEqual(response.status_code, 302)
        loan = Loan.objects.get()
        self.assertNotEqual(loan.transaction_code, "MYCODE")
        self.assertEqual(loan.fine_amount, Decimal("0.00"))
        self.assertEqual(loan.state, Loan.ON_LOAN)
        self.assertIsNone(loan.hold_expires_at)

    def test_the_same_copy_cannot_be_lent_twice(self):
        self.assertEqual(self.post_add(self.copy).status_code, 302)
        second = self.post_add(self.copy, borrower_phone="+37400000088")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(Loan.objects.count(), 1)

    def test_a_due_date_in_the_past_is_refused(self):
        response = self.post_add(self.copy, due_date=(TODAY() - timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "cannot be in the past")
        self.assertFalse(Loan.objects.exists())
        self.copy.refresh_from_db()
        self.assertEqual(self.copy.status, "available")

    def test_the_form_suggests_the_standard_loan_period(self):
        page = self.client.get(self.add_url)
        self.assertEqual(page.context["adminform"].form.initial["due_date"], TODAY() + timedelta(days=14))
        for name in ("transaction_code", "fine_amount", "return_date", "picked_up_at"):
            self.assertNotIn(name, page.context["adminform"].form.fields)


class CopyStatusTests(AdminCase):
    """Reserved/Borrowed belong to holds and loans; by hand a copy can only be withdrawn or put back."""

    def test_a_new_copy_cannot_start_as_reserved_or_borrowed(self):
        for status in ("reserved", "borrowed"):
            with self.subTest(status=status):
                with self.assertRaises(ValidationError):
                    BookCopy(book=self.book, barcode=f"NEW-{status}", location="Hall", status=status).full_clean()
        for status in ("available", "lost", "damaged"):
            BookCopy(book=self.book, barcode=f"NEW-{status}", location="Hall", status=status).full_clean()

    def test_a_free_copy_cannot_be_set_to_reserved_or_borrowed_by_hand(self):
        for status in ("reserved", "borrowed"):
            with self.subTest(status=status):
                self.copy.status = status
                with self.assertRaises(ValidationError):
                    self.copy.full_clean()

    def test_a_copy_with_an_open_hold_or_loan_cannot_be_put_back_on_the_shelf(self):
        for state in (Loan.PENDING, Loan.ON_LOAN):
            with self.subTest(state=state):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan_in_state(self.copy, state)
                copy = BookCopy.objects.get(pk=self.copy.pk)
                copy.status = "available"
                with self.assertRaises(ValidationError):
                    copy.full_clean()

    def test_a_copy_with_an_open_hold_can_be_withdrawn(self):
        for status in ("lost", "damaged"):
            with self.subTest(status=status):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan_in_state(self.copy, Loan.PENDING)
                copy = BookCopy.objects.get(pk=self.copy.pk)
                copy.status = status
                copy.full_clean()  # no error

    def test_a_stuck_copy_can_be_repaired_by_hand(self):
        # Status says "borrowed" but no open loan exists (left over from older data): staff can fix it.
        for stuck in ("borrowed", "reserved"):
            with self.subTest(status=stuck):
                BookCopy.objects.filter(pk=self.copy.pk).update(status=stuck)
                copy = BookCopy.objects.get(pk=self.copy.pk)
                copy.status = "available"
                copy.full_clean()

    def test_an_untouched_status_does_not_block_other_edits(self):
        BookCopy.objects.filter(pk=self.copy.pk).update(status="borrowed")  # out of step, left as it is
        copy = BookCopy.objects.get(pk=self.copy.pk)
        copy.location = "Reading room"
        copy.full_clean()

    def test_the_admin_form_refuses_the_same_changes(self):
        url = reverse("admin:core_bookcopy_change", args=[self.copy.pk])

        def post(status, **extra):
            page = self.client.get(url)
            return self.client.post(url, page_data(page, status=status, **extra))

        for status in ("borrowed", "reserved"):
            response = post(status)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "set by holds and loans")
            self.copy.refresh_from_db()
            self.assertEqual(self.copy.status, "available")

        loan = loan_in_state(self.copy, Loan.PENDING)
        response = post("available")  # the form was loaded after the hold was placed
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "open hold or loan")
        self.copy.refresh_from_db()
        self.assertEqual((self.copy.status, loan.state), ("reserved", Loan.PENDING))

        self.assertEqual(post("lost").status_code, 302)  # withdrawing it is allowed
        self.copy.refresh_from_db()
        self.assertEqual(self.copy.status, "lost")

    def test_the_inline_on_the_book_page_is_guarded_too(self):
        request = RequestFactory().get("/")
        request.user = self.admin
        inline = BookAdmin(Book, admin.site).get_inline_instances(request, self.book)[0]
        FormSet = inline.get_formset(request, self.book)

        def submit(status):
            return FormSet({
                "copies-TOTAL_FORMS": "1", "copies-INITIAL_FORMS": "1",
                "copies-MIN_NUM_FORMS": "0", "copies-MAX_NUM_FORMS": "1000",
                "copies-0-id": self.copy.pk, "copies-0-book": self.book.pk, "copies-0-barcode": self.copy.barcode,
                "copies-0-location": self.copy.location, "copies-0-status": status,
            }, instance=self.book)

        refused = submit("borrowed")
        self.assertFalse(refused.is_valid())
        self.assertIn("set by holds and loans", str(refused.errors))
        self.assertTrue(submit("lost").is_valid())

    def test_the_book_of_a_copy_with_loan_history_is_fixed(self):
        loan_in_state(self.copy, Loan.RETURNED)
        other_book = make_book("Elsewhere", copies=0)
        url = reverse("admin:core_bookcopy_change", args=[self.copy.pk])
        page = self.client.get(url)
        self.assertNotIn("book", page.context["adminform"].form.fields)
        self.client.post(url, page_data(page, book=other_book.pk))
        self.copy.refresh_from_db()
        self.assertEqual(self.copy.book_id, self.book.pk)
        self.copy.book = other_book
        with self.assertRaises(ValidationError):
            self.copy.full_clean()

    def test_a_copy_without_loans_can_still_be_moved_to_another_book(self):
        other_book = make_book("Elsewhere", copies=0)
        url = reverse("admin:core_bookcopy_change", args=[self.spare.pk])
        page = self.client.get(url)
        self.assertIn("book", page.context["adminform"].form.fields)
        response = self.client.post(url, page_data(page, book=other_book.pk))
        self.assertEqual(response.status_code, 302)
        self.spare.refresh_from_db()
        self.assertEqual(self.spare.book_id, other_book.pk)


class StaleRecordTests(AdminCase):
    """A form is loaded a moment before it is saved. If a pickup, return or cancellation goes through in
    between, saving the old values would put the old stamps back and leave the copy's status out of step."""

    def test_a_loan_loaded_before_a_transition_cannot_be_saved_over_it(self):
        transitions = {
            "pickup": (Loan.PENDING, lambda loan: loan.confirm_pickup()),
            "cancellation": (Loan.PENDING, lambda loan: loan.release_hold()),
            "return": (Loan.ON_LOAN, lambda loan: loan.mark_returned()),
        }
        for name, (state, transition) in transitions.items():
            with self.subTest(transition=name):
                BookCopy.objects.all().update(status="available")
                Loan.objects.all().delete()
                loan = loan_in_state(self.copy, state)
                loaded_by_the_form = Loan.objects.get(pk=loan.pk)
                self.assertTrue(transition(Loan.objects.get(pk=loan.pk)))  # someone else, in the meantime
                loaded_by_the_form.borrower_phone = "+37411223344"
                with self.assertRaises(ValidationError) as caught:
                    loaded_by_the_form.full_clean()
                self.assertIn("changed by someone else", str(caught.exception))

    def test_a_record_that_is_up_to_date_saves_normally(self):
        loan = loan_in_state(self.copy, Loan.PENDING)
        fresh = Loan.objects.get(pk=loan.pk)
        fresh.borrower_phone = "+37411223344"
        fresh.full_clean()

    def test_a_page_loaded_before_a_pickup_does_not_undo_it(self):
        loan = loan_in_state(self.copy, Loan.PENDING)
        page, form = self.change_form(loan)
        data = form_data(form, borrower_phone="+37411223344")
        Loan.objects.get(pk=loan.pk).confirm_pickup()  # the librarian next to you confirms the pickup meanwhile
        self.client.post(self.change_url(loan), data)
        loan.refresh_from_db()
        self.copy.refresh_from_db()
        # Whatever the form said about the phone number, the loan is still on loan and the copy still borrowed.
        self.assertEqual((loan.state, self.copy.status), (Loan.ON_LOAN, "borrowed"))
        self.assertIsNotNone(loan.picked_up_at)
