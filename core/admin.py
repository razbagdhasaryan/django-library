from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.html import format_html

from . import circulation
from .forms import normalize_phone
from .isbn import normalize_isbn
from .models import (
    Book, BookCopy, ContactMessage, CopyIncident, EmailDelivery, FineSettlement, JobRun,
    Loan, LoanEvent, Publisher, ReaderProfile, ThrottleEvent,
)

COPY_STATUS_HELP = (
    "Reserved and Borrowed are set automatically by holds and loans (Loans list: Confirm pickup, Cancel hold, "
    "Mark as returned). By hand you can withdraw a copy (Lost, Damaged) or put a copy that has no open hold or "
    "loan back on the shelf (Available)."
)


class CopyStatusHelpMixin:
    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == "status":
            kwargs["help_text"] = COPY_STATUS_HELP
        return super().formfield_for_choice_field(db_field, request, **kwargs)


class BookCopyInline(CopyStatusHelpMixin, admin.TabularInline):
    # BookCopy.clean() refuses statuses that would drift away from the loans, for every row saved here.
    model = BookCopy
    extra = 1


class LoanHistoryInline(admin.TabularInline):
    """Loan history inside a copy/user page. View-only: holds and loans change state through the actions on
    the Loans list (confirm pickup / cancel hold / mark as returned), which keep the copy's status in step."""

    model = Loan
    extra = 0
    can_delete = False
    fields = (
        "transaction_code",
        "borrower_first_name",
        "borrower_last_name",
        "loan_date",
        "picked_up_at",
        "hold_expires_at",
        "due_date",
        "return_date",
        "fine_amount",
    )
    readonly_fields = fields
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        # Loan.__str__ reads the member and the book; fetch them with the loans, not one by one.
        return super().get_queryset(request).select_related("member", "copy__book")


class LoanInline(LoanHistoryInline):
    pass


class UserLoanInline(LoanHistoryInline):
    pass


class CustomUserAdmin(BaseUserAdmin):
    inlines = (UserLoanInline,)
    list_display = ("username", "email", "first_name", "last_name", "is_staff")


admin.site.unregister(User)
admin.site.register(User, CustomUserAdmin)


@admin.register(Publisher)
class PublisherAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "website")
    search_fields = ("name",)


class BookAdminForm(forms.ModelForm):
    isbn = forms.CharField(max_length=32, required=False, label="ISBN", help_text="ISBN-10 or ISBN-13; spaces and hyphens are accepted.")

    class Meta:
        model = Book
        fields = "__all__"

    def clean_isbn(self):
        return normalize_isbn(self.cleaned_data.get("isbn", ""))


@admin.register(Book)
class BookAdmin(admin.ModelAdmin):
    form = BookAdminForm
    list_display = ("title", "author", "genre", "available")
    list_filter = ("genre",)
    search_fields = ("title", "author", "isbn")
    inlines = [BookCopyInline]

    def get_queryset(self, request):
        # One grouped query for the whole page instead of a COUNT per row (Book.available_copies).
        return (
            super()
            .get_queryset(request)
            .annotate(_available=Count("copies", filter=Q(copies__status="available")))
        )

    @admin.display(description="Available copies", ordering="_available")
    def available(self, obj):
        return obj._available


@admin.register(BookCopy)
class BookCopyAdmin(CopyStatusHelpMixin, admin.ModelAdmin):
    list_display = ("book", "barcode", "status", "location")
    list_filter = ("status", "location")
    list_select_related = ("book",)
    search_fields = ("barcode", "book__title")
    inlines = [LoanInline]

    def get_readonly_fields(self, request, obj=None):
        # A copy that has been lent keeps its book: moving it would rewrite the history of those loans.
        if obj is not None and obj.loans.exists():
            return ("book",)
        return ()


class LoanStateFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "state"

    def lookups(self, request, model_admin):
        return [
            ("pending", "Awaiting pickup (hold)"),
            ("on_loan", "On loan"),
            ("overdue", "Overdue"),
            ("returned", "Returned"),
            ("unclaimed", "Hold lapsed or cancelled"),
        ]

    def queryset(self, request, queryset):
        value = self.value()
        if value == "pending":
            return queryset.pending()
        if value == "on_loan":
            return queryset.on_loan()
        if value == "overdue":
            return queryset.overdue()
        if value == "returned":
            return queryset.filter(return_date__isnull=False, picked_up_at__isnull=False)
        if value == "unclaimed":
            return queryset.filter(return_date__isnull=False, picked_up_at__isnull=True)
        return queryset


