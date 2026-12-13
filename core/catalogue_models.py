from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.templatetags.static import static
from django.utils.translation import gettext_lazy as _
from .model_common import _locked

class Publisher(models.Model):
    name = models.CharField(max_length=255)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    website = models.URLField(blank=True)

    def __str__(self):
        return self.name


class Book(models.Model):
    LANGUAGE_CHOICES = [
        ("English", _("English")),
        ("Armenian", _("Armenian")),
        ("Russian", _("Russian")),
        ("French", _("French")),
        ("Spanish", _("Spanish")),
        ("German", _("German")),
        ("Chinese", _("Chinese")),
        ("Arabic", _("Arabic")),
        ("Portuguese", _("Portuguese")),
    ]

    GENRE_CHOICES = [
        ("Fiction", _("Fiction")),
        ("Non-Fiction", _("Non-Fiction")),
        ("Science", _("Science")),
        ("Sci-Fi", _("Sci-Fi")),
        ("Adventure", _("Adventure")),
        ("Fantasy", _("Fantasy")),
        ("Biography", _("Biography")),
        ("History", _("History")),
        ("Romance", _("Romance")),
        ("Classic", _("Classic")),
        ("Mystery", _("Mystery")),
        ("Self-Help", _("Self-Help")),
        ("Finance", _("Finance")),
        ("Psychology", _("Psychology")),
        ("Horror", _("Horror")),
    ]

    title = models.CharField(max_length=255)
    author = models.CharField(max_length=255)
    publication_year = models.IntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(9999)]
    )
    image = models.ImageField(upload_to="books/", null=True, blank=True)
    language = models.CharField(max_length=50, choices=LANGUAGE_CHOICES, default="English")
    genre = models.CharField(max_length=50, choices=GENRE_CHOICES)
    page_count = models.IntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    jacket = models.SlugField(blank=True, editable=False)
    description = models.TextField(blank=True)
    isbn = models.CharField(max_length=13, blank=True, db_index=True)
    edition = models.CharField(max_length=120, blank=True)

    # PROTECT: deleting a publisher must never silently take its books (and their loan history) along.
    publisher = models.ForeignKey(
        Publisher,
        on_delete=models.PROTECT,
        related_name="books",
    )

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.isbn:
            from .isbn import normalize_isbn

            self.isbn = normalize_isbn(self.isbn)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["isbn"], condition=~models.Q(isbn=""), name="book_nonempty_isbn_unique"),
            models.CheckConstraint(condition=models.Q(page_count__gt=0), name="book_pages_positive"),
            models.CheckConstraint(
                condition=models.Q(publication_year__range=(1, 9999)), name="book_year_valid"
            ),
        ]

    @property
    def cover_url(self):
        if self.image:
            return self.image.url
        return static(f"core/covers/{self.jacket}.webp") if self.jacket else ""

    @property
    def available_copies(self):
        return self.copies.filter(status="available").count()

    @property
    def language_code(self):
        return {
            "English": "en", "Armenian": "hy", "Russian": "ru", "French": "fr",
            "Spanish": "es", "German": "de", "Chinese": "zh", "Arabic": "ar",
            "Portuguese": "pt",
        }.get(self.language, "und")


class BookCopy(models.Model):
    STATUS_CHOICES = [
        ("available", _("Available")),
        ("reserved", _("On hold (awaiting pickup)")),
        ("borrowed", _("Borrowed")),
        ("lost", _("Lost")),
        ("damaged", _("Damaged")),
    ]

    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="copies")
    barcode = models.CharField(max_length=50, unique=True)
    acquisition_date = models.DateField(auto_now_add=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="available")
    location = models.CharField(max_length=100)

    @property
    def is_available(self):
        return self.status == "available"

    LOAN_DRIVEN_STATUSES = ("reserved", "borrowed")

    def clean(self):
        """Guard for forms (the admin and its inlines): the status must not drift away from the loans.

        The transitions themselves save with ``update_fields`` and do not go through here.
        """
        super().clean()
        stored = (
            None
            if self._state.adding
            else (_locked(BookCopy.objects.filter(pk=self.pk)).values("status", "book_id").first())
        )
        if stored is None:
            if self.status in self.LOAN_DRIVEN_STATUSES:
                raise ValidationError(
                    "A new copy cannot start as Reserved or Borrowed: those statuses are set by holds and loans."
                )
            return
        if stored["book_id"] != self.book_id and self.loans.exists():
            raise ValidationError(
                "A copy with loan history cannot be moved to another book: the history of those loans would change."
            )
        if self.status == stored["status"]:
            return  # untouched; rows that are already out of step can still be saved while repairing something else
        if self.status in self.LOAN_DRIVEN_STATUSES:
            raise ValidationError(
                "Reserved and Borrowed are set by holds and loans, not by hand. Use the Loans list: "
                "Confirm pickup, Cancel hold or Mark as returned."
            )
        if self.status == "available" and self.loans.active().exists():
            raise ValidationError(
                "This copy has an open hold or loan. Cancel the hold or mark the loan as returned first "
                "(Loans list); the copy then goes back on the shelf by itself."
            )

    class Meta:
        verbose_name_plural = "Book Copies"
        indexes = [models.Index(fields=["book", "status"], name="copy_book_status_idx")]

    def __str__(self):
        return f"{self.book.title} ({self.barcode})"
