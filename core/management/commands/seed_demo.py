import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import Book, BookCopy, Loan, Publisher

CATALOGUE = Path(__file__).resolve().parents[2] / "data" / "sample_catalogue.json"


class Command(BaseCommand):
    help = "Install the sample catalogue and its physical copies."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true", help="Delete the existing catalogue and loan history first."
        )
        parser.add_argument("--copies", type=int, default=3, help="Copies per title (default 3).")

    @transaction.atomic
    def handle(self, **options):
        if not settings.DEMO_MODE:
            raise CommandError("Demo seed is disabled when DEMO_MODE=False. Never seed a real library database.")
        count = options["copies"]
        if count < 0:
            raise CommandError("The number of copies must be non-negative.")
        if options["reset"]:
            Loan.objects.all().delete()
            BookCopy.objects.all().delete()
            Book.objects.all().delete()
            Publisher.objects.all().delete()

        created = 0
        for number, edition in enumerate(json.loads(CATALOGUE.read_text(encoding="utf-8")), 1):
            publisher, _ = Publisher.objects.get_or_create(name=edition.pop("publisher"))
            book, new = Book.objects.get_or_create(
                title=edition.pop("title"),
                author=edition.pop("author"),
                defaults={**edition, "publisher": publisher},
            )
            created += new
            if not book.jacket:
                book.jacket = edition["jacket"]
                book.save(update_fields=["jacket"])
            for copy_no in range(1, count + 1):
                BookCopy.objects.get_or_create(
                    barcode=f"NLA-{number:04d}-{copy_no}",
                    defaults={
                        "book": book,
                        "location": f"Main Hall, Shelf {chr(65 + (number - 1) % 26)}",
                    },
                )
        self.stdout.write(
            self.style.SUCCESS(
                f"{created} new title(s). Catalogue: {Book.objects.count()} titles, {BookCopy.objects.count()} copies."
            )
        )
