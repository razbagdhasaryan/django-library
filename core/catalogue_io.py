import csv
import hashlib
import io
import json
import uuid
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import Book, BookCopy, Publisher
from .isbn import normalize_isbn
from .site_models import CatalogueImport, LibrarySettings

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000
COLUMNS = ("title", "author", "publisher", "isbn", "edition", "language", "genre", "publication_year", "page_count", "description", "copies", "location")
EDIT_FIELDS = ("title", "author", "isbn", "edition", "language", "genre", "publication_year", "page_count", "description")


class ImportConflict(Exception):
    pass


def parse_csv(content):
    if len(content) > MAX_BYTES:
        return [], [{"row": 0, "message": _("The file must be no larger than 2 MB.")}]
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], [{"row": 0, "message": _("Save the CSV as UTF-8 and try again.")}]
    if "\x00" in text:
        return [], [{"row": 0, "message": _("The CSV contains invalid characters.")}]
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        return [], [{"row": 1, "message": _("The CSV is empty.")}]
    reader.fieldnames = [name.strip().lower() for name in reader.fieldnames]
    missing = {"title", "author", "publisher"}.difference(reader.fieldnames)
    unknown = set(reader.fieldnames).difference(COLUMNS)
    if missing or unknown or len(set(reader.fieldnames)) != len(reader.fieldnames):
        return [], [{"row": 1, "message": _("Use the supplied CSV template with unique column names. Required columns: title, author, publisher.")}]
    rows, errors, seen = [], [], set()
    try:
        for number, values in enumerate(reader, 2):
            if number > MAX_ROWS + 1:
                errors.append({"row": number, "message": _("Import at most 2,000 titles at a time.")})
                break
            if not any(values.values()):
                continue
            if None in values:
                errors.append({"row": number, "message": _("This row has more values than column headings.")})
                continue
            row = {key: (values.get(key) or "").strip() for key in COLUMNS}
            try:
                for key in ("title", "author", "publisher"):
                    if not row[key] or len(row[key]) > 255:
                        raise ValidationError(_("Title, author and publisher are required and must fit within 255 characters."))
                row["isbn"] = normalize_isbn(row["isbn"])
                row["language"] = row["language"] or "English"
                row["genre"] = row["genre"] or "Fiction"
                if row["language"] not in dict(Book.LANGUAGE_CHOICES) or row["genre"] not in dict(Book.GENRE_CHOICES):
                    raise ValidationError(_("Choose a language and genre from the catalogue's supported values."))
                if len(row["edition"]) > 120 or len(row["description"]) > 20000 or len(row["location"]) > 100:
                    raise ValidationError(_("Edition, description or shelf location is too long."))
                for key, maximum in (("publication_year", 9999), ("page_count", 100000), ("copies", 100)):
                    value = row[key]
                    if value and (len(value) > 6 or not value.isascii() or not value.isdigit() or not (0 if key == "copies" else 1) <= int(value) <= maximum):
                        raise ValidationError(_("Year, pages and copies must be valid whole numbers; at most 100 copies per title."))
                    row[key] = int(value) if value else None
                key = ("isbn", row["isbn"]) if row["isbn"] else ("title", row["title"].casefold(), row["author"].casefold(), row["edition"].casefold())
                if key in seen:
                    raise ValidationError(_("This title or ISBN appears more than once in the file."))
                seen.add(key)
                row["location"] = row["location"] or "Main collection"
                row["row"] = number
                rows.append(row)
            except ValidationError as error:
                errors.append({"row": number, "message": "; ".join(error.messages)})
    except csv.Error:
        errors.append({"row": reader.line_num, "message": _("The CSV could not be parsed. Check quotes and delimiters.")})
    if not rows and not errors:
        errors.append({"row": 2, "message": _("Add at least one title below the header.")})
    return rows, errors