class LoanAdminForm(forms.ModelForm):
    """Form for loans entered by hand at the desk (existing loans have no copy field to tamper with)."""

    class Meta:
        model = Loan
        fields = "__all__"

    def clean(self):
        data = super().clean()
        member = data.get("member")
        member_id = member.pk if member else None
        phone = data.get("borrower_phone", "")
        if phone:
            try:
                phone = data["borrower_phone"] = normalize_phone(phone)
            except ValidationError as error:
                self.add_error("borrower_phone", error)
                return data
        adding = self.instance._state.adding
        if (
            not member_id
            and not phone
            and (adding or "member" in self.changed_data or "borrower_phone" in self.changed_data)
        ):
            self.add_error("borrower_phone", "Choose a member or enter a guest phone number.")
            return data
        try:
            if adding and data.get("copy"):
                data["copy"] = circulation.prepare_desk_loan(data["copy"], member_id, phone)
            elif (
                not adding
                and not self.instance.is_closed
                and {"member", "borrower_phone"}.intersection(self.changed_data)
            ):
                book_id = self.instance.copy.book_id
                circulation.lock_title(book_id)
                circulation.check_borrower(member_id, phone, book_id, exclude=self.instance.pk)
        except circulation.CirculationError as error:
            raise ValidationError(str(error)) from error
        return data


