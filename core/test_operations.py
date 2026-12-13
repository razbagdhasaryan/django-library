import json
import sqlite3
import tempfile
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from pathlib import Path
from smtplib import SMTPException
from unittest.mock import patch
from unittest import skipUnless

from django.contrib.auth.models import Permission, User
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection, connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from . import circulation, outbox, reminders
from .backups import create_backup, restore_backup, unpack_verified
from .models import ReminderPreference, SentReminder
from .ops_models import EmailDelivery, JobRun
from .production_checks import production_configuration
from .tests import make_book


class OutboxTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("mail-reader", email="reader@example.test")
        self.preference = ReminderPreference.objects.create(member=self.member, email=self.member.email, verified_at=timezone.now())
        self.book = make_book("Queued book", copies=2)
        self.loan = circulation.reserve(self.book.pk, self.member.pk, "Mail", "Reader", "+37410123456")

    def queued(self):
        reminders.enqueue_reminders()
        return EmailDelivery.objects.get()

    def test_enqueue_is_idempotent_and_receipt_is_created_only_after_delivery(self):
        self.assertEqual(reminders.enqueue_reminders(), 1)
        self.assertEqual(reminders.enqueue_reminders(), 0)
        self.assertFalse(SentReminder.objects.exists())
        self.assertEqual(outbox.process_outbox(), (1, 0))
        self.assertEqual(outbox.process_outbox(), (0, 0))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(SentReminder.objects.count(), 1)
        self.assertIn("Message-ID", mail.outbox[0].extra_headers)

    def test_queued_mail_is_cancelled_after_opt_out(self):
        self.queued()
        self.preference.verified_at = None
        self.preference.save()
        self.assertEqual(outbox.process_outbox(), (0, 0))
        self.assertEqual(EmailDelivery.objects.get().status, "cancelled")
        self.assertEqual(len(mail.outbox), 0)

    def test_changed_address_cannot_receive_a_previously_queued_notice(self):
        self.queued()
        self.member.email = "new@example.test"
        self.member.save(update_fields=["email"])
        self.assertEqual(outbox.process_outbox(), (0, 0))
        self.assertEqual(EmailDelivery.objects.get().status, "cancelled")

    def test_collected_hold_does_not_send_a_stale_pickup_notice(self):
        self.queued()
        self.loan.confirm_pickup()
        self.assertEqual(outbox.process_outbox(), (0, 0))
        self.assertEqual(EmailDelivery.objects.get().status, "cancelled")

    def test_failure_waits_for_backoff_then_retries(self):
        self.queued()
        with patch("core.outbox.EmailMessage.send", side_effect=SMTPException("offline")), self.assertLogs("core.outbox", level="WARNING"):
            self.assertEqual(outbox.process_outbox(), (0, 1))
        failed = EmailDelivery.objects.get()
        self.assertEqual((failed.status, failed.attempts), ("failed", 1))
        self.assertGreater(failed.next_attempt_at, timezone.now())
        self.assertEqual(outbox.process_outbox(), (0, 0))
        EmailDelivery.objects.update(next_attempt_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(outbox.process_outbox(), (1, 0))

    def test_receipt_failure_is_visible_and_reuses_message_id_on_retry(self):
        delivery = self.queued()
        with patch("core.outbox.SentReminder.objects.get_or_create", side_effect=OperationalError("receipt unavailable")), self.assertLogs("core.outbox", level="ERROR"):
            self.assertEqual(outbox.process_outbox(), (0, 1))
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, "uncertain")
        self.assertFalse(SentReminder.objects.exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(outbox.retry_delivery(delivery.pk))
        self.assertFalse(outbox.retry_delivery(delivery.pk))
        self.assertEqual(outbox.process_outbox(), (1, 0))
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].extra_headers["Message-ID"], mail.outbox[1].extra_headers["Message-ID"])

    def test_claim_lease_prevents_second_worker_until_expiry(self):
        self.queued()
        first = outbox.claim_delivery()
        self.assertIsNotNone(first)
        self.assertIsNone(outbox.claim_delivery())
        EmailDelivery.objects.update(claimed_until=timezone.now() - timedelta(seconds=1))
        second = outbox.claim_delivery()
        self.assertNotEqual(first.lease, second.lease)
        self.assertEqual(second.attempts, 2)
        self.assertEqual(outbox.send_claimed(first), "stale")
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(EMAIL_MAX_ATTEMPTS=1)
    def test_expired_final_attempt_is_uncertain_and_requires_manual_retry(self):
        self.queued()
        outbox.claim_delivery()
        EmailDelivery.objects.update(claimed_until=timezone.now() - timedelta(seconds=1))
        self.assertEqual(outbox.process_outbox(), (0, 0))
        self.assertEqual(EmailDelivery.objects.get().status, "uncertain")
        self.assertIsNone(outbox.claim_delivery())

    def test_incident_notice_requires_verified_current_opt_in(self):
        notice = outbox.queue_reader_notice(self.member.pk, "Incident update", "Please contact the desk.", "incident:42")
        self.assertEqual(notice.event, "notice")
        self.assertEqual(outbox.queue_reader_notice(self.member.pk, "Incident update", "Please contact the desk.", "incident:42").pk, notice.pk)
        self.preference.verified_at = None
        self.preference.save()
        self.assertIsNone(outbox.queue_reader_notice(self.member.pk, "No opt-in", "Body", "incident:43"))

    def test_notice_is_rendered_in_the_recipients_language(self):
        self.preference.language = "hy"
        self.preference.save(update_fields=["language"])
        with translation.override("en"):
            notice = outbox.queue_reader_notice(self.member.pk, lambda: translation.get_language(), lambda: "language=" + translation.get_language(), "language-test")
            self.assertEqual((notice.subject, notice.body), ("hy", "language=hy"))
            self.assertEqual(translation.get_language(), "en")

    def test_scheduler_records_success_and_failure(self):
        call_command("library_tick", stdout=StringIO())
        run = JobRun.objects.latest("pk")
        self.assertTrue(run.success)
        self.assertEqual(run.counts["sent"], 1)
        self.assertIsNotNone(run.duration_seconds)
        with patch("core.management.commands.library_tick.send_pending", return_value=(0, 1)):
            with self.assertRaises(CommandError):
                call_command("library_tick", stdout=StringIO())
        self.assertFalse(JobRun.objects.latest("pk").success)

    def test_operations_permissions_and_safe_retry(self):
        delivery = self.queued()
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("operations")).status_code, 302)
        self.member.is_staff = True
        self.member.save()
        self.assertEqual(self.client.get(reverse("operations")).status_code, 403)
        self.member.user_permissions.add(*Permission.objects.filter(codename__in=["view_emaildelivery", "change_emaildelivery"]))
        self.assertEqual(self.client.get(reverse("operations")).status_code, 200)
        EmailDelivery.objects.filter(pk=delivery.pk).update(status="failed")
        self.client.post(reverse("retry_delivery", args=[delivery.pk]))
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, "failed")
        self.client.post(reverse("retry_delivery", args=[delivery.pk]), {"confirm": "retry"})
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, "pending")


