from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef, Q

from core.models import BookCopy, Loan


class Command(BaseCommand):
    help = "Report mismatches between circulation records and physical copy status. Does not modify data."

    def handle(self, **options):
        active = Loan.objects.active().filter(copy_id=OuterRef("pk"))
        copies = BookCopy.objects.annotate(
            has_hold=Exists(active.filter(picked_up_at__isnull=True)),
            has_loan=Exists(active.filter(picked_up_at__isnull=False)),
        )
        mismatches = copies.filter(
            Q(status="available") & (Q(has_hold=True) | Q(has_loan=True))
            | Q(status="reserved", has_hold=False)
            | Q(status="borrowed", has_loan=False)
        ).order_by("barcode")
        count = 0
        for copy in mismatches.iterator():
            count += 1
            self.stdout.write(f"{copy.barcode}: {copy.status} (hold={copy.has_hold}, loan={copy.has_loan})")
        if count:
            raise CommandError(f"{count} inconsistent copy record(s). Inspect the loans before making corrections.")
        self.stdout.write(self.style.SUCCESS("Circulation records are consistent."))
