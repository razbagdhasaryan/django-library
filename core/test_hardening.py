"""Abuse protection, safer deletes, the sign-up form and admin query counts."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.db.models import ProtectedError
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import throttle
from .models import Book, BookCopy, Loan, ThrottleEvent
from .tests import STRONG_PASSWORD, borrow, make_book

IP_A = "10.0.0.1"
IP_B = "10.0.0.2"


def post_borrow(client, book, phone="+37400000000", ip=IP_A):
    return client.post(reverse("process_borrow"), {
        "book_id": book.pk, "first_name": "Test", "last_name": "Reader", "phone": phone,
    }, REMOTE_ADDR=ip)


class ClientAddressTests(TestCase):
    def request(self, remote="10.0.0.1", forwarded=None):
        extra = {"REMOTE_ADDR": remote}
        if forwarded:
            extra["HTTP_X_FORWARDED_FOR"] = forwarded
        return RequestFactory().get("/", **extra)

    def test_forwarded_header_is_ignored_by_default(self):
        self.assertEqual(throttle.client_ip(self.request(forwarded="6.6.6.6")), "10.0.0.1")

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_one_proxy_uses_the_address_it_appended_not_the_forged_one(self):
        self.assertEqual(throttle.client_ip(self.request(forwarded="6.6.6.6, 1.2.3.4")), "1.2.3.4")

    @override_settings(TRUSTED_PROXY_COUNT=2)
    def test_two_proxies_skip_the_inner_proxy_address(self):
        self.assertEqual(
            throttle.client_ip(self.request(forwarded="9.9.9.9, 1.2.3.4, 10.1.1.1")), "1.2.3.4")

    @override_settings(TRUSTED_PROXY_COUNT=2)
    def test_short_header_falls_back_to_the_socket_address(self):
        self.assertEqual(throttle.client_ip(self.request(forwarded="1.2.3.4")), "10.0.0.1")


class ThrottlePrimitiveTests(TestCase):
    WINDOW = timedelta(minutes=60)

    def add(self, minutes_ago, scope="s", key="k"):
        ThrottleEvent.objects.create(scope=scope, key=key, created_at=timezone.now() - timedelta(minutes=minutes_ago))

    def test_under_the_limit_is_not_blocked(self):
        self.add(1)
        self.assertEqual(throttle.blocked_for("s", "k", 2, self.WINDOW), 0)

    def test_wait_time_is_when_the_limit_th_newest_event_expires(self):
        self.add(50)
        self.add(10)
        self.assertAlmostEqual(throttle.blocked_for("s", "k", 2, self.WINDOW), 10 * 60, delta=5)

    def test_events_outside_the_window_do_not_count(self):
        self.add(61)
        self.add(90)
        self.assertEqual(throttle.blocked_for("s", "k", 2, self.WINDOW), 0)

    def test_scopes_and_keys_are_independent(self):
        self.add(1)
        self.add(1)
        self.assertEqual(throttle.blocked_for("other", "k", 2, self.WINDOW), 0)
        self.assertEqual(throttle.blocked_for("s", "other", 2, self.WINDOW), 0)
        self.assertGreater(throttle.blocked_for("s", "k", 2, self.WINDOW), 0)

    def test_zero_disables_a_limit(self):
        for _ in range(5):
            self.add(1)
        self.assertEqual(throttle.blocked_for("s", "k", 0, self.WINDOW), 0)

    def test_keys_are_keyed_hashes(self):
        key = throttle.make_key("203.0.113.9", "someone@example.com")
        self.assertEqual(len(key), 32)
        self.assertNotIn("203.0.113.9", key)
        self.assertEqual(key, throttle.make_key("203.0.113.9", "someone@example.com"))
        self.assertNotEqual(key, throttle.make_key("203.0.113.10", "someone@example.com"))

    def test_prune_removes_only_events_nothing_can_still_count(self):
        self.add(3 * 24 * 60)
        self.add(5)
        self.assertEqual(throttle.prune(), 1)
        self.assertEqual(ThrottleEvent.objects.count(), 1)


class LoginLockoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("reader@example.com", "reader@example.com", STRONG_PASSWORD)

    def attempt(self, password="wrong-password", username="reader@example.com", ip=IP_A, url=None):
        return self.client.post(url or reverse("login"), {"username": username, "password": password},
                                REMOTE_ADDR=ip)

    def lock(self, ip=IP_A):
        for _ in range(5):
            self.attempt(ip=ip)

    def test_fifth_failure_locks_and_even_the_right_password_is_refused(self):
        for _ in range(4):
            response = self.attempt()
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Invalid email or password")
        fifth = self.attempt()
        self.assertEqual(fifth.status_code, 429)
        self.assertContains(fifth, "Too many failed sign-in attempts", status_code=429)
        self.assertGreater(int(fifth["Retry-After"]), 0)

        correct = self.attempt(password=STRONG_PASSWORD)
        self.assertEqual(correct.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_hammering_a_locked_account_does_not_extend_the_lock(self):
        self.lock()
        before = ThrottleEvent.objects.filter(scope=throttle.LOGIN_USER_SCOPE).count()
        for _ in range(3):
            self.attempt()
        self.assertEqual(ThrottleEvent.objects.filter(scope=throttle.LOGIN_USER_SCOPE).count(), before)

    def test_another_address_is_not_locked_out(self):
        self.lock(ip=IP_A)
        response = self.attempt(password=STRONG_PASSWORD, ip=IP_B)
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_another_username_from_the_same_address_is_not_locked_out(self):
        User.objects.create_user("other@example.com", "other@example.com", STRONG_PASSWORD)
        self.lock()
        response = self.attempt(username="other@example.com", password=STRONG_PASSWORD)
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_successful_sign_in_resets_the_failure_counter(self):
        for _ in range(4):
            self.attempt()
        self.assertEqual(self.attempt(password=STRONG_PASSWORD).status_code, 302)
        self.client.post(reverse("logout"))
        for _ in range(4):
            self.assertEqual(self.attempt().status_code, 200)  # a fresh set of four, still not locked

    def test_case_and_surrounding_spaces_share_one_counter(self):
        for name in ("READER@example.com", " reader@example.com", "Reader@Example.com ", "reader@example.com",
                     "reader@EXAMPLE.com"):
            response = self.attempt(username=name)
        self.assertEqual(response.status_code, 429)

    @override_settings(LOGIN_MAX_FAILURES=100, LOGIN_MAX_FAILURES_PER_IP=6)
    def test_password_spraying_across_usernames_is_limited_per_address(self):
        for n in range(6):
            self.attempt(username=f"guess{n}@example.com")
        response = self.attempt(password=STRONG_PASSWORD)  # a real account, right password
        self.assertEqual(response.status_code, 429)

    def test_lock_expires(self):
        self.lock()
        ThrottleEvent.objects.update(created_at=timezone.now() - timedelta(minutes=16))
        response = self.attempt(password=STRONG_PASSWORD)
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_admin_login_is_protected_too(self):
        User.objects.create_superuser("admin", "admin@example.com", STRONG_PASSWORD)
        url = reverse("admin:login")
        admin_next = {"next": reverse("admin:index")}

        def admin_attempt(password, ip):
            return self.client.post(url, {"username": "admin", "password": password, **admin_next}, REMOTE_ADDR=ip)

        for _ in range(5):
            admin_attempt("wrong-password", IP_A)
        recorded = ThrottleEvent.objects.count()
        locked = admin_attempt(STRONG_PASSWORD, IP_A)
        self.assertEqual(locked.status_code, 200)  # login form again, not a redirect into the admin
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(ThrottleEvent.objects.count(), recorded)  # a locked attempt does not stretch the lock
        # The very same credentials work from an address that is not locked, so the test is not vacuous.
        self.assertEqual(admin_attempt(STRONG_PASSWORD, IP_B).status_code, 302)

    def test_test_client_login_helper_still_works(self):
        self.assertTrue(self.client.login(username="reader@example.com", password=STRONG_PASSWORD))

    def test_recorded_keys_hide_the_address_and_username(self):
        self.attempt(username="victim@example.com", ip="203.0.113.77")
        keys = set(ThrottleEvent.objects.values_list("key", flat=True))
        self.assertIn(throttle.make_key("203.0.113.77"), keys)
        self.assertTrue(all("203" not in k and "victim" not in k for k in keys))


class GuestBorrowLimitTests(TestCase):
    def test_guests_are_rate_limited_per_address_but_members_are_not(self):
        book = make_book("Popular", copies=6)
        with override_settings(BORROW_RATE_LIMIT=2):
            for n in range(2):
                self.assertEqual(post_borrow(self.client, book, phone=f"+3740000000{n}").status_code, 200)
            limited = post_borrow(self.client, book, phone="+37400000009")
            self.assertEqual(limited.status_code, 429)
            self.assertIn("Too many", limited.json()["message"])
            self.assertGreater(int(limited["Retry-After"]), 0)
            self.assertEqual(Loan.objects.count(), 2)

            # a different address is unaffected ...
            self.assertEqual(post_borrow(self.client, book, phone="+37400000009", ip=IP_B).status_code, 200)
            # ... and so is a signed-in member on the limited address
            member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
            self.client.force_login(member)
            self.assertEqual(post_borrow(self.client, book, phone="+37400000008").status_code, 200)

    @override_settings(BORROW_RATE_LIMIT=2)
    def test_only_successful_loans_use_up_the_limit(self):
        book = make_book(copies=3)
        self.assertEqual(post_borrow(self.client, book, phone="+37400000001").status_code, 200)
        for _ in range(3):
            self.assertEqual(post_borrow(self.client, book, phone="+37400000001").status_code, 409)  # duplicate
        self.assertEqual(post_borrow(self.client, book, phone="+37400000002").status_code, 200)

    @override_settings(ALLOW_GUEST_BORROWING=False)
    def test_guest_borrowing_can_be_switched_off(self):
        book = make_book(copies=2)
        response = post_borrow(self.client, book)
        self.assertEqual(response.status_code, 401)
        self.assertIn("sign in", response.json()["message"].lower())
        self.assertEqual(Loan.objects.count(), 0)

        member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
        self.client.force_login(member)
        self.assertEqual(post_borrow(self.client, book).status_code, 200)

    @override_settings(ALLOW_GUEST_BORROWING=False)
    def test_book_page_asks_guests_to_sign_in_instead_of_showing_the_form(self):
        book = make_book(copies=2)
        page = self.client.get(reverse("book_detail", args=[book.pk]))
        self.assertContains(page, "Sign in to reserve")
        self.assertContains(page, f"next={reverse('book_detail', args=[book.pk])}")
        self.assertNotContains(page, 'data-async-action="reserve"')

        self.client.force_login(User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD))
        page = self.client.get(reverse("book_detail", args=[book.pk]))
        self.assertContains(page, 'data-async-action="reserve"')
        self.assertContains(page, 'Confirm reservation')
        self.assertNotContains(page, "Sign in to reserve")

    def test_book_page_shows_the_form_to_guests_by_default(self):
        book = make_book(copies=1)
        page = self.client.get(reverse("book_detail", args=[book.pk]))
        self.assertContains(page, 'data-async-action="reserve"')
        self.assertContains(page, 'name="phone"')


@override_settings(MAX_ACTIVE_LOANS=2)
class ActiveLoanCapTests(TestCase):
    def test_member_cannot_reserve_more_than_the_cap_until_a_hold_is_cancelled_or_a_book_returned(self):
        member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
        self.client.force_login(member)
        books = [make_book(f"Title {n}") for n in range(4)]
        self.assertEqual(borrow(self.client, books[0]).status_code, 200)
        self.assertEqual(borrow(self.client, books[1]).status_code, 200)
        refused = borrow(self.client, books[2])
        self.assertEqual(refused.status_code, 409)
        self.assertContains(refused, "at most 2", status_code=409)

        # Holds count towards the cap just like loans: cancelling one frees a place ...
        self.assertTrue(Loan.objects.filter(member=member).first().release_hold())
        self.assertEqual(borrow(self.client, books[2]).status_code, 200)
        # ... and so does returning a book that was actually picked up.
        loan = Loan.objects.filter(member=member).exclude(return_date__isnull=False).first()
        self.assertEqual(borrow(self.client, books[3]).status_code, 409)
        self.assertTrue(loan.confirm_pickup())
        self.assertEqual(borrow(self.client, books[3]).status_code, 409)  # still two open records
        self.assertTrue(loan.mark_returned())
        self.assertEqual(borrow(self.client, books[3]).status_code, 200)

    def test_guest_cap_is_per_phone_number(self):
        books = [make_book(f"Title {n}") for n in range(3)]
        same = "+37400000001"
        self.assertEqual(post_borrow(self.client, books[0], phone=same).status_code, 200)
        self.assertEqual(post_borrow(self.client, books[1], phone=same).status_code, 200)
        self.assertEqual(post_borrow(self.client, books[2], phone=same).status_code, 409)
        self.assertEqual(post_borrow(self.client, books[2], phone="+37400000002").status_code, 200)

    @override_settings(MAX_ACTIVE_LOANS=0)
    def test_zero_means_no_cap(self):
        member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
        self.client.force_login(member)
        for n in range(4):
            self.assertEqual(borrow(self.client, make_book(f"Title {n}")).status_code, 200)


class RegistrationFormTests(TestCase):
    data = {"first_name": "Ani", "last_name": "Sargsyan", "email": "ani@example.com", "password": STRONG_PASSWORD}

    def register(self, ip=IP_A, **overrides):
        return self.client_class().post(reverse("register"), {**self.data, **overrides}, REMOTE_ADDR=ip)

    def test_valid_sign_up_creates_a_normalised_account(self):
        response = self.register(email="Ani@Example.COM", first_name="  Ani ")
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        user = User.objects.get(username="ani@example.com")
        self.assertEqual((user.email, user.first_name), ("ani@example.com", "Ani"))

    def test_missing_fields_give_one_message(self):
        response = self.register(first_name="", last_name="", email="", password="")
        self.assertContains(response, "Please complete all required fields.", count=1)

    def test_invalid_email_is_reported(self):
        self.assertContains(self.register(email="not-an-email"), "Enter a valid email address.")

    def test_duplicate_email_is_found_whatever_the_case_of_the_existing_account(self):
        User.objects.create_user("Mixed@Example.com", "Mixed@Example.com", STRONG_PASSWORD)
        self.assertContains(self.register(email="mixed@example.com"), "already exists")
        self.assertEqual(User.objects.count(), 1)

    def test_password_too_similar_to_the_account_details_is_rejected(self):
        response = self.register(password="ani@example.com1")
        self.assertContains(response, "too similar")
        self.assertFalse(User.objects.exists())

    def test_form_keeps_what_was_typed_but_never_the_password(self):
        response = self.register(password="123")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="Ani"')
        self.assertContains(response, 'value="Sargsyan"')
        self.assertContains(response, 'value="ani@example.com"')
        self.assertNotContains(response, 'value="123"')

    @override_settings(REGISTER_RATE_LIMIT=2)
    def test_sign_ups_are_rate_limited_per_address(self):
        self.assertEqual(self.register(email="a1@example.com").status_code, 302)
        self.assertEqual(self.register(email="a2@example.com").status_code, 302)
        limited = self.register(email="a3@example.com")
        self.assertEqual(limited.status_code, 429)
        self.assertContains(limited, "Too many sign-ups", status_code=429)
        self.assertFalse(User.objects.filter(username="a3@example.com").exists())
        self.assertEqual(self.register(email="a3@example.com", ip=IP_B).status_code, 302)


class DeletionProtectionTests(TestCase):
    def setUp(self):
        self.book = make_book("Kept", copies=1)
        self.copy = self.book.copies.get()
        borrow(self.client, self.book)
        self.loan = Loan.objects.get()

    def test_copy_with_loan_history_cannot_be_deleted(self):
        with self.assertRaises(ProtectedError):
            self.copy.delete()
        self.assertTrue(Loan.objects.filter(pk=self.loan.pk).exists())

    def test_book_with_loan_history_cannot_be_deleted(self):
        with self.assertRaises(ProtectedError):
            self.book.delete()
        self.assertTrue(Book.objects.filter(pk=self.book.pk).exists())
        self.assertTrue(BookCopy.objects.filter(pk=self.copy.pk).exists())

    def test_book_without_history_is_deleted_together_with_its_copies(self):
        fresh = make_book("Fresh", copies=2)
        fresh.delete()
        self.assertFalse(BookCopy.objects.filter(book_id=fresh.pk).exists())

    def test_publisher_with_books_cannot_be_deleted(self):
        with self.assertRaises(ProtectedError):
            self.book.publisher.delete()
        self.assertTrue(Book.objects.filter(pk=self.book.pk).exists())

    def test_deleting_a_member_keeps_their_loans_and_the_loan_can_still_be_closed(self):
        member = User.objects.create_user("gone@example.com", "gone@example.com", STRONG_PASSWORD)
        other = make_book("Other", copies=1)
        self.client.force_login(member)
        borrow(self.client, other, phone="+37499999999")
        loan = Loan.objects.get(member=member)
        self.assertTrue(loan.confirm_pickup())
        member.delete()

        loan.refresh_from_db()
        self.assertIsNone(loan.member)
        self.assertEqual(loan.borrower_phone, "+37499999999")
        self.assertTrue(loan.mark_returned())
        self.assertEqual(other.available_copies, 1)

    def test_admin_explains_why_a_book_cannot_be_deleted(self):
        admin = User.objects.create_superuser("admin", "a@example.com", STRONG_PASSWORD)
        self.client.force_login(admin)
        page = self.client.get(reverse("admin:core_book_delete", args=[self.book.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Cannot delete")


class AdminQueryCountTests(TestCase):
    def setUp(self):
        admin = User.objects.create_superuser("admin", "a@example.com", STRONG_PASSWORD)
        self.client.force_login(admin)

    def queries(self, name):
        url = reverse(f"admin:{name}_changelist")
        self.client.get(url)  # warm-up: process-wide caches (content types ...) must not skew the count
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return len(ctx), response

    def test_book_list_does_not_run_a_query_per_row(self):
        for n in range(3):
            make_book(f"Few {n}", copies=2)
        few, _ = self.queries("core_book")
        for n in range(12):
            make_book(f"Many {n}", copies=2)
        many, _ = self.queries("core_book")
        self.assertEqual(few, many)

    def test_book_list_shows_the_right_availability(self):
        book = make_book("Counted", copies=3)
        BookCopy.objects.filter(pk=book.copies.first().pk).update(status="lost")
        _, response = self.queries("core_book")
        row = next(b for b in response.context["cl"].result_list if b.pk == book.pk)
        self.assertEqual(row._available, 2)

    @override_settings(BORROW_RATE_LIMIT=0)  # this test creates many guest loans from one address
    def test_copy_and_loan_lists_do_not_run_a_query_per_row(self):
        for name in ("core_bookcopy", "core_loan"):
            Loan.objects.all().delete()
            for n in range(2):
                borrow(self.client_class(), make_book(f"{name} few {n}"), phone=f"+3740000100{n}")
            few, _ = self.queries(name)
            for n in range(8):
                borrow(self.client_class(), make_book(f"{name} many {n}"), phone=f"+3740000200{n}")
            many, _ = self.queries(name)
            with self.subTest(model=name):
                self.assertEqual(few, many)

    def test_throttle_log_is_visible_but_read_only(self):
        ThrottleEvent.objects.create(scope="login-user", key="abc")
        self.assertEqual(self.client.get(reverse("admin:core_throttleevent_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:core_throttleevent_add")).status_code, 403)
