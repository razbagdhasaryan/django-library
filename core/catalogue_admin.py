from pathlib import PurePath

from django import forms
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from . import catalogue_io
from .models import Book
from .site_models import CatalogueImport


class CatalogueUploadForm(forms.Form):
    file = forms.FileField(label=_("Catalogue CSV"), widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}))

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > catalogue_io.MAX_BYTES:
            raise forms.ValidationError(_("The file must be no larger than 2 MB."))
        if not upload.name.lower().endswith(".csv"):
            raise forms.ValidationError(_("Choose a CSV file."))
        return upload


@staff_member_required
@permission_required(("core.add_book", "core.change_book", "core.add_bookcopy"), raise_exception=True)
@never_cache
@require_http_methods(["GET", "POST"])
def manage_catalogue(request):
    form, batch, errors = CatalogueUploadForm(), None, []
    if request.method == "POST":
        if request.POST.get("action") == "apply":
            try:
                batch = catalogue_io.apply_import(request.POST.get("batch_id"), request.user)
            except (CatalogueImport.DoesNotExist, ValidationError, ValueError):
                raise Http404
            except (catalogue_io.ImportConflict, IntegrityError) as error:
                errors = [{"row": 0, "message": str(error) if isinstance(error, catalogue_io.ImportConflict) else _("The catalogue changed. Review a fresh preview before importing.")}]
            else:
                messages.success(request, _("Catalogue imported successfully. Existing loans and copies were preserved."))
                return redirect("manage_catalogue")
        else:
            form = CatalogueUploadForm(request.POST, request.FILES)
            if form.is_valid():
                upload = form.cleaned_data["file"]
                batch, errors = catalogue_io.prepare_import(upload.read(catalogue_io.MAX_BYTES + 1), PurePath(upload.name).name, request.user)
    return render(request, "core/manage_catalogue.html", {"form": form, "batch": batch, "preview": batch.rows[:30] if batch else [], "summary": batch.summary if batch else {}, "errors": errors, "tab": "catalogue"})


@staff_member_required
@permission_required("core.view_book", raise_exception=True)
@require_GET
def export_catalogue(request):
    books = Book.objects.select_related("publisher").prefetch_related("copies").order_by("title", "pk")
    response = HttpResponse(catalogue_io.catalogue_csv(books), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="folio-catalogue.csv"'
    response["Cache-Control"] = "private, no-store"
    return response


@staff_member_required
@permission_required("core.add_book", raise_exception=True)
@require_GET
def catalogue_csv_template(request):
    header = ",".join(catalogue_io.COLUMNS)
    response = HttpResponse("\ufeff" + header + "\r\n", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="folio-import-template.csv"'
    return response
