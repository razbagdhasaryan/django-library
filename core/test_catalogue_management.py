import csv
import io
from datetime import timedelta

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .catalogue_io import COLUMNS, ImportConflict, apply_import, catalogue_csv, normalize_isbn, parse_csv, prepare_import
from .models import Book, BookCopy, Publisher
from .site_admin import LibrarySettingsForm
from .site_models import CatalogueImport, LibrarySettings, default_hours


def csv_bytes(**overrides):
    values = {"title": "The example book", "author": "Example Author", "publisher": "Example Press", "language": "English", "genre": "Fiction", "copies": "2", "location": "A-1", **overrides}
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerow(values)
    return output.getvalue().encode()


class CatalogueImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user("cataloguer", is_staff=True)
        cls.staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="core", codename__in=["add_book", "change_book", "view_book", "add_bookcopy"]))

    def test_isbn_check_digit_and_canonical_form(self):
        self.assertEqual(normalize_isbn("0-306-40615-2"), "9780306406157")
        self.assertEqual(normalize_isbn("978-0-306-40615-7"), "9780306406157")
        with self.assertRaises(ValidationError):
            normalize_isbn("9780306406158")

    def test_invalid_rows_prevent_the_whole_preview(self):
        batch, errors = prepare_import(csv_bytes(copies="-2"), "catalogue.csv", self.staff)
        self.assertIsNone(batch)
        self.assertTrue(errors)
        self.assertFalse(Book.objects.exists())
        self.assertFalse(CatalogueImport.objects.exists())

    def test_huge_and_unicode_numeric_values_are_validation_errors(self):
        for value in ("9" * 5000, "²", "１２"):
            with self.subTest(value=value[:10]):
                self.assertTrue(parse_csv(csv_bytes(copies=value))[1])

    def test_ambiguous_publisher_is_reported_before_writing(self):
        Publisher.objects.bulk_create([Publisher(name="Example Press"), Publisher(name="Example Press")])
        batch, errors = prepare_import(csv_bytes(), "catalogue.csv", self.staff)
        self.assertIsNone(batch)
        self.assertIn("publishers", str(errors))
        self.assertFalse(Book.objects.exists())

    def test_duplicate_rows_and_oversized_files_are_refused(self):
        text = csv_bytes().decode()
        rows, errors = parse_csv((text + text.splitlines()[1] + "\n").encode())
        self.assertTrue(errors)
        self.assertIn("more than once", str(errors))
        self.assertTrue(parse_csv(b"a" * (2 * 1024 * 1024 + 1))[1])

    def test_preview_is_read_only_and_apply_is_idempotent(self):
        batch, errors = prepare_import(csv_bytes(isbn="9780306406157"), "catalogue.csv", self.staff)
        self.assertFalse(errors)
        self.assertFalse(Book.objects.exists())
        apply_import(batch.pk, self.staff)
        apply_import(batch.pk, self.staff)
        self.assertEqual(Book.objects.count(), 1)
        self.assertEqual(BookCopy.objects.count(), 2)

    def test_updating_metadata_preserves_existing_copies(self):
        batch, _ = prepare_import(csv_bytes(isbn="9780306406157"), "one.csv", self.staff)
        apply_import(batch.pk, self.staff)
        barcodes = list(BookCopy.objects.values_list("barcode", flat=True))
        batch, _ = prepare_import(csv_bytes(isbn="9780306406157", title="Updated title", copies="1"), "two.csv", self.staff)
        apply_import(batch.pk, self.staff)
        self.assertEqual(Book.objects.get().title, "Updated title")
        self.assertEqual(list(BookCopy.objects.values_list("barcode", flat=True)), barcodes)

    def test_concurrent_catalogue_edit_requires_a_new_preview(self):
        first, _ = prepare_import(csv_bytes(), "first.csv", self.staff)
        apply_import(first.pk, self.staff)
        batch, _ = prepare_import(csv_bytes(description="New description"), "update.csv", self.staff)
        Book.objects.update(description="Someone else's edit")
        with self.assertRaises(ImportConflict):
            apply_import(batch.pk, self.staff)
        self.assertEqual(Book.objects.get().description, "Someone else's edit")

    def test_expired_and_foreign_previews_cannot_be_applied(self):
        batch, _ = prepare_import(csv_bytes(), "first.csv", self.staff)
        other = User.objects.create_user("another_staff", is_staff=True)
        with self.assertRaises(CatalogueImport.DoesNotExist):
            apply_import(batch.pk, other)
        CatalogueImport.objects.filter(pk=batch.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(ImportConflict):
            apply_import(batch.pk, self.staff)
        self.assertFalse(Book.objects.exists())

    def test_ordinary_reader_cannot_upload_or_export_catalogue(self):
        reader = User.objects.create_user("reader")
        self.client.force_login(reader)
        self.assertEqual(self.client.get(reverse("manage_catalogue")).status_code, 302)
        self.assertEqual(self.client.get(reverse("export_catalogue")).status_code, 302)
        reader.is_staff = True
        reader.save()
        self.assertEqual(self.client.get(reverse("manage_catalogue")).status_code, 403)

    def test_staff_upload_then_apply_needs_two_distinct_requests(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse("manage_catalogue"), {"action": "validate", "file": SimpleUploadedFile("books.csv", csv_bytes(), content_type="text/csv")})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Book.objects.exists())
        batch = CatalogueImport.objects.get()
        response = self.client.post(reverse("manage_catalogue"), {"action": "apply", "batch_id": batch.pk})
        self.assertRedirects(response, reverse("manage_catalogue"))
        self.assertEqual(Book.objects.count(), 1)

    def test_csv_export_does_not_execute_spreadsheet_formulas(self):
        publisher = Publisher.objects.create(name="Test Press")
        book = Book.objects.create(title="=1+1", author="@someone", publisher=publisher, genre="Fiction")
        content = catalogue_csv([book])
        rows = list(csv.reader(io.StringIO(content.lstrip("\ufeff"))))
        self.assertEqual(rows[1][0], "'=1+1")
        self.assertEqual(rows[1][1], "'@someone")


class LibraryConfigurationTests(TestCase):
    def test_real_library_confirmation_requires_contact_details(self):
        config = LibrarySettings(is_configured=True)
        with self.assertRaises(ValidationError):
            config.full_clean()

    def test_services_use_configured_hours_and_contact_details(self):
        config = LibrarySettings.get_solo()
        config.email = "desk@example.test"
        config.phone = "+37400000000"
        config.address = "Test location for automated checks"
        config.is_configured = True
        config.opening_hours = [{"day": row["day"], "open": "11:00", "close": "16:00", "closed": False} for row in default_hours()]
        config.full_clean()
        config.save()
        response = self.client.get(reverse("services"))
        self.assertContains(response, "11:00")
        self.assertContains(self.client.get(reverse("contact")), "desk@example.test")

    def test_opening_hours_form_rejects_closing_before_opening(self):
        data = {"name": "Folio", "city": "Yerevan", "tagline": "Reading room"}
        for row in default_hours():
            data.update({row["day"].lower() + "_open": "18:00", row["day"].lower() + "_close": "09:00"})
        form = LibrarySettingsForm(data=data, instance=LibrarySettings(pk=1))
        self.assertFalse(form.is_valid())
        self.assertIn("monday_close", form.errors)
