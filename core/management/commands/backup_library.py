from django.core.management.base import BaseCommand

from core.backups import create_backup


class Command(BaseCommand):
    help = "Create a checksummed database and media archive. Keep the archive private and encrypt off-site copies."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True, help="New ZIP archive path.")

    def handle(self, **options):
        manifest = create_backup(options["output"])
        self.stdout.write(self.style.SUCCESS(f"Backup created: {len(manifest['files'])} files, {manifest['engine']}."))
