import re
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import ThrottleEvent
from .tests import STRONG_PASSWORD

NEW_PASSWORD = "Another-strong-password-2027!"


class ForgotPasswordTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("reader@example.com", "reader@example.com", STRONG_PASSWORD)

    def ask(self, email="reader@example.com", ip="10.2.0.1"):
        return self.client_class().post(reverse("password_reset"), {"email": email}, REMOTE_ADDR=ip)

    def link(self):
        return re.search(r"https?://\S+/password-reset/\S+/\S+/", mail.outbox[-1].body).group(0)

    def test_the_login_page_links_to_the_reset_form(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, f'href="{reverse("password_reset")}"')
        self.assertNotContains(page, 'href="#"')
        self.assertEqual(self.client.get(reverse("password_reset")).status_code, 200)

    def test_a_registered_address_gets_one_e_mail_with_a_working_link(self):
        response = self.ask()
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reader@example.com"])
        self.assertIn("Reset your password", mail.outbox[0].subject)

        client = self.client_class()
        landing = client.get(self.link(), follow=True)
        self.assertEqual(landing.status_code, 200)
        self.assertContains(landing, "Choose a new password")
        done = client.post(landing.redirect_chain[-1][0], {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})
        self.assertRedirects(done, reverse("password_reset_complete"))

        self.assertFalse(self.client_class().login(username="reader@example.com", password=STRONG_PASSWORD))
        self.assertTrue(self.client_class().login(username="reader@example.com", password=NEW_PASSWORD))
        # a link works once
        self.assertContains(self.client_class().get(self.link(), follow=True), "invalid or has already been used")

    def test_a_weak_password_is_refused(self):
        self.ask()
        client = self.client_class()
        url = client.get(self.link(), follow=True).redirect_chain[-1][0]
        response = client.post(url, {"new_password1": "12345678", "new_password2": "12345678"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "error-msg")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(STRONG_PASSWORD))

    def test_an_unknown_address_looks_exactly_the_same_and_sends_nothing(self):
        known, unknown = self.ask(), self.ask("nobody@example.com")
        self.assertEqual((known.status_code, known.url), (unknown.status_code, unknown.url))
        self.assertEqual(len(mail.outbox), 1)  # only the registered one

    def test_inactive_accounts_get_no_e_mail(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.ask()
        self.assertEqual(len(mail.outbox), 0)

    def test_an_expired_link_is_rejected(self):
        self.ask()
        with override_settings(PASSWORD_RESET_TIMEOUT=-1):
            self.assertContains(self.client_class().get(self.link(), follow=True), "invalid or has already been used")

    @override_settings(PASSWORD_RESET_RATE_LIMIT=2)
    def test_requests_are_limited_per_address(self):
        self.ask(), self.ask()
        limited = self.ask()
        self.assertEqual(limited.status_code, 429)
        self.assertContains(limited, "Too many reset requests", status_code=429)
        self.assertGreater(int(limited["Retry-After"]), 0)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.ask(ip="10.2.0.2").status_code, 302)  # another address is unaffected

    @override_settings(PASSWORD_RESET_EMAIL_LIMIT=2, PASSWORD_RESET_RATE_LIMIT=0)
    def test_one_mailbox_cannot_be_flooded_and_nothing_is_revealed(self):
        responses = [self.ask(ip=f"10.2.1.{n}") for n in range(5)]
        self.assertTrue(all(r.status_code == 302 for r in responses))
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(PASSWORD_RESET_RATE_LIMIT=2)
    def test_a_mistyped_address_does_not_use_up_the_allowance(self):
        for _ in range(4):
            self.assertEqual(self.ask("not-an-email").status_code, 200)
        self.assertEqual(self.ask().status_code, 302)

    def test_a_broken_mail_server_does_not_turn_into_an_error_page(self):
        with mock.patch("django.core.mail.message.EmailMessage.send", side_effect=OSError("smtp down")):
            with self.assertLogs(level="ERROR"):  # Django (>= 6) logs it itself; older versions use our guard
                response = self.ask()
        self.assertRedirects(response, reverse("password_reset_done"))

    def test_reservations_are_keyed_hashes(self):
        self.ask()
        keys = list(ThrottleEvent.objects.values_list("key", flat=True))
        self.assertTrue(keys and all("reader" not in k and "10.2" not in k for k in keys))


class RememberMeTests(TestCase):
    def setUp(self):
        User.objects.create_user("reader@example.com", "reader@example.com", STRONG_PASSWORD)

    def sign_in(self, **extra):
        return self.client.post(reverse("login"), {"username": "reader@example.com", "password": STRONG_PASSWORD, **extra})

    def test_without_remember_me_the_session_ends_with_the_browser(self):
        self.sign_in()
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_with_remember_me_the_session_persists(self):
        self.sign_in(remember="on")
        self.assertFalse(self.client.session.get_expire_at_browser_close())
