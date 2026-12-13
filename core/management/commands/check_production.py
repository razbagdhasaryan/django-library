from django.core.checks import ERROR, run_checks
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Validate deployment configuration, including real email and public library details."
    requires_system_checks = []

    def handle(self, **options):
        issues = run_checks(include_deployment_checks=True)
        for issue in issues:
            self.stderr.write(str(issue))
        errors = [issue for issue in issues if issue.level >= ERROR]
        if errors:
            raise CommandError(f"Production preflight failed: {len(errors)} error(s).")
        self.stdout.write(self.style.SUCCESS("Production configuration passed."))
