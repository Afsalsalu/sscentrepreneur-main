from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ("exam", "0022_mainexamprogress_phase2"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MainExamExemption",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "tec_number",
                    models.CharField(blank=True, db_index=True, max_length=255),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[("approved", "Approved")],
                        default="approved",
                        max_length=24,
                    ),
                ),
                ("details_verified", models.BooleanField(default=False)),
                ("eligibility_confirmed", models.BooleanField(default=False)),
                ("approved_by_name", models.CharField(max_length=255)),
                ("exemption_reason", models.TextField()),
                (
                    "approved_at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, editable=False
                    ),
                ),
                (
                    "centre_account_status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("ready", "Ready"),
                            ("failed", "Failed"),
                        ],
                        default="pending",
                        max_length=24,
                    ),
                ),
                (
                    "centre_account_id",
                    models.PositiveBigIntegerField(blank=True, null=True),
                ),
                ("centre_account_message", models.TextField(blank=True, default="")),
                (
                    "sync_status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("succeeded", "Succeeded"),
                            ("failed", "Failed"),
                            ("ambiguous", "Needs reconciliation"),
                            ("rejected", "Rejected"),
                        ],
                        default="pending",
                        max_length=24,
                    ),
                ),
                ("sync_message", models.TextField(blank=True, default="")),
                ("sync_attempted_at", models.DateTimeField(blank=True, null=True)),
                (
                    "email_status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("sending", "Sending"),
                            ("sent", "Email sent"),
                            ("failed", "Failed"),
                            ("ambiguous", "Needs reconciliation"),
                        ],
                        default="pending",
                        max_length=24,
                    ),
                ),
                ("email_message", models.TextField(blank=True, default="")),
                ("email_sent_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "candidate",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="main_exam_exemption",
                        to="exam.temporaryuser",
                    ),
                ),
                (
                    "submitted_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="submitted_main_exam_exemptions",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ("-approved_at", "-id")},
        ),
    ]
