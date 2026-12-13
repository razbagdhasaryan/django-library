from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from . import circulation
from .models import BookCopy, FineSettlement, Loan, LoanEvent, ReaderProfile
from .tests import make_book


@override_settings(DEMO_MODE=True, FINE_PER_DAY=Decimal("0.50"), LOAN_PERIOD_DAYS=14, MAX_ACTIVE_LOANS=5, BLOCK_BORROWING_ON_OVERDUE=False, BLOCK_BORROWING_ON_OUTSTANDING=False)
class DemoActivityTests(TestCase):
    def setUp(self):
        self.books = [make_book(f"Demo title {number}", copies=2) for number in range(5)]

    def setup_demo(self, **options):
        output = StringIO()
        call_command("demo_accounts", stdout=output, **options)
        return output.getvalue()

    @override_settings(DEMO_MODE=False)
    def test_production_guard_prevents_all_demo_writes(self):
        with self.assertRaises(CommandError):
            self.setup_demo(with_activity=True)
        self.assertFalse(User.objects.exists())
        self.assertFalse(Loan.objects.exists())

    def test_without_flag_creates_no_circulation_records(self):
        self.setup_demo()
        self.assertEqual(User.objects.count(), 3)
        self.assertFalse(Loan.objects.exists())

    def test_new_demo_has_coherent_states_and_a_settled_historical_charge(self):
        self.books[0].jacket = "fahrenheit-451"
        self.books[0].save(update_fields=["jacket"])
        with patch.dict("os.environ", {}, clear=True):
            output = self.setup_demo(with_activity=True)
        reader = User.objects.get(username="reader@folio.test")
        loans = Loan.objects.filter(member=reader)
        self.assertEqual(loans.count(), 4)
        self.assertEqual(loans.pending().count(), 1)
        self.assertEqual(loans.on_loan().count(), 2)
        self.assertEqual(loans.overdue().count(), 1)
        self.assertFalse(loans.filter(copy__book=self.books[0]).exists())
        history = loans.get(return_date__isnull=False)
        self.assertEqual(history.fine_amount, Decimal("1.00"))
        self.assertEqual(history.outstanding, Decimal("0.00"))
        self.assertEqual(history.settlements.count(), 1)
        self.assertIn("Fictional", history.settlements.get().note)
        self.assertLess(history.loan_date, history.due_date)
        self.assertLess(history.due_date, history.return_date)
        self.assertLess(history.return_date, timezone.localdate())
        self.assertEqual(history.copy.status, "available")
        self.assertEqual(BookCopy.objects.filter(status="reserved").count(), 1)
        self.assertEqual(BookCopy.objects.filter(status="borrowed").count(), 2)
        self.assertTrue(history.events.filter(action=LoanEvent.PAID).exists())
        password_line = next(line for line in output.splitlines() if line.startswith("Password for"))
        generated = password_line.split(": ", 1)[1]
        self.assertGreaterEqual(len(generated), 12)
        self.assertTrue(reader.check_password(generated))

    def test_second_invocation_preserves_passwords_loans_and_receipts(self):
        self.setup_demo(with_activity=True)
        snapshot = list(Loan.objects.order_by("pk").values())
        passwords = list(User.objects.order_by("pk").values_list("password", flat=True))
        profiles = list(ReaderProfile.objects.order_by("pk").values())
        events = LoanEvent.objects.count()
        receipts = FineSettlement.objects.count()
        self.assertIn("existing demo reader", self.setup_demo(with_activity=True))
        self.assertEqual(list(Loan.objects.order_by("pk").values()), snapshot)
        self.assertEqual(list(User.objects.order_by("pk").values_list("password", flat=True)), passwords)
        self.assertEqual(list(ReaderProfile.objects.order_by("pk").values()), profiles)
        self.assertEqual(LoanEvent.objects.count(), events)
        self.assertEqual(FineSettlement.objects.count(), receipts)

    def test_existing_empty_reader_is_not_filled_even_when_password_is_reset(self):
        reader = User.objects.create_user("reader@folio.test", email="reader@folio.test")
        self.setup_demo(with_activity=True, reset_passwords=True)
        self.assertFalse(Loan.objects.filter(member=reader).exists())

    def test_existing_reader_activity_is_preserved(self):
        reader = User.objects.create_user("reader@folio.test", email="reader@folio.test")
        loan = circulation.reserve(self.books[0].pk, reader.pk, "Existing", "Reader", "+37410123456")
        snapshot = list(Loan.objects.values())
        self.setup_demo(with_activity=True)
        self.assertEqual(list(Loan.objects.values()), snapshot)
        self.assertEqual(Loan.objects.get().pk, loan.pk)

    @override_settings(BLOCK_BORROWING_ON_OVERDUE=True)
    def test_strict_overdue_policy_keeps_demo_reader_able_to_borrow(self):
        self.setup_demo(with_activity=True)
        self.assertEqual(Loan.objects.count(), 3)
        self.assertFalse(Loan.objects.overdue().exists())

    @override_settings(FINE_PER_DAY=Decimal("0.00"))
    def test_no_fictional_charge_is_invented_when_fines_are_disabled(self):
        self.setup_demo(with_activity=True)
        self.assertEqual(Loan.objects.filter(return_date__isnull=False).count(), 1)
        self.assertFalse(FineSettlement.objects.exists())
