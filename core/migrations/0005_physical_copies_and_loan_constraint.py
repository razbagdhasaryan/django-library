from django.core.validators import RegexValidator
from django.db import migrations, models


def stock_to_physical_copies(apps, schema_editor):
    """Old model: one BookCopy row with `available_stock` units. New model: one row per physical copy.

    Every unit becomes its own BookCopy (barcode suffixed -2, -3 ...), and extra open loans on the
    same copy are moved onto their own copy so the one-open-loan-per-copy rule holds.
    """
    BookCopy = apps.get_model("core", "BookCopy")
    Loan = apps.get_model("core", "Loan")

    def clone(src, status):
        n = 2
        while True:
            barcode = f"{src.barcode[:44]}-{n}"
            if not BookCopy.objects.filter(barcode=barcode).exists():
                break
            n += 1
        return BookCopy.objects.create(
            book_id=src.book_id, barcode=barcode, status=status, location=src.location,
        )

    for copy in list(BookCopy.objects.all()):
        open_loans = list(Loan.objects.filter(copy=copy, return_date__isnull=True).order_by("pk"))
        for loan in open_loans[1:]:
            loan.copy = clone(copy, "borrowed")
            loan.save(update_fields=["copy"])

        if open_loans:
            if copy.status == "available":
                copy.status = "borrowed"
                copy.save(update_fields=["status"])
            spare = max(copy.available_stock, 0)
        else:
            spare = max(copy.available_stock - 1, 0) if copy.status == "available" else 0
        for _ in range(spare):
            clone(copy, "available")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0004_contactmessage"),
    ]

    operations = [
        migrations.RunPython(stock_to_physical_copies, migrations.RunPython.noop),
        migrations.RemoveField(model_name="bookcopy", name="available_stock"),
        migrations.AlterField(
            model_name="loan",
            name="borrower_phone",
            field=models.CharField(
                blank=True, max_length=40,
                validators=[RegexValidator(
                    regex=r"^\+?[0-9][0-9\s\-()]{5,18}[0-9]$",
                    message="Enter a valid phone number (digits, spaces, dashes, optional leading +).",
                )],
            ),
        ),
        migrations.AddConstraint(
            model_name="loan",
            constraint=models.UniqueConstraint(
                condition=models.Q(("return_date__isnull", True)),
                fields=("copy",),
                name="one_active_loan_per_copy",
            ),
        ),
    ]
