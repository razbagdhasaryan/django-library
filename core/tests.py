from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Book, BookCopy, ContactMessage, Loan, Publisher

STRONG_PASSWORD = "A-strong-test-password-2026!"


def make_book(title="Test Book", copies=2, **kwargs):
    publisher, _ = Publisher.objects.get_or_create(name="Test Publisher")
    book = Book.objects.create(title=title, author="Test Author", genre="Fiction", publisher=publisher, **kwargs)
    for i in range(copies):
        BookCopy.objects.create(book=book, barcode=f"{title[:4].upper()}-{book.pk}-{i}", location="Main Hall")
    return book


def borrow(client, book, phone="+37400000000", first="Test", last="Reader"):
    return client.post(reverse("process_borrow"), {
        "book_id": book.pk, "first_name": first, "last_name": last, "phone": phone,
    })


class PublicPageTests(TestCase):
    def test_main_pages_load(self):
        for name in ("home", "explore", "about", "services", "contact", "login", "register"):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_book_detail_shows_availability(self):
        book = make_book(copies=2)
        response = self.client.get(reverse("book_detail", args=[book.pk]))
        self.assertContains(response, "2 copies available")

    def test_book_detail_without_copies_disables_borrowing(self):
        book = make_book(copies=0)
        response = self.client.get(reverse("book_detail", args=[book.pk]))
        self.assertContains(response, "Currently unavailable")
        self.assertNotContains(response, 'id="borrowToggleBtn"')


class AccountAuthTests(TestCase):
    def test_registration_creates_account_and_logs_user_in(self):
        response = self.client.post(reverse("register"), {
            "first_name": "Test", "last_name": "Reader",
            "email": "reader@example.com", "password": STRONG_PASSWORD,
        })
        self.assertRedirects(response, reverse("home"))
        self.assertTrue(User.objects.filter(username="reader@example.com").exists())
        self.assertTrue(response.wsgi_request.user.is_authenticated)

    def test_registration_rejects_duplicate_email_and_weak_password(self):
        User.objects.create_user("dup@example.com", "dup@example.com", STRONG_PASSWORD)
        dup = self.client.post(reverse("register"), {
            "first_name": "A", "last_name": "B", "email": "DUP@example.com", "password": STRONG_PASSWORD})
        self.assertContains(dup, "already exists")
        weak = self.client.post(reverse("register"), {
            "first_name": "A", "last_name": "B", "email": "new@example.com", "password": "123"})
        self.assertEqual(weak.status_code, 200)
        self.assertFalse(User.objects.filter(username="new@example.com").exists())

    def test_login_rejects_invalid_credentials(self):
        response = self.client.post(reverse("login"), {"username": "nobody@example.com", "password": "wrong-password"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Invalid email or password")

    def test_login_ignores_external_next_url(self):
        User.objects.create_user("u@example.com", "u@example.com", STRONG_PASSWORD)
        response = self.client.post(reverse("login"), {
            "username": "u@example.com", "password": STRONG_PASSWORD, "next": "https://evil.example/"})
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_logout_requires_post(self):
        user = User.objects.create_user("u@example.com", "u@example.com", STRONG_PASSWORD)
        self.client.force_login(user)
        self.client.get(reverse("logout"))
        self.assertIn("_auth_user_id", self.client.session)
        self.client.post(reverse("logout"))
        self.assertNotIn("_auth_user_id", self.client.session)


class BorrowFlowTests(TestCase):
    def setUp(self):
        self.book = make_book(copies=2)

    def test_guest_request_is_a_hold_and_a_copy_is_set_aside(self):
        response = borrow(self.client, self.book)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "success")
        self.assertEqual(self.book.available_copies, 1)
        loan = Loan.objects.get()
        # Nothing is lent until a librarian confirms the pickup (see test_holds.py).
        self.assertEqual(loan.copy.status, "reserved")
        self.assertEqual(loan.state, Loan.PENDING)
        self.assertIsNone(loan.picked_up_at)

    def test_confirmed_pickup_starts_the_loan_period(self):
        borrow(self.client, self.book)
        loan = Loan.objects.get()
        self.assertTrue(loan.confirm_pickup())
        loan.refresh_from_db()
        self.assertEqual(loan.copy.status, "borrowed")
        self.assertEqual(loan.due_date, timezone.localdate() + timedelta(days=14))

    def test_get_is_rejected(self):
        self.assertEqual(self.client.get(reverse("process_borrow")).status_code, 405)

    def test_missing_fields_and_bad_phone_are_rejected(self):
        response = self.client.post(reverse("process_borrow"), {"book_id": self.book.pk, "first_name": "A"})
        self.assertEqual(response.status_code, 400)
        response = borrow(self.client, self.book, phone="abc")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Loan.objects.count(), 0)

    def test_unknown_book_is_404(self):
        response = self.client.post(reverse("process_borrow"), {
            "book_id": 9999, "first_name": "A", "last_name": "B", "phone": "+37400000000"})
        self.assertEqual(response.status_code, 404)

    def test_same_guest_cannot_borrow_same_book_twice(self):
        borrow(self.client, self.book, phone="+374 (00) 00-00-00")
        # same number written differently must still count as the same borrower
        response = borrow(self.client, self.book, phone="+37400000000")
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "already have an active loan", status_code=409)
        self.assertEqual(Loan.objects.count(), 1)

    def test_member_cannot_borrow_same_book_twice(self):
        user = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
        self.client.force_login(user)
        self.assertEqual(borrow(self.client, self.book).status_code, 200)
        self.assertEqual(borrow(self.client, self.book).status_code, 409)

    def test_no_copies_left_returns_409(self):
        self.assertEqual(borrow(self.client, self.book, phone="+37411111111").status_code, 200)
        self.assertEqual(borrow(self.client, self.book, phone="+37422222222").status_code, 200)
        response = borrow(self.client, self.book, phone="+37433333333")
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "No copies", status_code=409)

    def test_lost_and_damaged_copies_are_not_lent(self):
        book = make_book("Broken", copies=0)
        BookCopy.objects.create(book=book, barcode="L-1", location="x", status="lost")
        BookCopy.objects.create(book=book, barcode="D-1", location="x", status="damaged")
        self.assertEqual(borrow(self.client, book).status_code, 409)

    def test_database_blocks_two_open_loans_on_one_copy(self):
        borrow(self.client, self.book)
        loan = Loan.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Loan.objects.create(copy=loan.copy, due_date=date.today())


