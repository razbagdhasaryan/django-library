from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.ops_models import JobRun


class Command(BaseCommand):
    help = "Fail when the scheduler has not completed a successful run recently."

    def add_arguments(self, parser):
        parser.add_argument("--max-age", type=int, default=settings.SCHEDULER_MAX_AGE_SECONDS)

    def handle(self, **options):
        fresh = timezone.now() - timedelta(seconds=options["max_age"])
        run = JobRun.objects.filter(name="library_tick", success=True, finished_at__gte=fresh).order_by("-finished_at").first()
        if run is None:
            raise CommandError("No recent successful scheduler run. Inspect Operations and worker logs.")
        self.stdout.write(f"Scheduler healthy; last success {run.finished_at.isoformat()}.")
