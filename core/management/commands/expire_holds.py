"""Release uncollected reservations."""

from django.core.management.base import BaseCommand

from core.models import Loan

BATCH = 500


class Command(BaseCommand):
    help = "Release holds that nobody collected within HOLD_HOURS (copies go back on the shelf)."

    def handle(self, *args, **options):
        total = 0
        while True:
            released = Loan.objects.release_expired_holds(batch=BATCH)
            total += released
            if released < BATCH:
                break
        self.stdout.write(f"Released {total} expired hold(s).")