class BorrowSlipAccessTests(TestCase):
    def setUp(self):
        self.book = make_book()
        self.guest = self.client
        borrow(self.guest, self.book)
        self.loan = Loan.objects.get()

    def urls(self):
        t = self.loan.borrow_token
        return [reverse("borrow_slip", args=[t]), reverse("borrow_barcode_png", args=[t]),
                reverse("borrow_slip_pdf", args=[t])]

    def test_creating_session_can_open_slip_barcode_and_pdf(self):
        slip, png, pdf = (self.guest.get(u) for u in self.urls())
        self.assertEqual(slip.status_code, 200)
        self.assertContains(slip, self.loan.transaction_code)
        self.assertEqual(png["Content-Type"], "image/png")
        self.assertTrue(png.content.startswith(b"\x89PNG"))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(b"".join(pdf.streaming_content).startswith(b"%PDF"))

    def test_other_visitors_get_404_even_with_the_link(self):
        for url in self.urls():
            with self.subTest(url=url):
                self.assertEqual(self.client_class().get(url).status_code, 404)

    def test_other_logged_in_user_gets_404(self):
        other = User.objects.create_user("o@example.com", "o@example.com", STRONG_PASSWORD)
        c = self.client_class()
        c.force_login(other)
        self.assertEqual(c.get(self.urls()[0]).status_code, 404)

    def test_only_authorized_staff_can_open_any_slip(self):
        staff = User.objects.create_user("s@example.com", "s@example.com", STRONG_PASSWORD, is_staff=True)
        c = self.client_class()
        c.force_login(staff)
        self.assertEqual(c.get(self.urls()[0]).status_code, 404)
        from django.contrib.auth.models import Permission
        staff.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="view_loan"))
        c.force_login(staff)
        self.assertEqual(c.get(self.urls()[0]).status_code, 200)

    def test_member_can_open_own_slip_from_a_new_session(self):
        member = User.objects.create_user("m@example.com", "m@example.com", STRONG_PASSWORD)
        c = self.client_class()
        c.force_login(member)
        self.assertEqual(borrow(c, make_book("Another"), phone="+37455555555").status_code, 200)
        loan = Loan.objects.get(member=member)
        fresh = self.client_class()
        fresh.force_login(member)
        self.assertEqual(fresh.get(reverse("borrow_slip", args=[loan.borrow_token])).status_code, 200)


