from datetime import timedelta

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import circulation
from .models import Book, Loan, SavedBook, WaitEntry
from .test_concurrency import needs_postgres, run_parallel
from .tests import make_book


def reader(name):
    return User.objects.create_user(
        name, email=f"{name}@example.com", first_name=name, last_name="Reader"
    )


def hold(book, member=None, phone="+37410123456"):
    return circulation.reserve(book.pk, member.pk if member else None, "Anna", "Reader", phone)


def wait_for(book, member):
    circulation.join_queue(book.pk, member.pk, member.first_name, member.last_name, "+37410123456")


class ReaderJourneyTests(TestCase):
    def setUp(self):
        self.reader = reader("Ani")
        self.book = make_book("Գիքորը", copies=1, language="Armenian")
        self.url = reverse("reserve_book", args=[self.book.pk])
        self.details = {"first_name": "Անի", "last_name": "Ավագյան", "phone": "+374 (10) 123456"}

    def test_html_reservation_cancel_and_private_guest_slip(self):
        result = self.client.post(self.url, self.details)
        loan = Loan.objects.get()
        self.assertRedirects(result, reverse("borrow_slip", args=[loan.borrow_token]))
        self.assertEqual(loan.borrower_phone, "+37410123456")
        cancel = reverse("loan_action", args=[loan.borrow_token, "cancel"])
        self.assertEqual(Client().post(cancel).status_code, 404)
        self.assertEqual(self.client.get(cancel).status_code, 405)
        self.client.post(cancel)
        self.client.post(cancel)
        loan.refresh_from_db()
        self.assertEqual(loan.close_reason, "cancelled")
        self.assertEqual(self.book.available_copies, 1)

    def test_invalid_html_form_keeps_reader_input_and_does_not_take_the_copy(self):
        response = self.client.post(self.url, self.details | {"phone": "123"})
        self.assertContains(response, "Ավագյան", status_code=400)
        self.assertTrue(response.context["show_form"])
        self.assertIn("phone", response.context["form"].errors)
        self.assertEqual(self.book.available_copies, 1)

    def test_member_name_is_prefilled_and_saves_are_idempotent(self):
        self.client.force_login(self.reader)
        detail = self.client.get(reverse("book_detail", args=[self.book.pk]))
        self.assertEqual(detail.context["form"]["first_name"].value(), "Ani")
        url = reverse("save_book", args=[self.book.pk])
        self.client.post(url, {"state": "save"})
        self.client.post(url, {"state": "save"})
        self.assertEqual(SavedBook.objects.filter(member=self.reader).count(), 1)
        shelf = reverse("account") + "?tab=saved"
        self.assertContains(self.client.get(shelf), self.book.title)
        self.assertRedirects(self.client.post(url, {"state": "remove", "origin": "shelf"}), shelf)
        self.assertFalse(SavedBook.objects.exists())

    def test_foreign_member_cannot_open_change_or_download_a_slip(self):
        loan = hold(self.book, self.reader)
        other = Client()
        other.force_login(reader("Aram"))
        for route in ("borrow_slip", "borrow_slip_pdf", "borrow_barcode_png"):
            self.assertEqual(other.get(reverse(route, args=[loan.borrow_token])).status_code, 404)
        self.assertEqual(
            other.post(reverse("loan_action", args=[loan.borrow_token, "cancel"])).status_code, 404
        )
        self.assertTrue(Loan.objects.get().is_pending)

    def test_renew_once_through_the_shelf(self):
        self.client.force_login(self.reader)
        loan = hold(self.book, self.reader)
        loan.confirm_pickup()
        due = loan.due_date
        action = reverse("loan_action", args=[loan.borrow_token, "renew"])
        with self.settings(LOAN_PERIOD_DAYS=7):
            self.client.post(action)
            self.client.post(action)
        loan.refresh_from_db()
        self.assertEqual(loan.due_date, due + timedelta(days=7))
        self.assertIsNotNone(loan.renewed_at)

    def test_renewal_respects_waiting_readers_and_overdue_loans(self):
        loan = hold(self.book, self.reader)
        loan.confirm_pickup()
        waiting = reader("Levon")
        wait_for(self.book, waiting)
        with self.assertRaises(circulation.CirculationError):
            circulation.renew(loan)
        circulation.leave_queue(self.book.pk, waiting.pk)
        Loan.objects.filter(pk=loan.pk).update(due_date=timezone.localdate() - timedelta(days=1))
        with self.assertRaises(circulation.CirculationError):
            circulation.renew(loan)

    def test_holds_do_not_count_as_checkouts(self):
        loan = hold(self.book, self.reader)
        self.assertEqual(self.client.get("/").context["popular"], [])
        loan.confirm_pickup()
        self.assertEqual(self.client.get("/").context["popular"][0].checkouts, 1)

    def test_localised_catalogue_filters_stock_and_casefolds_titles(self):
        make_book("Белые ночи", copies=1, language="Russian")
        for query, lang, title in [("ԳԻՔՈՐԸ", "Armenian", "Գիքորը"), ("бЕлЫе", "Russian", "Белые ночи")]:
            with self.subTest(query=query):
                response = self.client.get(
                    reverse("explore"), {"q": query, "language": lang, "available": "1"}
                )
                self.assertEqual([book.title for book in response.context["books"]], [title])
        hold(self.book)
        response = self.client.get(reverse("explore"), {"language": "Armenian", "available": "1"})
        self.assertEqual(response.context["total"], 0)

    def test_language_switch_preserves_current_page(self):
        path = reverse("explore") + "?language=Armenian"
        response = self.client.post(
            reverse("set_language"), {"language": "hy", "next": path}, follow=True
        )
        self.assertEqual(response.redirect_chain[-1][0], path)
        self.assertContains(response, 'lang="hy"')
        self.assertContains(response, "Գրացուցակ")
        self.assertContains(response, "1 ազատ օրինակ")

    def test_numeric_catalogue_fields_validate_before_and_during_writes(self):
        for field, value in [("page_count", -1), ("publication_year", 10000)]:
            with self.subTest(field=field):
                self.book.refresh_from_db()
                setattr(self.book, field, value)
                with self.assertRaises(ValidationError):
                    self.book.full_clean()
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Book.objects.filter(pk=self.book.pk).update(**{field: value})

    @override_settings(CONTACT_RATE_LIMIT=1)
    def test_contact_quota_applies_across_sessions(self):
        form = {
            "first_name": "Ani",
            "last_name": "Reader",
            "email": "ani@example.com",
            "subject": "General Enquiry",
            "message": "When can I collect a book?",
        }
        self.assertEqual(self.client.post(reverse("contact"), form).status_code, 302)
        response = Client().post(reverse("contact"), form)
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response["Retry-After"]), 0)


