from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .ops_models import EmailDelivery, JobRun
from .outbox import retry_delivery as requeue


@staff_member_required
@permission_required("core.view_emaildelivery", raise_exception=True)
@never_cache
def operations(request):
    deliveries = EmailDelivery.objects.all()
    counts = {key: 0 for key in EmailDelivery.Status.values}
    counts.update(dict(deliveries.values("status").annotate(total=Count("pk")).values_list("status", "total")))
    status = request.GET.get("status", "")
    if status in EmailDelivery.Status.values:
        deliveries = deliveries.filter(status=status)
    else:
        status = ""
    last_success = JobRun.objects.filter(name="library_tick", success=True).order_by("-finished_at").first()
    stale = not last_success or last_success.finished_at < timezone.now() - timedelta(seconds=settings.SCHEDULER_MAX_AGE_SECONDS)
    return render(request, "core/operations.html", {
        "counts": counts, "page": Paginator(deliveries, 25).get_page(request.GET.get("page")),
        "recent_runs": JobRun.objects.filter(name="library_tick")[:10], "last_success": last_success,
        "scheduler_stale": stale, "mail_backend": settings.EMAIL_BACKEND.rsplit(".", 2)[-2],
        "has_retry_permission": request.user.has_perm("core.change_emaildelivery"),
        "status": status, "status_options": EmailDelivery.Status.choices, "tab": "operations",
    })


@staff_member_required
@permission_required(("core.view_emaildelivery", "core.change_emaildelivery"), raise_exception=True)
@require_POST
def retry_delivery(request, pk):
    delivery = get_object_or_404(EmailDelivery, pk=pk)
    if request.POST.get("confirm") != "retry":
        messages.error(request, _("Confirm the retry after checking whether the message was delivered."))
    elif requeue(delivery.pk):
        messages.success(request, _("The message is queued for the next worker run."))
    else:
        messages.info(request, _("This message cannot be retried in its current state."))
    return redirect("operations")