class OutboxTransactionTests(TransactionTestCase):
    @skipUnless(connection.vendor == "postgresql", "Parallel worker claims require PostgreSQL")
    def test_parallel_workers_send_one_claim_only(self):
        member = User.objects.create_user("parallel-mail", email="parallel@example.test")
        ReminderPreference.objects.create(member=member, email=member.email, verified_at=timezone.now())
        outbox.queue_reader_notice(member.pk, "Parallel", "Body", "parallel-mail")
        gate = threading.Barrier(4)

        def worker():
            try:
                gate.wait(timeout=15)
                return outbox.process_outbox(limit=1)
            finally:
                connections.close_all()

        with patch("core.outbox.EmailMessage.send", return_value=1) as send:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: worker(), range(4)))
        self.assertEqual(sum(result[0] for result in results), 1)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(EmailDelivery.objects.get().status, "sent")

    def test_smtp_runs_outside_any_database_transaction(self):
        member = User.objects.create_user("network", email="network@example.test")
        ReminderPreference.objects.create(member=member, email=member.email, verified_at=timezone.now())
        outbox.queue_reader_notice(member.pk, "Hello", "Body", "network-test")

        def send(message, fail_silently=False):
            self.assertFalse(connection.in_atomic_block)
            self.assertTrue(connection.get_autocommit())
            return 1

        with patch("core.outbox.EmailMessage.send", autospec=True, side_effect=send):
            self.assertEqual(outbox.process_outbox(), (1, 0))


