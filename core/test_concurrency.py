"""Parallel requests against a real database.

SQLite has no row locks and serialises every writer anyway, so these tests need PostgreSQL:

    DB_NAME=library DB_USER=... DB_PASSWORD=... DB_HOST=... python manage.py test core.test_concurrency

They start N requests at the same instant and check what the database ends up holding. On any other
database they are skipped (the single-threaded tests cover the same rules).
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock, skipUnless

from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import User
from django.db import connection, connections, transaction
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import throttle
from .models import BookCopy, Loan, ThrottleEvent
from .tests import STRONG_PASSWORD, make_book

needs_postgres = skipUnless(connection.vendor == "postgresql", "needs PostgreSQL (row locks, parallel connections)")


def run_parallel(count, job):
    """Run job(i) in `count` threads released together; return the results in order."""
    barrier = threading.Barrier(count)

    def wrapper(index):
        try:
            barrier.wait(timeout=30)
            return job(index)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(wrapper, range(count)))


def borrow_as(client, book, phone, ip="10.9.0.1"):
    return client.post(reverse("process_borrow"), {
        "book_id": book.pk, "first_name": "Par", "last_name": "Allel", "phone": phone}, REMOTE_ADDR=ip)


@needs_postgres
class ParallelHoldTests(TransactionTestCase):
    def test_only_one_of_many_simultaneous_requests_gets_the_last_copy(self):
        book = make_book("Last Copy", copies=1)
        responses = run_parallel(10, lambda i: borrow_as(Client(), book, f"+3745500{i:04d}", ip=f"10.9.1.{i}"))
        codes = sorted(r.status_code for r in responses)
        self.assertEqual(codes, [200] + [409] * 9)
        self.assertEqual(Loan.objects.count(), 1)
        self.assertEqual(BookCopy.objects.get().status, "reserved")

    def test_simultaneous_requests_cannot_push_a_member_over_the_cap(self):
        member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
        books = [make_book(f"Cap {n}", copies=3) for n in range(10)]

        def job(i):
            client = Client()
            client.force_login(member)
            return borrow_as(client, books[i], "+37400000000", ip=f"10.9.2.{i}")

        with override_settings(MAX_ACTIVE_LOANS=3):
            responses = run_parallel(10, job)
        self.assertEqual(sum(r.status_code == 200 for r in responses), 3)
        self.assertEqual(Loan.objects.filter(member=member).count(), 3)

    def test_simultaneous_duplicates_make_one_hold(self):
        member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
        book = make_book("Twice", copies=5)

        def job(i):
            client = Client()
            client.force_login(member)
            return borrow_as(client, book, "+37400000000", ip=f"10.9.3.{i}")

        responses = run_parallel(8, job)
        self.assertEqual(sorted(r.status_code for r in responses), [200] + [409] * 7)
        self.assertEqual(Loan.objects.count(), 1)

    def test_one_guest_phone_number_cannot_exceed_the_cap_in_parallel(self):
        books = [make_book(f"Guest {n}", copies=2) for n in range(8)]
        with override_settings(MAX_ACTIVE_LOANS=2, BORROW_RATE_LIMIT=0):
            responses = run_parallel(8, lambda i: borrow_as(Client(), books[i], "+37411111111", ip=f"10.9.4.{i}"))
        self.assertEqual(sum(r.status_code == 200 for r in responses), 2)
        self.assertEqual(Loan.objects.count(), 2)

    def test_the_guest_rate_limit_holds_under_simultaneous_requests(self):
        books = [make_book(f"Rate {n}", copies=1) for n in range(12)]
        with override_settings(BORROW_RATE_LIMIT=3, MAX_ACTIVE_LOANS=0):
            responses = run_parallel(12, lambda i: borrow_as(Client(), books[i], f"+3742000{i:04d}"))  # one address
        accepted = sum(r.status_code == 200 for r in responses)
        self.assertLessEqual(accepted, 3)
        self.assertTrue(all(r.status_code in (200, 429) for r in responses), [r.status_code for r in responses])
        self.assertEqual(Loan.objects.count(), accepted)
        # refused requests took their reservation back: only real holds are still counted
        self.assertEqual(ThrottleEvent.objects.filter(scope=throttle.BORROW_SCOPE).count(), accepted)

    def test_confirming_and_cancelling_the_same_hold_at_once_leave_a_consistent_state(self):
        for round_ in range(6):
            book = make_book(f"Race {round_}", copies=1)
            borrow_as(Client(), book, f"+3743000{round_:04d}", ip=f"10.9.6.{round_}")
            loan = Loan.objects.get(copy__book=book)
            results = run_parallel(2, lambda i: (Loan.objects.get(pk=loan.pk).confirm_pickup, Loan.objects.get(pk=loan.pk).release_hold)[i]())
            self.assertEqual(sorted(results), [False, True])
            loan.refresh_from_db()
            copy_status = BookCopy.objects.get(pk=loan.copy_id).status
            self.assertIn((loan.state, copy_status), [(Loan.ON_LOAN, "borrowed"), (Loan.UNCLAIMED, "available")])


@needs_postgres
class ParallelSignInTests(TransactionTestCase):
    def test_parallel_password_guesses_cannot_get_past_the_lock(self):
        User.objects.create_user("victim@example.com", "victim@example.com", STRONG_PASSWORD)
        checked = []
        original = ModelBackend.authenticate

        def counting(self, request, username=None, password=None, **kwargs):
            checked.append(password)  # only attempts that were allowed to reach the password check
            return original(self, request, username=username, password=password, **kwargs)

        def guess(i):
            return Client().post(reverse("login"), {"username": "victim@example.com", "password": f"guess-{i}"},
                                 REMOTE_ADDR="10.9.5.5")

        with mock.patch.object(ModelBackend, "authenticate", counting):
            responses = run_parallel(25, guess)
            # However the 25 requests interleave, at most LOGIN_MAX_FAILURES of them may reach the password
            # check (a burst that all lands at once is refused as a whole: nothing is evaluated).
            self.assertLessEqual(len(checked), 5)
            self.assertTrue(all(r.status_code in (200, 429) for r in responses))
            # Every attempt that was evaluated is on record, and no other attempt is.
            self.assertEqual(ThrottleEvent.objects.filter(scope=throttle.LOGIN_USER_SCOPE).count(), len(checked))
            # Slow guesses afterwards fill the remaining slots, and the total stays at the limit.
            for i in range(10):
                guess(100 + i)
            self.assertEqual(len(checked), 5)
        locked = Client().post(reverse("login"), {"username": "victim@example.com", "password": STRONG_PASSWORD},
                               REMOTE_ADDR="10.9.5.5")
        self.assertEqual(locked.status_code, 429)  # even the right password is refused


@needs_postgres
class ParallelAdminTests(TransactionTestCase):
    """Staff edits racing with holds, pickups and each other."""

    def setUp(self):
        self.staff = User.objects.create_superuser("admin", "a@example.com", STRONG_PASSWORD)

    def staff_client(self):
        client = Client()
        client.force_login(self.staff)
        return client

    def test_two_librarians_cannot_lend_the_same_copy_at_the_desk(self):
        copy = make_book("Desk Race", copies=1).copies.get()
        due = (timezone.localdate() + timedelta(days=14)).isoformat()

        def enter(i):
            return self.staff_client().post(reverse("admin:core_loan_add"), {
                "copy": copy.pk, "borrower_first_name": "Desk", "borrower_last_name": str(i),
                "borrower_phone": f"+3746000000{i}", "due_date": due})

        responses = run_parallel(2, enter)
        # One loan is created; the other librarian gets the form back with an error (not a crash).
        self.assertEqual(sorted(r.status_code for r in responses), [200, 302])
        self.assertEqual(Loan.objects.count(), 1)
        self.assertEqual(BookCopy.objects.get().status, "borrowed")

    def _edit_while(self, edit_and_save, concurrent):
        """Run edit_and_save (the admin's check + pause + save, in one transaction) and, once its check is
        done, concurrent() - the thing that must not be lost or undone."""
        checked = threading.Event()

        def editor():
            try:
                with transaction.atomic():  # the admin saves inside one transaction too
                    edit_and_save(checked)
            finally:
                connections.close_all()

        def other():
            try:
                assert checked.wait(15)
                return concurrent()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(editor), pool.submit(other)
            first.result(timeout=60)
            return second.result(timeout=60)

    def test_editing_a_copy_cannot_overwrite_a_hold_placed_while_it_is_being_saved(self):
        book = make_book("Edit Race", copies=1)
        copy = book.copies.get()

        def edit(checked):
            form_copy = BookCopy.objects.get(pk=copy.pk)  # loaded as "available"
            form_copy.location = "Reading room"
            form_copy.full_clean()  # the admin form's checks
            checked.set()
            time.sleep(1.0)
            form_copy.save()  # ModelAdmin.save_model writes every column, status included

        response = self._edit_while(edit, lambda: borrow_as(Client(), book, "+37400000555", ip="10.9.7.1"))
        self.assertEqual(response.status_code, 200)  # the hold is placed (it waits for the edit to finish)
        copy.refresh_from_db()
        self.assertEqual(Loan.objects.filter(copy=copy).active().count(), 1)
        self.assertEqual((copy.status, copy.location), ("reserved", "Reading room"))

    def test_editing_a_loan_cannot_undo_a_pickup_confirmed_while_it_is_being_saved(self):
        book = make_book("Loan Race", copies=1)
        borrow_as(Client(), book, "+37400000666", ip="10.9.7.2")
        loan = Loan.objects.get()

        def edit(checked):
            form_loan = Loan.objects.get(pk=loan.pk)  # loaded as a pending hold
            form_loan.borrower_phone = "+37411112222"
            form_loan.full_clean()
            checked.set()
            time.sleep(1.0)
            form_loan.save()  # writes every column, picked_up_at included

        confirmed = self._edit_while(edit, lambda: Loan.objects.get(pk=loan.pk).confirm_pickup())
        self.assertTrue(confirmed)
        loan.refresh_from_db()
        self.assertEqual((loan.state, BookCopy.objects.get(pk=loan.copy_id).status), (Loan.ON_LOAN, "borrowed"))
        self.assertEqual(loan.borrower_phone, "+37411112222")  # the edit was kept as well

