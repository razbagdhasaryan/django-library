from django.core.validators import RegexValidator
from django.db import transaction
from django.utils.translation import gettext_lazy as _

PHONE_VALIDATOR = RegexValidator(
    regex=r"^\+?[0-9][0-9\s\-()]{5,18}[0-9]$",
    message=_("Enter a valid phone number (digits, spaces, dashes, optional leading +)."),
)


def _locked(queryset):
    """Lock the matching rows when inside a transaction (the admin wraps every save in one)."""
    return queryset.select_for_update() if transaction.get_connection().in_atomic_block else queryset