class OperationsChecksTests(TestCase):
    @override_settings(DEBUG=True, DEMO_MODE=True, EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend", PUBLIC_BASE_URL="http://localhost", DEFAULT_FROM_EMAIL="no-reply@localhost")
    def test_preflight_rejects_demo_mail_and_localhost(self):
        codes = {issue.id for issue in production_configuration(None)}
        self.assertTrue({"core.E201", "core.E202", "core.E203", "core.E205", "core.E206"}.issubset(codes))

    @override_settings(HEALTH_REQUIRE_SCHEDULER=True)
    def test_readiness_can_require_a_fresh_scheduler(self):
        self.assertEqual(self.client.get(reverse("health_ready")).status_code, 503)
        JobRun.objects.create(name="library_tick", success=True, finished_at=timezone.now())
        self.assertEqual(self.client.get(reverse("health_ready")).status_code, 200)

    def test_scheduler_check_reports_missing_or_stale_run(self):
        with self.assertRaises(CommandError):
            call_command("check_scheduler", stdout=StringIO())
        JobRun.objects.create(name="library_tick", success=True, finished_at=timezone.now())
        call_command("check_scheduler", stdout=StringIO())


class BackupTests(SimpleTestCase):
    def test_restore_checksums_and_preserves_the_previous_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.sqlite3"
            with sqlite3.connect(source) as database:
                database.execute("CREATE TABLE books (title TEXT)")
                database.execute("INSERT INTO books VALUES ('Original title')")
            media = root / "media"
            media.mkdir()
            (media / "cover.txt").write_text("original cover")
            with patch("core.backups.database_options", return_value=("sqlite3", {"NAME": str(source)})):
                archive = root / "backup.zip"
                create_backup(archive, media_root=media)
                destination = root / "restored.sqlite3"
                with sqlite3.connect(destination) as database:
                    database.execute("CREATE TABLE old_data (value TEXT)")
                target_media = root / "restored-media"
                target_media.mkdir()
                (target_media / "old.txt").write_text("previous cover")
                safety = restore_backup(archive, str(destination), target_media, root / "safety")
                self.assertTrue(safety.exists())
                with sqlite3.connect(destination) as database:
                    self.assertEqual(database.execute("SELECT title FROM books").fetchone()[0], "Original title")
                self.assertEqual((target_media / "cover.txt").read_text(), "original cover")
                self.assertFalse((target_media / "old.txt").exists())
                unpacked = root / "previous"
                unpacked.mkdir()
                unpack_verified(safety, unpacked)
                self.assertEqual((unpacked / "media/old.txt").read_text(), "previous cover")
                with self.assertRaises(CommandError):
                    restore_backup(archive, str(source), target_media, root / "safety")

    def test_corrupt_backup_is_rejected_before_target_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "corrupt.zip"
            manifest = {"format": "folio-backup", "version": 1, "engine": "sqlite3", "database_file": "database.sqlite3", "files": {"database.sqlite3": {"sha256": "incorrect", "bytes": 4}}}
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("manifest.json", json.dumps(manifest))
                output.writestr("database.sqlite3", b"fake")
            with self.assertRaises(CommandError):
                unpack_verified(archive, root / "extracted")
