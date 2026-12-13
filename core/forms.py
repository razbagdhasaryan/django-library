import re
from decimal import Decimal

from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.models import User
from django.utils.translation import gettext_lazy as _

from .models import PHONE_VALIDATOR, ContactMessage, CopyIncident, FineSettlement, ReaderProfile

REQUIRED_MESSAGE = _("Please complete all required fields.")


class RegistrationForm(forms.Form):
    """Sign-up form. The e-mail address doubles as the username."""

    first_name = forms.CharField(
        label=_("First name"),
        max_length=150,
        widget=forms.TextInput(attrs={"autocomplete": "given-name"}),
        error_messages={"required": REQUIRED_MESSAGE},
    )
    last_name = forms.CharField(
        label=_("Last name"),
        max_length=150,
        widget=forms.TextInput(attrs={"autocomplete": "family-name"}),
        error_messages={"required": REQUIRED_MESSAGE},
    )
    # 150 is the length limit of User.username, which receives this value.
    email = forms.EmailField(
        label=_("Email address"),
        max_length=150,
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        error_messages={"required": REQUIRED_MESSAGE},
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        error_messages={"required": REQUIRED_MESSAGE},
    )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if (
            User.objects.filter(username__iexact=email).exists()
            or User.objects.filter(email__iexact=email).exists()
        ):
            raise forms.ValidationError(_("An account with this email already exists."))
        return email

    def clean(self):
        cleaned = super().clean()
        password = cleaned.get("password")
        if password:
            # Validate against an unsaved user so "password too similar to your name/e-mail" applies.
            candidate = User(
                username=cleaned.get("email", ""),
                email=cleaned.get("email", ""),
                first_name=cleaned.get("first_name", ""),
                last_name=cleaned.get("last_name", ""),
            )
            try:
                password_validation.validate_password(password, candidate)
            except forms.ValidationError as exc:
                self.add_error("password", exc)
        return cleaned

    def save(self):
        data = self.cleaned_data
        user = User.objects.create_user(
            username=data["email"],
            email=data["email"],
            password=data["password"],
            first_name=data["first_name"],
            last_name=data["last_name"],
        )
        ReaderProfile.objects.create(member=user)
        return user

    def error_list(self):
        """Every message once, in field order - the sign-up template shows them as one alert."""
        for name in self.errors:
            if name in self.fields:
                self.fields[name].widget.attrs["aria-describedby"] = "registrationErrors"
        return list(dict.fromkeys(msg for errors in self.errors.values() for msg in errors))


def normalize_phone(value):
    phone = re.sub(r"[\s()-]", "", value)
    if not re.fullmatch(r"\+?[0-9]{7,15}", phone):
        raise forms.ValidationError(_("Enter a phone number with 7 to 15 digits."))
    return phone


class BorrowForm(forms.Form):
    book_id = forms.IntegerField(min_value=1)
    first_name = forms.CharField(
        max_length=150, widget=forms.TextInput(attrs={"autocomplete": "given-name"})
    )
    last_name = forms.CharField(
        max_length=150, widget=forms.TextInput(attrs={"autocomplete": "family-name"})
    )
    phone = forms.CharField(
        max_length=40,
        validators=[PHONE_VALIDATOR],
        widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}),
    )

    def clean_phone(self):
        return normalize_phone(self.cleaned_data["phone"])


