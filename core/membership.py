from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import FineSettlement, HolderLock, Loan, ReaderProfile
from .throttle import make_key


class MembershipError(Exception):
    pass


def profile_for(member):
    member_id = member.pk if hasattr(member, "pk") else member
    return ReaderProfile.objects.get_or_create(member_id=member_id)[0]


def balances_for(loans):
    loans = list(loans)
    assessed = accruing = paid = waived = Decimal("0.00")
    for loan in loans:
        if loan.is_closed:
            assessed += loan.fine_amount + loan.compensation_amount
        else:
            accruing += loan.calculate_fine() + loan.compensation_amount
        for entry in loan.settlements.all():
            if entry.kind == "paid":
                paid += entry.amount
            else:
                waived += entry.amount
    return {
        "assessed": assessed, "accruing": accruing, "paid": paid, "waived": waived,
        "outstanding": max(Decimal("0.00"), assessed - paid - waived),
        "total_due": max(Decimal("0.00"), assessed + accruing - paid - waived),
    }


def member_balances(member_id):
    assessed = Loan.objects.filter(member_id=member_id, return_date__isnull=False).aggregate(
        fines=Sum("fine_amount"), compensation=Sum("compensation_amount")
    )
    settlements = FineSettlement.objects.filter(loan__member_id=member_id).aggregate(
        paid=Sum("amount", filter=Q(kind="paid")), waived=Sum("amount", filter=Q(kind="waived"))
    )
    amount = (assessed["fines"] or Decimal(0)) + (assessed["compensation"] or Decimal(0))
    paid, waived = settlements["paid"] or Decimal(0), settlements["waived"] or Decimal(0)
    accruing = sum(
        (loan.calculate_fine() + loan.compensation_amount for loan in Loan.objects.filter(member_id=member_id).active()),
        Decimal(0),
    )
    return {
        "assessed": amount, "paid": paid, "waived": waived, "accruing": accruing,
        "outstanding": max(Decimal(0), amount - paid - waived),
        "total_due": max(Decimal(0), amount + accruing - paid - waived),
    }


def check_membership(member_id):
    if not User.objects.filter(pk=member_id, is_active=True).exists():
        raise MembershipError(_("This reader account is inactive. Please contact the library."))
    profile = profile_for(member_id)
    if profile.status != "active":
        raise MembershipError(_("Borrowing is suspended for this reader. Please contact the library."))
    if profile.is_expired:
        raise MembershipError(_("This membership has expired. Please renew it at the circulation desk."))
    if getattr(settings, "REQUIRE_VERIFIED_MEMBERSHIP", False) and not profile.is_verified:
        raise MembershipError(_("Please bring your ID to the desk to activate borrowing."))
    if getattr(settings, "BLOCK_BORROWING_ON_OVERDUE", False) and Loan.objects.filter(member_id=member_id).overdue().exists():
        raise MembershipError(_("Return your overdue books before borrowing another title."))
    if getattr(settings, "BLOCK_BORROWING_ON_OUTSTANDING", False):
        limit = Decimal(str(getattr(settings, "MAX_OUTSTANDING_BALANCE", "0")))
        if member_balances(member_id)["outstanding"] > limit:
            raise MembershipError(_("Please settle the outstanding charges at the circulation desk."))
    return profile


@transaction.atomic
def update_profile(member_id, data):
    HolderLock.acquire(make_key("holder", f"user:{member_id}"))
    profile_for(member_id)
    profile = ReaderProfile.objects.select_for_update().get(member_id=member_id)
    for name in ("phone", "status", "membership_expires_on", "staff_note"):
        setattr(profile, name, data[name])
    profile.verified_at = (profile.verified_at or timezone.now()) if data.get("verified") else None
    profile.full_clean()
    profile.save()
    return profile
