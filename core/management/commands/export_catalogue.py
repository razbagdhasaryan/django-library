from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.catalogue_io import catalogue_csv
from core.models import Book


class Command(BaseCommand):
    help = "Export catalogue metadata and copy counts to a spreadsheet-safe UTF-8 CSV."

    def add_arguments(self, parser):
        parser.add_argument("path")

    def handle(self, **options):
        path = Path(options["path"])
        if path.exists():
            raise CommandError("The destination already exists. Choose a new filename.")
        books = Book.objects.select_related("publisher").prefetch_related("copies").order_by("title", "pk")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(catalogue_csv(books), encoding="utf-8", newline="")
        self.stdout.write(self.style.SUCCESS(f"Exported {books.count()} titles to {path}."))