class ReturnAndFineTests(TestCase):
    def setUp(self):
        self.book = make_book(copies=1)
        borrow(self.client, self.book)
        self.loan = Loan.objects.get()
        self.assertTrue(self.loan.confirm_pickup())  # a returnable loan exists only after the librarian hands it over

    @override_settings(FINE_PER_DAY=Decimal("0.50"))
    def test_fine_calculation(self):
        due = self.loan.due_date
        self.assertEqual(self.loan.calculate_fine(due), Decimal("0.00"))
        self.assertEqual(self.loan.calculate_fine(due + timedelta(days=1)), Decimal("0.50"))
        self.assertEqual(self.loan.calculate_fine(due + timedelta(days=10)), Decimal("5.00"))
        self.assertTrue(self.loan.is_overdue(due + timedelta(days=1)))
        self.assertFalse(self.loan.is_overdue(due))

    @override_settings(FINE_PER_DAY=Decimal("0.50"))
    def test_return_on_time_frees_copy_without_fine(self):
        self.assertTrue(self.loan.mark_returned(self.loan.due_date))
        self.loan.refresh_from_db()
        self.loan.copy.refresh_from_db()
        self.assertEqual(self.loan.fine_amount, Decimal("0.00"))
        self.assertEqual(self.loan.copy.status, "available")
        self.assertEqual(self.book.available_copies, 1)

    @override_settings(FINE_PER_DAY=Decimal("0.50"))
    def test_late_return_stores_fine(self):
        self.loan.mark_returned(self.loan.due_date + timedelta(days=4))
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.fine_amount, Decimal("2.00"))

    def test_returning_twice_is_a_noop(self):
        self.assertTrue(self.loan.mark_returned())
        self.assertFalse(self.loan.mark_returned())

    def test_book_can_be_borrowed_again_after_return(self):
        self.assertEqual(borrow(self.client, self.book).status_code, 409)
        self.loan.mark_returned()
        self.assertEqual(borrow(self.client, self.book).status_code, 200)

    def test_lost_copy_stays_lost_when_loan_closed(self):
        self.loan.copy.status = "lost"
        self.loan.copy.save()
        self.loan.mark_returned()
        self.loan.copy.refresh_from_db()
        self.assertEqual(self.loan.copy.status, "lost")

    def test_admin_action_marks_loans_returned(self):
        admin = User.objects.create_superuser("admin", "a@example.com", STRONG_PASSWORD)
        self.client.force_login(admin)
        response = self.client.post(reverse("admin:core_loan_changelist"), {
            "action": "mark_as_returned", "_selected_action": [self.loan.pk]}, follow=True)
        self.assertContains(response, "1 loan(s) returned.")
        self.loan.refresh_from_db()
        self.assertIsNotNone(self.loan.return_date)
        self.assertEqual(self.book.available_copies, 1)

    def test_admin_pages_load(self):
        admin = User.objects.create_superuser("admin", "a@example.com", STRONG_PASSWORD)
        self.client.force_login(admin)
        for name in ("core_book", "core_bookcopy", "core_loan", "core_contactmessage", "core_publisher"):
            with self.subTest(model=name):
                self.assertEqual(self.client.get(reverse(f"admin:{name}_changelist")).status_code, 200)


class MemberAccountTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "m@example.com", "m@example.com", STRONG_PASSWORD, first_name="Ani", last_name="Sargsyan")

    def test_login_required(self):
        response = self.client.get(reverse("account"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('account')}")

    def test_shows_real_loans_and_stats(self):
        self.client.force_login(self.user)
        borrow(self.client, make_book("Mine One"), phone="+37400000001")
        late_book = make_book("Mine Late")
        borrow(self.client, late_book, phone="+37400000002")
        for loan in Loan.objects.all():
            loan.confirm_pickup()
        Loan.objects.filter(copy__book=late_book).update(due_date=timezone.localdate() - timedelta(days=3))
        response = self.client.get(reverse("account"))
        self.assertContains(response, "Ani Sargsyan")
        self.assertContains(response, "Mine One")
        self.assertContains(response, "Overdue")
        self.assertEqual(response.context["stats"]["current"], 2)
        self.assertEqual(response.context["stats"]["overdue"], 1)
        self.assertNotContains(response, "Ara Petrosyan")

    def test_does_not_show_other_members_loans(self):
        other = User.objects.create_user("o@example.com", "o@example.com", STRONG_PASSWORD)
        c = self.client_class()
        c.force_login(other)
        borrow(c, make_book("Secret Book"))
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse("account")), "Secret Book")

    def test_update_name(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("account"), {"first_name": "Anna", "last_name": "Grigoryan"})
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.last_name), ("Anna", "Grigoryan"))

    def test_change_password_needs_current_password_and_keeps_session(self):
        self.client.force_login(self.user)
        base = {"first_name": "Ani", "last_name": "Sargsyan"}
        bad = self.client.post(reverse("account"), {
            **base, "current_password": "nope", "new_password": "Another-strong-pass-77", "confirm_password": "Another-strong-pass-77"})
        self.assertContains(bad, "current password is incorrect")
        mismatch = self.client.post(reverse("account"), {
            **base, "current_password": STRONG_PASSWORD, "new_password": "Another-strong-pass-77", "confirm_password": "different"})
        self.assertContains(mismatch, "do not match")
        ok = self.client.post(reverse("account"), {
            **base, "current_password": STRONG_PASSWORD, "new_password": "Another-strong-pass-77", "confirm_password": "Another-strong-pass-77"})
        self.assertEqual(ok.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Another-strong-pass-77"))
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)  # still logged in


class ContactFormTests(TestCase):
    data = {"first_name": "A", "last_name": "B", "email": "a@example.com",
            "subject": "General Enquiry", "message": "Hello there"}

    def test_valid_message_is_saved_and_redirects(self):
        response = self.client.post(reverse("contact"), self.data)
        self.assertRedirects(response, f"{reverse('contact')}?sent=1")
        self.assertEqual(ContactMessage.objects.count(), 1)

    def test_invalid_message_is_not_saved(self):
        response = self.client.post(reverse("contact"), {**self.data, "email": "nope"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ContactMessage.objects.count(), 0)

    def test_honeypot_messages_are_dropped_silently(self):
        self.client.post(reverse("contact"), {**self.data, "website": "http://spam.example"})
        self.assertEqual(ContactMessage.objects.count(), 0)

    def test_rapid_resubmission_is_throttled(self):
        self.client.post(reverse("contact"), self.data)
        response = self.client.post(reverse("contact"), self.data)
        self.assertContains(response, "wait")
        self.assertEqual(ContactMessage.objects.count(), 1)


class SeedCommandTests(TestCase):
    def test_seed_is_idempotent(self):
        call_command("seed_demo", stdout=StringIO())
        books, copies = Book.objects.count(), BookCopy.objects.count()
        self.assertGreater(books, 10)
        call_command("seed_demo", stdout=StringIO())
        self.assertEqual((Book.objects.count(), BookCopy.objects.count()), (books, copies))
