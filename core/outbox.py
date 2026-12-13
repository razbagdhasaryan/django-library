import logging
from datetime import timedelta
from smtplib import SMTPException
from uuid import uuid4

from django.conf import settings
from django.core.mail import BadHeaderError, EmailMessage
from django.db import DatabaseError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone, translation

from .models import ReminderPreference, SentReminder
from .ops_models import EmailDelivery

logger = logging.getLogger(__name__)


def current_preference(member_id, recipient=None):
    preferences = ReminderPreference.objects.filter(
        member_id=member_id, member__is_active=True,
        verified_at__isnull=False, email=F("member__email"),
    )
    if recipient is not None:
        preferences = preferences.filter(email=recipient)
    return preferences.first()


def queue_reader_notice(member_id, subject, body, dedupe_key):
    pref = current_preference(member_id)
    if not pref:
        return None
    with translation.override(pref.language):
        rendered_subject = str(subject() if callable(subject) else subject)
        rendered_body = str(body() if callable(body) else body)
    delivery, _created = EmailDelivery.objects.get_or_create(
        dedupe_key=dedupe_key,
        defaults={"member_id": member_id, "recipient": pref.email, "subject": " ".join(rendered_subject.splitlines())[:255], "body": rendered_body},
    )
    return delivery


def claim_delivery(delivery_id=None):
    now = timezone.now()
    retryable = Q(status__in=["pending", "failed", "uncertain"], next_attempt_at__lte=now)
    abandoned = Q(status="processing", claimed_until__lte=now)
    with transaction.atomic():
        candidates = EmailDelivery.objects.filter(retryable | abandoned, attempts__lt=settings.EMAIL_MAX_ATTEMPTS)
        if delivery_id is not None:
            candidates = candidates.filter(pk=delivery_id)
        options = {"skip_locked": True} if connection.features.has_select_for_update_skip_locked else {}
        delivery = candidates.select_for_update(**options).order_by("next_attempt_at", "pk").first()
        if delivery is None:
            return None
        if delivery.status == "processing":
            delivery.last_error = "Previous worker lease expired. The message may already have been accepted."
        delivery.status = "processing"
        delivery.attempts += 1
        delivery.lease = uuid4()
        delivery.claimed_until = now + timedelta(seconds=settings.EMAIL_LEASE_SECONDS)
        delivery.save(update_fields=["status", "attempts", "lease", "claimed_until", "last_error", "updated_at"])
        return delivery


def eligible(delivery):
    if not delivery.member_id or not current_preference(delivery.member_id, delivery.recipient):
        return False
    if delivery.event == "notice":
        return True
    from .reminders import events

    loans = events().get(delivery.event)
    if loans is None or not delivery.loan_id:
        return False
    return loans.filter(pk=delivery.loan_id, member_id=delivery.member_id, due_date=delivery.due_date).exists()


def _owned(delivery):
    return EmailDelivery.objects.filter(pk=delivery.pk, status="processing", lease=delivery.lease)


def _retry_later(delivery, status, detail):
    delay = min(settings.EMAIL_RETRY_MAX_SECONDS, settings.EMAIL_RETRY_BASE_SECONDS * 2 ** min(delivery.attempts - 1, 12))
    _owned(delivery).update(
        status=status, last_error=detail[:500], claimed_until=None, lease=None,
        next_attempt_at=timezone.now() + timedelta(seconds=delay), updated_at=timezone.now(),
    )


def send_claimed(delivery):
    if not _owned(delivery).filter(claimed_until__gt=timezone.now()).exists():
        return "stale"
    if not eligible(delivery):
        _owned(delivery).update(status="cancelled", claimed_until=None, lease=None, last_error="Recipient or loan is no longer eligible.", updated_at=timezone.now())
        return "cancelled"
    receipt = {"loan_id": delivery.loan_id, "event": delivery.event, "due_date": delivery.due_date}
    if delivery.event != "notice" and SentReminder.objects.filter(**receipt).exists():
        _owned(delivery).update(status="sent", sent_at=timezone.now(), claimed_until=None, lease=None, updated_at=timezone.now())
        return "already_sent"
    try:
        # No transaction or circulation lock is held during network I/O.
        accepted = EmailMessage(
            delivery.subject, delivery.body, settings.DEFAULT_FROM_EMAIL, [delivery.recipient],
            headers={"Message-ID": delivery.message_id},
        ).send(fail_silently=False)
        if not accepted:
            raise SMTPException("No message accepted")
    except BadHeaderError:
        _owned(delivery).update(status="failed", attempts=settings.EMAIL_MAX_ATTEMPTS, claimed_until=None, lease=None, last_error="Invalid email headers. Correct the contact details before retrying.", updated_at=timezone.now())
        logger.warning("Email delivery %s has invalid headers.", delivery.pk)
        return "failed"
    except (OSError, SMTPException) as exc:
        _retry_later(delivery, "failed", f"{type(exc).__name__}: mail was not acknowledged; retry may duplicate an accepted message.")
        logger.warning("Email delivery %s failed (%s).", delivery.pk, type(exc).__name__)
        return "failed"
    try:
        with transaction.atomic():
            owned = _owned(delivery).select_for_update().first()
            if owned is None:
                logger.error("Email delivery %s was accepted after its lease changed.", delivery.pk)
                return "uncertain"
            if delivery.event != "notice":
                SentReminder.objects.get_or_create(**receipt)
            _owned(delivery).update(status="sent", sent_at=timezone.now(), claimed_until=None, lease=None, last_error="", updated_at=timezone.now())
    except DatabaseError:
        logger.exception("Email delivery %s accepted, but receipt could not be committed.", delivery.pk)
        try:
            _retry_later(delivery, "uncertain", "Mail accepted, but receipt could not be committed. A retry can send a duplicate.")
        except DatabaseError:
            logger.exception("Could not mark delivery %s uncertain; its lease will expire.", delivery.pk)
        return "uncertain"
    return "sent"


def process_outbox(limit=None):
    limit = settings.EMAIL_BATCH_SIZE if limit is None else limit
    now = timezone.now()
    EmailDelivery.objects.filter(status="processing", claimed_until__lte=now, attempts__gte=settings.EMAIL_MAX_ATTEMPTS).update(
        status="uncertain", claimed_until=None, lease=None,
        last_error="Worker stopped at the retry limit. Delivery must be checked before retrying.", updated_at=now,
    )
    sent = failed = 0
    for _ in range(limit):
        delivery = claim_delivery()
        if delivery is None:
            break
        outcome = send_claimed(delivery)
        sent += outcome == "sent"
        failed += outcome in {"failed", "uncertain"}
    return sent, failed


def retry_delivery(delivery_id):
    return bool(EmailDelivery.objects.filter(pk=delivery_id, status__in=["failed", "uncertain"]).update(
        status="pending", attempts=0, next_attempt_at=timezone.now(), claimed_until=None, lease=None,
        updated_at=timezone.now(),
    ))
