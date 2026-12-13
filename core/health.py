from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe


@require_safe
@never_cache
def live(request):
    return JsonResponse({"status": "ok"})


@require_safe
@never_cache
def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        if settings.HEALTH_REQUIRE_SCHEMA:
            executor = MigrationExecutor(connection)
            if executor.migration_plan(executor.loader.graph.leaf_nodes()):
                return JsonResponse({"status": "unavailable"}, status=503)
        if settings.HEALTH_REQUIRE_SCHEDULER:
            from .ops_models import JobRun

            fresh = timezone.now() - timedelta(seconds=settings.SCHEDULER_MAX_AGE_SECONDS)
            if not JobRun.objects.filter(name="library_tick", success=True, finished_at__gte=fresh).exists():
                return JsonResponse({"status": "unavailable"}, status=503)
    except DatabaseError:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})