class ContactMessageForm(forms.ModelForm):
    # Honeypot: hidden from people, filled in by naive bots.
    website = forms.CharField(required=False)
    message = forms.CharField(max_length=4000, widget=forms.Textarea, label=_("Message"))

    class Meta:
        model = ContactMessage
        fields = ["first_name", "last_name", "email", "subject", "message"]
        labels = {"first_name": _("First name"), "last_name": _("Last name"), "email": _("Email address"), "subject": _("Subject")}
        widgets = {"email": forms.EmailInput(attrs={"autocomplete": "email"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        subject = self.fields["subject"]
        subject.choices = [(value, _(label) if value else label) for value, label in subject.choices]

    def clean_website(self):
        if self.cleaned_data.get("website"):
            raise forms.ValidationError("Spam detected.")
        return ""


class AccountDetailsForm(forms.Form):
    first_name = forms.CharField(
        max_length=150, label=_("First name"), widget=forms.TextInput(attrs={"autocomplete": "given-name"})
    )
    last_name = forms.CharField(
        max_length=150, label=_("Last name"), widget=forms.TextInput(attrs={"autocomplete": "family-name"})
    )
    phone = forms.CharField(required=False, max_length=40, label=_("Phone"), widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}))
    current_password = forms.CharField(required=False, strip=False, label=_("Current password"), widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    new_password = forms.CharField(required=False, strip=False, label=_("New password"), widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    confirm_password = forms.CharField(required=False, strip=False, label=_("Confirm password"), widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_phone(self):
        value = self.cleaned_data.get("phone", "")
        return normalize_phone(value) if value else ""

    def clean(self):
        data = super().clean()
        new, confirm, current = (
            data.get(k) for k in ("new_password", "confirm_password", "current_password")
        )
        if new or confirm:
            if not current or not self.user.check_password(current):
                self.add_error("current_password", _("Your current password is incorrect."))
            elif new != confirm:
                self.add_error("confirm_password", _("The new passwords do not match."))
            else:
                try:
                    password_validation.validate_password(new, self.user)
                except forms.ValidationError as exc:
                    self.add_error("new_password", exc)
        return data


class ReaderProfileForm(forms.ModelForm):
    verified = forms.BooleanField(required=False, label=_("Identity checked at the desk"))

    class Meta:
        model = ReaderProfile
        fields = ["phone", "status", "membership_expires_on", "verified", "staff_note"]
        labels = {"phone": _("Phone"), "status": _("Status"), "membership_expires_on": _("Membership expires on"), "staff_note": _("Staff note")}
        widgets = {
            "phone": forms.TextInput(attrs={"type": "tel"}),
            "membership_expires_on": forms.DateInput(attrs={"type": "date"}),
            "staff_note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["verified"] = bool(self.instance.verified_at)

    def clean_phone(self):
        value = self.cleaned_data.get("phone", "")
        return normalize_phone(value) if value else ""


class SettlementForm(forms.Form):
    amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"), label=_("Amount"))
    kind = forms.ChoiceField(choices=FineSettlement.KINDS, label=_("Record as"))
    reference = forms.CharField(max_length=100, required=False, label=_("Payment reference"))
    note = forms.CharField(max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 2}), label=_("Reason or note"))
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        if data.get("kind") == "waived" and not data.get("note"):
            self.add_error("note", _("Explain why this charge is being waived."))
        return data


class WalkInCheckoutForm(forms.Form):
    copy_code = forms.CharField(max_length=50, label=_("Copy barcode"), widget=forms.TextInput(attrs={"autofocus": True, "placeholder": "FOL-0001-01"}))
    reader = forms.CharField(max_length=150, required=False, label=_("Reader card or email"))
    first_name = forms.CharField(max_length=150, required=False, label=_("Guest first name"))
    last_name = forms.CharField(max_length=150, required=False, label=_("Guest last name"))
    phone = forms.CharField(max_length=40, required=False, label=_("Phone"), widget=forms.TextInput(attrs={"type": "tel"}))

    def clean_phone(self):
        value = self.cleaned_data.get("phone", "")
        return normalize_phone(value) if value else ""

    def clean(self):
        data = super().clean()
        if not data.get("reader"):
            for name in ("first_name", "last_name", "phone"):
                if not data.get(name):
                    self.add_error(name, _("Enter guest details or select a registered reader."))
        return data


class CopyIncidentForm(forms.Form):
    action = forms.ChoiceField(choices=CopyIncident.ACTIONS, label=_("What happened?"))
    reason = forms.CharField(max_length=2000, widget=forms.Textarea(attrs={"rows": 4}), label=_("Reason and resolution"))
    compensation_amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.00"), initial="0.00", label=_("Compensation charge"))
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput)
