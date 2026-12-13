import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.site_models import LibrarySettings


class Command(BaseCommand):
    help = "Set real library contact details and opening hours before first production startup."

    def add_arguments(self, parser):
        for field in ("name", "city", "email", "phone", "address", "map_url", "visit_note"):
            parser.add_argument("--" + field.replace("_", "-"))
        parser.add_argument("--hours-json", help="UTF-8 JSON file with Monday–Sunday day/open/close/closed records.")
        parser.add_argument("--confirm-hours", action="store_true", help="Confirm that the stored opening hours have been reviewed.")

    @transaction.atomic
    def handle(self, **options):
        config = LibrarySettings.get_solo()
        for field in ("name", "city", "email", "phone", "address", "map_url", "visit_note"):
            if options[field] is not None:
                setattr(config, field, options[field])
        if options["hours_json"]:
            try:
                config.opening_hours = json.loads(Path(options["hours_json"]).read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise CommandError("Unable to read opening hours: " + str(error)) from error
        if options["confirm_hours"]:
            config.is_configured = True
        try:
            config.full_clean()
        except ValidationError as error:
            raise CommandError("; ".join(error.messages)) from error
        config.save()
        self.stdout.write(self.style.SUCCESS("Library settings saved. " + ("Contact details and hours confirmed." if config.is_configured else "Review opening hours and run again with --confirm-hours before production startup.")))
