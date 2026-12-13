import re

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _


def normalize_isbn(value):
    value = re.sub(r"[\s-]", "", str(value)).upper()
    if not value:
        return ""
    if len(value) == 10 and re.fullmatch(r"\d{9}[\dX]", value):
        digits = [int(c) if c != "X" else 10 for c in value]
        valid = sum((10 - index) * digit for index, digit in enumerate(digits)) % 11 == 0
    elif len(value) == 13 and value.isdigit() and value[:3] in {"978", "979"}:
        valid = sum(int(c) * (1 if index % 2 == 0 else 3) for index, c in enumerate(value)) % 10 == 0
    else:
        valid = False
    if not valid:
        raise ValidationError(_("Enter a valid ISBN-10 or ISBN-13, including its check digit."))
    if len(value) == 10:
        prefix = "978" + value[:9]
        check = (-sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(prefix))) % 10
        return prefix + str(check)
    return value

