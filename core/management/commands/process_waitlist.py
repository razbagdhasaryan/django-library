from django.core.management.base import BaseCommand
from django.db.models import Subquery

from core.circulation import allocate_waiting
from core.models import BookCopy, WaitEntry


class Command(BaseCommand):
    help = "Allocate free copies to waiting members in arrival order."

    def handle(self, **options):
        available = BookCopy.objects.filter(status="available").values("book_id")
        titles = (
            WaitEntry.objects.filter(paused=False, book_id__in=Subquery(available))
            .order_by()
            .values_list("book_id", flat=True)
            .distinct()
        )
        allocated = sum(allocate_waiting(pk) for pk in list(titles))
        self.stdout.write(f"Allocated {allocated} reservation(s).")
