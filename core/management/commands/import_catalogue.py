from pathlib import Path

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from core.catalogue_io import ImportConflict, apply_import, prepare_import


class Command(BaseCommand):
    help = "Validate a UTF-8 catalogue CSV. Pass --apply to import after validation."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--username", required=True, help="Staff account recorded as the importer.")
        parser.add_argument("--apply", action="store_true")

    def handle(self, **options):
        try:
            actor = User.objects.get(username=options["username"], is_staff=True, is_active=True)
        except User.DoesNotExist as error:
            raise CommandError("Choose an active staff account.") from error
        if not actor.has_perms(("core.add_book", "core.change_book", "core.add_bookcopy")):
            raise CommandError("This account lacks catalogue-import permissions.")
        path = Path(options["path"])
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                raise CommandError("The CSV exceeds 2 MB.")
            content = path.read_bytes()
        except OSError as error:
            raise CommandError(str(error)) from error
        batch, errors = prepare_import(content, path.name, actor)
        if errors:
            raise CommandError("\n".join(f"Row {item['row']}: {item['message']}" for item in errors))
        self.stdout.write(str(batch.summary))
        if options["apply"]:
            try:
                apply_import(batch.pk, actor)
            except ImportConflict as error:
                raise CommandError(str(error)) from error
            self.stdout.write(self.style.SUCCESS("Catalogue imported."))
        else:
            batch.delete()
            self.stdout.write("Validation complete. No catalogue changes made. Add --apply to import.")