@admin.register(Loan)
class LoanAdmin(admin.ModelAdmin):
    """Staff handovers and corrections. State transitions go through Loan methods."""

    form = LoanAdminForm
    list_display = (
        "transaction_code",
        "copy",
        "borrower",
        "status",
        "loan_date",
        "hold_expires_at",
        "due_date",
        "return_date",
        "overdue",
        "fine_amount",
    )
    list_filter = (LoanStateFilter, "loan_date", "due_date")
    search_fields = (
        "member__username",
        "copy__barcode",
        "transaction_code",
        "borrower_phone",
        "borrow_token",
    )
    fieldsets = (
        (
            "Copy and borrower",
            {"fields": ("copy", "member", "borrower_first_name", "borrower_last_name", "borrower_phone")},
        ),
        (
            "Life cycle - changed by the actions on the Loans list, not by hand",
            {
                "fields": (
                    "transaction_code",
                    "borrow_token",
                    "loan_date",
                    "hold_expires_at",
                    "picked_up_at",
                    "due_date",
                    "return_date",
                    "fine_amount",
                    "compensation_amount",
                ),
            },
        ),
    )
    ALWAYS_READONLY = ("borrow_token", "loan_date", "hold_expires_at", "picked_up_at", "return_date", "compensation_amount")
    actions = ["confirm_pickup", "cancel_hold", "mark_as_returned"]
    list_select_related = ("copy__book", "member")

    def get_readonly_fields(self, request, obj=None):
        readonly = list(self.ALWAYS_READONLY)
        if obj is None:  # entered at the desk: the code is generated and there is no fine yet
            return readonly + ["transaction_code", "fine_amount"]
        readonly += ["copy", "transaction_code"]
        if obj.state != Loan.ON_LOAN:
            readonly.append(
                "due_date"
            )  # a hold's date is provisional; a closed loan's date backs its fine
        if obj.state != Loan.RETURNED:
            readonly.append("fine_amount")  # computed when the book comes back
        if obj.has_protected_history:
            readonly += ["member", "borrower_first_name", "borrower_last_name", "borrower_phone", "fine_amount"]
        return readonly

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("due_date", timezone.localdate() + timedelta(days=settings.LOAN_PERIOD_DAYS))
        return initial

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if (
            db_field.name == "copy"
        ):  # only reaches the add form: the copy of an existing loan is read-only
            kwargs["queryset"] = (
                BookCopy.objects.filter(status="available")
                .select_related("book")
                .order_by("book__title", "barcode")
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.return_date is None:
            return False
        return super().has_delete_permission(request, obj)

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def changelist_view(self, request, extra_context=None):
        Loan.objects.release_expired_holds()  # lapsed holds show up as lapsed and free their copies
        return super().changelist_view(request, extra_context)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.picked_up_at = timezone.now()
            obj.transaction_code = Loan.new_transaction_code()
        super().save_model(request, obj, form, change)
        if not change:
            BookCopy.objects.filter(pk=obj.copy_id).update(status="borrowed")
            LoanEvent.record(obj, LoanEvent.WALK_IN, actor=request.user)

    @admin.display(description="Borrower")
    def borrower(self, obj):
        if obj.member:
            return obj.member.get_full_name() or obj.member.username
        return f"{obj.borrower_first_name} {obj.borrower_last_name}".strip() or "Guest"

    @admin.display(description="Status")
    def status(self, obj):
        return obj.state_label

    @admin.display(boolean=True, description="Overdue")
    def overdue(self, obj):
        return obj.is_overdue()

    def _report(self, request, done, skipped, past_tense, why_skipped):
        if done:
            self.message_user(request, f"{done} {past_tense}.", messages.SUCCESS)
        if skipped:
            self.message_user(request, f"{skipped} skipped: {why_skipped}.", messages.WARNING)

    @admin.action(
        permissions=["change"],
        description="Confirm pickup - the borrower is at the desk, hand the book over (starts the loan period)",
    )
    def confirm_pickup(self, request, queryset):
        done = 0
        for loan in queryset:
            try:
                done += int(loan.confirm_pickup(actor=request.user))
            except circulation.CirculationError as error:
                self.message_user(request, str(error), messages.WARNING)
        self._report(
            request,
            done,
            queryset.count() - done,
            "pickup(s) confirmed",
            "not a live hold (already collected, cancelled or expired, or the copy was withdrawn)",
        )

    @admin.action(permissions=["change"], description="Cancel hold (puts the copy back on the shelf)")
    def cancel_hold(self, request, queryset):
        done = sum(1 for loan in queryset if loan.release_hold(reason="cancelled", actor=request.user))
        self._report(request, done, queryset.count() - done, "hold(s) cancelled", "not awaiting pickup")

    @admin.action(
        permissions=["change"],
        description="Mark selected loans as returned (frees copy, calculates fine)",
    )
    def mark_as_returned(self, request, queryset):
        done = sum(1 for loan in queryset if loan.mark_returned(actor=request.user))
        self._report(
            request,
            done,
            queryset.count() - done,
            "loan(s) returned",
            "not out on loan (a hold that was never collected, or already returned)",
        )


@admin.register(ThrottleEvent)
class ThrottleEventAdmin(admin.ModelAdmin):
    """Read-only view of the rate-limit log. Delete rows to lift a lock-out before it expires."""

    list_display = ("created_at", "scope", "key")
    list_filter = ("scope",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ("created_at", "subject", "email", "status", "handled_by", "reply_link")
    list_filter = ("status", "subject", "created_at")
    search_fields = ("email", "first_name", "last_name", "message")
    list_select_related = ("handled_by",)
    readonly_fields = ("created_at", "first_name", "last_name", "email", "subject", "message", "handled_by", "handled_at", "reply_link")
    actions = ("mark_in_progress", "mark_resolved", "reopen")

    def has_add_permission(self, request):
        return False

    @admin.display(description="Reply")
    def reply_link(self, obj):
        return format_html('<a href="{}">Open email reply</a>', obj.reply_url) if obj and obj.reply_url else "—"

    def save_model(self, request, obj, form, change):
        if {"status", "staff_note"}.intersection(form.changed_data):
            obj.handled_by = request.user
            obj.handled_at = timezone.now() if obj.status == "resolved" else None
        super().save_model(request, obj, form, change)

    def _set_status(self, request, queryset, status):
        count = queryset.update(status=status, handled_by=request.user, handled_at=timezone.now() if status == "resolved" else None)
        self.message_user(request, f"Updated {count} message(s).", messages.SUCCESS)

    @admin.action(permissions=["change"], description="Start handling selected messages")
    def mark_in_progress(self, request, queryset):
        self._set_status(request, queryset, "in_progress")

    @admin.action(permissions=["change"], description="Mark selected messages resolved")
    def mark_resolved(self, request, queryset):
        self._set_status(request, queryset, "resolved")

    @admin.action(permissions=["change"], description="Reopen selected messages")
    def reopen(self, request, queryset):
        self._set_status(request, queryset, "open")


admin.site.site_header = "Folio · Circulation desk"
admin.site.site_title = "Folio"
admin.site.index_title = "Library administration"


@admin.register(ReaderProfile)
class ReaderProfileAdmin(admin.ModelAdmin):
    list_display = ("card_number", "member", "status", "phone", "membership_expires_on", "verified_at")
    list_filter = ("status", "verified_at")
    search_fields = ("card_number", "phone", "member__email", "member__first_name", "member__last_name")
    readonly_fields = ("card_number", "created_at", "updated_at")
    list_select_related = ("member",)

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields + (("member",) if obj else ())


class RecordedEntryAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FineSettlement)
class FineSettlementAdmin(RecordedEntryAdmin):
    list_display = ("created_at", "loan", "kind", "amount", "actor", "reference")
    list_filter = ("kind", "created_at")
    list_select_related = ("loan__copy__book", "loan__member", "actor")
    search_fields = ("loan__transaction_code", "reference", "loan__member__email")


@admin.register(CopyIncident)
class CopyIncidentAdmin(RecordedEntryAdmin):
    list_display = ("created_at", "copy", "action", "compensation_amount", "actor")
    list_filter = ("action", "created_at")
    list_select_related = ("copy__book", "actor")
    search_fields = ("copy__barcode", "copy__book__title", "reason")


@admin.register(EmailDelivery)
class EmailDeliveryAdmin(RecordedEntryAdmin):
    list_display = ("created_at", "event", "status", "attempts", "next_attempt_at", "sent_at")
    list_filter = ("status", "event")
    search_fields = ("recipient", "dedupe_key")


@admin.register(JobRun)
class JobRunAdmin(RecordedEntryAdmin):
    list_display = ("name", "started_at", "finished_at", "success")
    list_filter = ("name", "success")


from . import site_admin as site_admin
from . import discovery_admin as discovery_admin
