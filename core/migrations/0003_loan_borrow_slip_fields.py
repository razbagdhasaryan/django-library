# Borrow slip URL token, guest borrower fields, nullable member

import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def populate_borrow_tokens(apps, schema_editor):
    Loan = apps.get_model("core", "Loan")
    for row in Loan.objects.filter(borrow_token__isnull=True):
        row.borrow_token = uuid.uuid4()
        row.save(update_fields=["borrow_token"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_bookcopy_available_stock_loan_transaction_code_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="loan",
            name="borrow_token",
            field=models.UUIDField(editable=False, null=True, unique=False),
        ),
        migrations.RunPython(populate_borrow_tokens, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="loan",
            name="borrow_token",
            field=models.UUIDField(
                default=uuid.uuid4, editable=False, unique=True
            ),
        ),
        migrations.AddField(
            model_name="loan",
            name="borrower_first_name",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.AddField(
            model_name="loan",
            name="borrower_last_name",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.AddField(
            model_name="loan",
            name="borrower_phone",
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AlterField(
            model_name="loan",
            name="member",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="loans",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
