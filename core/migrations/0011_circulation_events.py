from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0010_catalogue_collation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="LoanEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(choices=[("reserved", "Reservation created"), ("allocated", "Waiting list allocated"), ("pickup", "Pickup confirmed"), ("returned", "Return recorded"), ("cancelled", "Reservation cancelled"), ("expired", "Reservation expired"), ("renewed", "Loan renewed"), ("walk_in", "Walk-in checkout")], max_length=16)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("due_date", models.DateField()),
                ("fine_amount", models.DecimalField(decimal_places=2, max_digits=6)),
                ("actor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
                ("loan", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="events", to="core.loan")),
            ],
            options={"ordering": ["-created_at", "-pk"], "indexes": [models.Index(fields=["-created_at", "-id"], name="loan_event_recent_idx")]},
        ),
        migrations.AddIndex(model_name="bookcopy", index=models.Index(fields=["book", "status"], name="copy_book_status_idx")),
        migrations.AddIndex(model_name="loan", index=models.Index(fields=["member", "return_date"], name="loan_member_closed_idx")),
        migrations.AddIndex(model_name="loan", index=models.Index(fields=["due_date"], condition=models.Q(return_date__isnull=True, picked_up_at__isnull=False), name="loan_open_due_idx")),
        migrations.AddIndex(model_name="loan", index=models.Index(fields=["hold_expires_at"], condition=models.Q(return_date__isnull=True, picked_up_at__isnull=True), name="loan_open_hold_idx")),
    ]
