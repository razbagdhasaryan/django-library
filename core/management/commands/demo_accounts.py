import os
import secrets
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core import circulation, ledger
from core.membership import profile_for
from core.models import Book, FineSettlement, Loan, LoanEvent, SavedBook, WaitEntry


class Command(BaseCommand):
    help = "Create demo reader, circulation and manager accounts with a generated password. Demo mode only."

    def add_arguments(self, parser):
        parser.add_argument("--reset-passwords", action="store_true", help="Explicitly replace passwords for these three demo accounts.")
        parser.add_argument("--with-activity", action="store_true", help="Add fictional circulation history only when creating a new demo reader.")

    def _dated_pickup(self, loan, picked_up_at, actor):
        requested_at = picked_up_at - timedelta(minutes=15)
        expires = requested_at + timedelta(hours=settings.HOLD_HOURS)
        provisional_due = timezone.localdate(expires) + timedelta(days=settings.LOAN_PERIOD_DAYS)
        Loan.objects.filter(pk=loan.pk).update(loan_date=timezone.localdate(requested_at), hold_expires_at=expires, due_date=provisional_due)
        loan.events.filter(action=LoanEvent.RESERVED).update(created_at=requested_at, due_date=provisional_due)
        if not loan.confirm_pickup(now=picked_up_at, actor=actor):
            raise CommandError("Could not prepare the demo checkout. Check the borrowing policy and pickup window.")
        loan.events.filter(action=LoanEvent.PICKUP).update(created_at=picked_up_at)

    def _activity(self, reader, clerk, manager):
        waiting_titles = WaitEntry.objects.filter(paused=False).values("book_id")
        books = list(Book.objects.filter(copies__status="available").exclude(pk__in=waiting_titles).exclude(jacket="fahrenheit-451").order_by("pk").distinct()[:4])
        if len(books) < 3 or 0 < settings.MAX_ACTIVE_LOANS < 2:
            self.stdout.write("Activity skipped: it needs three available titles and an active-loan limit of at least two. Run seed_demo before creating the reader.")
            return

        def reserve(book):
            return circulation.reserve(book.pk, reader.pk, reader.first_name, reader.last_name, "+37400000000")

        now = timezone.now()
        history = reserve(books[0])
        self._dated_pickup(history, now - timedelta(days=settings.LOAN_PERIOD_DAYS + 3), clerk)
        returned_at = now - timedelta(days=1)
        history.mark_returned(when=timezone.localdate(returned_at), actor=clerk)
        history.events.filter(action=LoanEvent.RETURNED).update(created_at=returned_at)
        if history.outstanding > 0:
            receipt, _created = ledger.settle(
                history.pk, amount=history.outstanding, kind="paid", actor=manager, idempotency_key=uuid4(),
                note="Fictional demonstration payment. No money was received.", reference="DEMO-ACTIVITY",
            )
            settled_at = returned_at + timedelta(minutes=1)
            FineSettlement.objects.filter(pk=receipt.pk).update(created_at=settled_at)
            history.events.filter(action=LoanEvent.PAID).update(created_at=settled_at)

        current = reserve(books[1])
        elapsed_days = min(3, max(0, settings.LOAN_PERIOD_DAYS - 1))
        self._dated_pickup(current, now - timedelta(days=elapsed_days), clerk)
        reserve(books[2])
        overdue = 0
        if len(books) == 4 and (settings.MAX_ACTIVE_LOANS == 0 or settings.MAX_ACTIVE_LOANS >= 3) and not settings.BLOCK_BORROWING_ON_OVERDUE:
            late = reserve(books[3])
            self._dated_pickup(late, now - timedelta(days=settings.LOAN_PERIOD_DAYS + 2), clerk)
            overdue = 1
        profile = profile_for(reader)
        profile.staff_note += " Includes fictional circulation history."
        profile.save(update_fields=["staff_note", "updated_at"])
        self.stdout.write(f"Fictional demo activity: 1 hold, 1 current loan, 1 returned loan and {overdue} overdue loan(s).")

    @transaction.atomic
    def handle(self, **options):
        if not settings.DEMO_MODE:
            raise CommandError("Demo accounts are disabled when DEMO_MODE=False.")
        call_command("setup_roles", stdout=self.stdout)
        password = os.getenv("FOLIO_DEMO_PASSWORD") or secrets.token_urlsafe(16)
        if len(password) < 12:
            raise CommandError("FOLIO_DEMO_PASSWORD must contain at least 12 characters.")
        changed = []
        fresh = {}
        accounts = [
            ("reader@folio.test", "Ani", "Reader", None),
            ("desk@folio.test", "Aram", "Librarian", "Folio · Circulation"),
            ("manager@folio.test", "Mariam", "Manager", "Folio · Manager"),
        ]
        for email, first, last, role in accounts:
            user, created = User.objects.get_or_create(username=email, defaults={"email": email, "first_name": first, "last_name": last, "is_staff": bool(role)})
            if not created and not options["reset_passwords"]:
                self.stdout.write(f"{email}: existing account preserved")
                continue
            if not created and user.is_superuser:
                raise CommandError("Refusing to replace a superuser's password. Use a separate demo database.")
            user.set_password(password)
            user.is_staff = bool(role)
            user.save()
            if created:
                fresh[email] = user
            if role:
                user.groups.add(Group.objects.get(name=role))
            profile = profile_for(user)
            profile.phone = "+37400000000"
            profile.verified_at = timezone.now()
            profile.staff_note = "Local demonstration account."
            profile.save()
            if not role:
                for book in Book.objects.order_by("pk")[:3]:
                    SavedBook.objects.get_or_create(member=user, book=book)
            changed.append(email)
        if options["with_activity"]:
            if "reader@folio.test" in fresh:
                self._activity(fresh["reader@folio.test"], fresh.get("desk@folio.test"), fresh.get("manager@folio.test"))
            else:
                self.stdout.write("Activity skipped: the existing demo reader and all circulation records are preserved.")
        if changed:
            self.stdout.write(self.style.SUCCESS("Demo accounts: " + ", ".join(changed)))
            self.stdout.write("Password for the accounts created or reset above: " + password)
            self.stdout.write("These accounts are for demonstrations. Do not create them in the real library database.")
        else:
            self.stdout.write("No passwords changed. Use --reset-passwords only if you want to replace them.")