def matching_book(row, *, locked=False):
    queryset = Book.objects.select_related("publisher")
    if locked:
        queryset = queryset.select_for_update(of=("self",))
    if row["isbn"]:
        matches = list(queryset.filter(isbn=row["isbn"])[:2])
    else:
        matches = list(queryset.filter(title__iexact=row["title"], author__iexact=row["author"], edition__iexact=row["edition"])[:2])
    if len(matches) > 1:
        raise ImportConflict(_("Several catalogue records match this row. Add an ISBN or resolve the duplicates first."))
    return matches[0] if matches else None


def fingerprint(book):
    values = {key: getattr(book, key) for key in EDIT_FIELDS}
    values.update(publisher=book.publisher.name, copies=book.copies.count())
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def prepare_import(content, filename, actor):
    rows, errors = parse_csv(content)
    summary = {"titles": len(rows), "new_titles": 0, "updated_titles": 0, "new_copies": 0}
    if errors:
        return None, errors
    for row in rows:
        try:
            book = matching_book(row)
            if Publisher.objects.filter(name=row["publisher"]).count() > 1:
                raise ImportConflict(_("Several publishers share this exact name. Resolve the duplicates before importing."))
        except ImportConflict as error:
            errors.append({"row": row["row"], "message": str(error)})
            continue
        existing_copies = book.copies.count() if book else 0
        row.update(book_id=book.pk if book else None, fingerprint=fingerprint(book) if book else "", action="update" if book else "create")
        row["copies"] = row["copies"] if row["copies"] is not None else existing_copies if book else 1
        summary["updated_titles" if book else "new_titles"] += 1
        summary["new_copies"] += max(0, row["copies"] - existing_copies)
    if errors:
        return None, errors
    CatalogueImport.objects.filter(created_by=actor, expires_at__lt=timezone.now(), applied_at__isnull=True).delete()
    batch = CatalogueImport.objects.create(created_by=actor, expires_at=timezone.now() + timedelta(hours=1), rows=rows, summary=summary, source_name=filename[:200])
    return batch, []


@transaction.atomic
def apply_import(batch_id, actor):
    LibrarySettings.get_solo()
    LibrarySettings.objects.select_for_update().get(pk=1)
    batch = CatalogueImport.objects.select_for_update().get(pk=batch_id, created_by=actor)
    if batch.applied_at:
        return batch
    if batch.expires_at <= timezone.now():
        raise ImportConflict(_("This preview expired. Upload the file again to review current catalogue data."))
    for row in batch.rows:
        book = matching_book(row, locked=True)
        if (book.pk if book else None) != row["book_id"] or (book and fingerprint(book) != row["fingerprint"]):
            raise ImportConflict(_("The catalogue changed after this preview. Upload the file again before importing."))
        try:
            publisher, _created = Publisher.objects.get_or_create(name=row["publisher"])
        except Publisher.MultipleObjectsReturned as error:
            raise ImportConflict(_("Several publishers share this exact name. Resolve the duplicates before importing.")) from error
        if book:
            for key in EDIT_FIELDS:
                setattr(book, key, row[key])
            book.publisher = publisher
            book.full_clean()
            book.save()
        else:
            book = Book(publisher=publisher, **{key: row[key] for key in EDIT_FIELDS})
            book.full_clean()
            book.save()
        for _index in range(max(0, row["copies"] - book.copies.count())):
            BookCopy.objects.create(book=book, barcode="FL-" + uuid.uuid4().hex[:16].upper(), location=row["location"])
    batch.applied_at = timezone.now()
    batch.save(update_fields=["applied_at"])
    return batch


def spreadsheet_safe(value):
    value = "" if value is None else str(value)
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def catalogue_csv(books):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(COLUMNS)
    for book in books:
        values = {key: getattr(book, key) for key in EDIT_FIELDS}
        values.update(publisher=book.publisher.name, copies=book.copies.count(), location="")
        writer.writerow([spreadsheet_safe(values[key]) for key in COLUMNS])
    return "\ufeff" + output.getvalue()
