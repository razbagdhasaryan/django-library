from datetime import timedelta

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.ops_models import JobRun
from core.reminders import send_pending
from core.discovery_cache import prune_cache


class Command(BaseCommand):
    help = "Expire holds, allocate copies and deliver queued notices, recording a scheduler heartbeat."

    def handle(self, **options):
        run = JobRun.objects.create(name="library_tick")
        try:
            call_command("expire_holds", stdout=self.stdout)
            call_command("process_waitlist", stdout=self.stdout)
            sent, failed = send_pending()
            run.counts = {"sent": sent, "failed": failed}
            run.counts["discovery_pruned"] = prune_cache()
            self.stdout.write(f"Delivered {sent} message(s); {failed} failed attempt(s).")
            if failed:
                raise CommandError(f"{failed} delivery failure(s); retries are queued with backoff.")
            run.success = True
        except Exception as exc:
            run.success = False
            run.detail = f"{type(exc).__name__}: {str(exc)[:400]}"
            raise
        finally:
            run.finished_at = timezone.now()
            run.save(update_fields=["finished_at", "success", "detail", "counts"])
            JobRun.objects.filter(finished_at__lt=timezone.now() - timedelta(days=settings.JOB_HISTORY_DAYS)).delete()
