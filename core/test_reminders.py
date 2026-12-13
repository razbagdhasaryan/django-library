from datetime import timedelta
from io import StringIO
from smtplib import SMTPException
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth.models import User
from django.core import mail, signing
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import circulation, reminders
from .models import Loan, ReminderPreference, SentReminder
from .ops_models import EmailDelivery
from .tests import make_book


class ReminderTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("Ani", email="ani@example.com")
        self.client.force_login(self.member)
        self.settings_url = reverse("reminder_settings")
        self.book = make_book("Անուշ")
        self.loan = circulation.reserve(self.book.pk, self.member.pk, "Ani", "Reader", "+37410123456")

    def verify_email(self):
        self.client.post(self.settings_url, {"action": "enable"})
        path = urlsplit(mail.outbox[-1].body.strip().splitlines()[-1]).path
        self.client.post(path)
        return path

    def test_confirmation_needs_post_and_access_to_the_account(self):
        self.client.post(self.settings_url, {"action": "enable"})
        path = urlsplit(mail.outbox[-1].body.strip().splitlines()[-1]).path
        self.assertContains(self.client.get(path), "Confirm reminders")
        self.assertIsNone(ReminderPreference.objects.get().verified_at)
        self.client.force_login(User.objects.create_user("other"))
        self.assertEqual(self.client.post(path).status_code, 400)
        self.client.force_login(self.member)
        self.client.post(path)
        self.assertIsNotNone(ReminderPreference.objects.get().verified_at)

    def test_pausing_invalidates_old_link_and_blocks_delivery(self):
        path = self.verify_email()
        self.client.post(self.settings_url, {"action": "disable"})
        self.assertEqual(self.client.post(path).status_code, 400)
        self.assertEqual(reminders.send_pending(), (0, 0))

    def test_verification_expires(self):
        now = timezone.now().timestamp()
        with patch.object(signing.time, "time", return_value=now - 90000):
            self.client.post(self.settings_url, {"action": "enable"})
        path = urlsplit(mail.outbox[-1].body.strip().splitlines()[-1]).path
        self.assertEqual(self.client.post(path).status_code, 400)

    def test_reminders_require_a_verified_current_address(self):
        self.assertEqual(reminders.send_pending(), (0, 0))
        self.verify_email()
        self.member.email = "changed@example.com"
        self.member.save(update_fields=["email"])
        self.assertEqual(reminders.send_pending(), (0, 0))
        self.assertFalse(SentReminder.objects.exists())

    def test_ready_due_and_overdue_are_sent_once_per_due_date(self):
        self.verify_email()
        call_command("library_tick", stdout=StringIO())
        self.assertIn("Անուշ", mail.outbox[-1].body)
        self.assertEqual(reminders.send_pending(), (0, 0))
        self.loan.confirm_pickup()
        for event, delta in [("due", 1), ("late", -1)]:
            Loan.objects.filter(pk=self.loan.pk).update(
                due_date=timezone.localdate() + timedelta(days=delta)
            )
            self.assertEqual(reminders.send_pending(), (1, 0))
            self.assertEqual(reminders.send_pending(), (0, 0))
            self.assertTrue(SentReminder.objects.filter(event=event).exists())
        self.loan.mark_returned()
        self.assertEqual(reminders.send_pending(), (0, 0))

    def test_failed_delivery_can_be_retried(self):
        self.verify_email()
        with (
            patch("core.outbox.EmailMessage.send", side_effect=SMTPException("temporary failure")),
            self.assertLogs("core.outbox", level="WARNING"),
        ):
            self.assertEqual(reminders.send_pending(), (0, 1))
        self.assertFalse(SentReminder.objects.exists())
        self.assertEqual(reminders.send_pending(), (0, 0))
        EmailDelivery.objects.update(next_attempt_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(reminders.send_pending(), (1, 0))
