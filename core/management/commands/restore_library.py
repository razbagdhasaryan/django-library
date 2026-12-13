from django.core.management.base import BaseCommand, CommandError

from core.backups import restore_backup


class Command(BaseCommand):
    help = "Verify and restore into explicit targets, backing up existing contents first. Stop writers before restoring."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("archive")
        parser.add_argument("--target-db", required=True, help="SQLite path or existing PostgreSQL database name.")
        parser.add_argument("--target-media", required=True)
        parser.add_argument("--safety-dir", required=True, help="Directory for the automatic backup of an existing target.")
        parser.add_argument("--confirm", required=True, help="Repeat the exact --target-db value.")
        parser.add_argument("--allow-current", action="store_true", help="Allow replacing configured targets while all web and worker processes are stopped.")

    def handle(self, **options):
        if options["confirm"] != options["target_db"]:
            raise CommandError("--confirm must exactly repeat --target-db.")
        safety = restore_backup(options["archive"], options["target_db"], options["target_media"], options["safety_dir"], options["allow_current"])
        if safety:
            self.stdout.write(f"Previous target saved to {safety}")
        self.stdout.write(self.style.SUCCESS("Restore complete. Run check, audit_circulation and the application smoke checks against the restored target before using it."))
