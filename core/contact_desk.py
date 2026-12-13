from django import forms
from django.contrib import messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import ContactMessage
from .search import matching_words, normalized_query


class InquiryForm(forms.Form):
    status = forms.ChoiceField(label=_("Status"), choices=[("open", _("New")), ("in_progress", _("In progress")), ("resolved", _("Resolved"))])
    staff_note = forms.CharField(label=_("Internal note"), max_length=4000, required=False, widget=forms.Textarea(attrs={"rows": 4}))


@staff_member_required
@permission_required("core.view_contactmessage", raise_exception=True)
@never_cache
def inbox(request):
    query = normalized_query(request.GET.get("q", ""))
    status = request.GET.get("status", "open")
    if status not in {"all", "open", "in_progress", "resolved"}:
        status = "open"
    rows = ContactMessage.objects.select_related("handled_by")
    if query:
        rows = matching_words(rows, query, ("first_name", "last_name", "email", "subject", "message"))
    if status != "all":
        rows = rows.filter(status=status)
    counts = ContactMessage.objects.aggregate(all=Count("pk"), open=Count("pk", filter=Q(status="open")), in_progress=Count("pk", filter=Q(status="in_progress")), resolved=Count("pk", filter=Q(status="resolved")))
    return render(request, "core/inbox.html", {"page": Paginator(rows, 20).get_page(request.GET.get("page")), "q": query, "status": status, "counts": counts, "tab": "inbox"})


@staff_member_required
@permission_required("core.view_contactmessage", raise_exception=True)
@never_cache
@require_http_methods(["GET", "POST"])
def inquiry(request, pk):
    item = get_object_or_404(ContactMessage.objects.select_related("handled_by"), pk=pk)
    form = InquiryForm(request.POST if request.method == "POST" else None, initial={"status": item.status, "staff_note": item.staff_note})
    if request.method == "POST":
        if not request.user.has_perm("core.change_contactmessage"):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied
        if form.is_valid():
            with transaction.atomic():
                item = ContactMessage.objects.select_for_update().get(pk=pk)
                item.status = form.cleaned_data["status"]
                item.staff_note = form.cleaned_data["staff_note"]
                item.handled_by = request.user
                item.handled_at = timezone.now() if item.status == "resolved" else None
                item.save(update_fields=["status", "staff_note", "handled_by", "handled_at"])
                LogEntry.objects.log_actions(user_id=request.user.pk, queryset=ContactMessage.objects.filter(pk=pk), action_flag=CHANGE, change_message="Updated enquiry status and internal note.")
            messages.success(request, _("Enquiry updated."))
            return redirect("inquiry", pk=pk)
    return render(request, "core/inquiry.html", {"inquiry": item, "form": form, "reply_url": item.reply_url, "tab": "inbox"})