class WaitingListTests(TestCase):
    def setUp(self):
        self.book = make_book(copies=1)
        self.loan = hold(self.book)
        self.first, self.second = reader("first"), reader("second")

    def test_first_member_gets_the_returned_copy_and_the_second_keeps_their_place(self):
        wait_for(self.book, self.first)
        wait_for(self.book, self.first)
        wait_for(self.book, self.second)
        self.loan.confirm_pickup()
        with self.captureOnCommitCallbacks(execute=True):
            self.loan.mark_returned()
        self.assertEqual(Loan.objects.pending().get().member_id, self.first.pk)
        self.assertEqual(list(WaitEntry.objects.values_list("member_id", flat=True)), [self.second.pk])
        self.assertEqual(circulation.allocate_waiting(self.book.pk), 0)

    @override_settings(MAX_ACTIVE_LOANS=1)
    def test_full_member_is_paused_and_next_member_can_collect(self):
        wait_for(self.book, self.first)
        wait_for(self.book, self.second)
        hold(make_book("Other title"), self.first)
        with self.captureOnCommitCallbacks(execute=True):
            self.loan.release_hold(reason="cancelled")
        self.assertTrue(WaitEntry.objects.get(member=self.first).paused)
        self.assertTrue(Loan.objects.pending().filter(member=self.second, copy__book=self.book).exists())

    def test_online_and_desk_cannot_jump_the_queue(self):
        wait_for(self.book, self.first)
        self.loan.release_hold()
        copy = self.book.copies.get()
        with self.assertRaises(circulation.CirculationError):
            hold(self.book, self.second)
        with self.assertRaises(circulation.CirculationError):
            with transaction.atomic():
                circulation.prepare_desk_loan(copy, self.second.pk, "")
        self.assertEqual(circulation.allocate_waiting(self.book.pk), 1)

    def test_wait_list_form_and_leaving_it(self):
        self.client.force_login(self.first)
        self.client.post(
            reverse("reserve_book", args=[self.book.pk]),
            {"mode": "wait", "first_name": "Ani", "last_name": "Reader", "phone": "+37410123456"},
        )
        self.assertContains(
            self.client.get(reverse("book_detail", args=[self.book.pk])), "waiting list is 1"
        )
        self.client.post(reverse("leave_queue", args=[self.book.pk]))
        self.assertFalse(WaitEntry.objects.exists())

    def test_rejects_waiting_for_an_available_or_withdrawn_copy(self):
        self.loan.release_hold()
        with self.assertRaises(circulation.CirculationError):
            wait_for(self.book, self.first)
        self.book.copies.update(status="lost")
        with self.assertRaises(circulation.CirculationError):
            wait_for(self.book, self.first)


class DeskPolicyTests(TestCase):
    def setUp(self):
        clerk = User.objects.create_superuser("desk", "desk@example.com", "test-Desk!317")
        self.member = reader("member")
        self.client.force_login(clerk)

    def at_desk(self, book, phone="+37410999999", member=None):
        return self.client.post(
            reverse("admin:core_loan_add"),
            {
                "copy": book.copies.filter(status="available").first().pk,
                "member": member.pk if member else "",
                "borrower_first_name": "Reader",
                "borrower_last_name": "Test",
                "borrower_phone": phone,
                "due_date": (timezone.localdate() + timedelta(days=14)).isoformat(),
            },
        )

    @override_settings(MAX_ACTIVE_LOANS=1)
    def test_desk_and_site_share_member_limit_even_with_different_phone(self):
        hold(make_book("Online"), self.member)
        other = make_book("At desk")
        self.assertContains(self.at_desk(other, member=self.member), "at most 1")
        self.assertEqual(other.available_copies, 2)
        self.assertEqual(Loan.objects.count(), 1)

    def test_desk_refuses_same_guest_title_after_phone_normalisation(self):
        book = make_book()
        hold(book)
        self.assertContains(self.at_desk(book, "+374 (10) 123456"), "already have an active loan or hold")
        self.assertEqual(Loan.objects.count(), 1)


@needs_postgres
class WaitingListConcurrencyTests(TransactionTestCase):
    def test_two_allocators_give_one_copy_to_exactly_one_reader(self):
        book = make_book(copies=1)
        loan = hold(book)
        first, second = reader("first"), reader("second")
        wait_for(book, first)
        wait_for(book, second)
        loan.release_hold()
        Loan.objects.pending().get().confirm_pickup()
        book.copies.create(barcode="second-copy", location="A")
        counts = run_parallel(2, lambda index: circulation.allocate_waiting(book.pk))
        self.assertEqual(sum(counts), 1)
        self.assertEqual(Loan.objects.pending().get().member, second)
        self.assertFalse(WaitEntry.objects.exists())
