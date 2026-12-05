import uuid

from django.db import migrations, models


def populate_attempt_ids(apps, schema_editor):
    MainExamProgress = apps.get_model("exam", "MainExamProgress")
    for progress in MainExamProgress.objects.filter(attempt_id__isnull=True).iterator():
        progress.attempt_id = uuid.uuid4()
        progress.save(update_fields=["attempt_id"])


class Migration(migrations.Migration):

    dependencies = [
        ("exam", "0021_alter_temporaryuser_email"),
    ]

    operations = [
        migrations.AlterField(
            model_name="mainexamprogress",
            name="status",
            field=models.CharField(
                choices=[
                    ("Not Attempted", "Not Attempted"),
                    ("In Progress", "In Progress"),
                    ("Passed", "Passed"),
                    ("Failed Attempt 1", "Failed Attempt 1"),
                    ("Failed Attempt 2", "Failed Attempt 2"),
                    ("Failed Attempt 3", "Failed Attempt 3"),
                ],
                default="Not Attempted",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="assigned_question_ids",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="attempt_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="closed_reason",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="deadline_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="is_active",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="warning_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="warning_event_keys",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="mainexamprogress",
            name="warning_reasons",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(
            code=populate_attempt_ids,
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="mainexamprogress",
            name="attempt_id",
            field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True),
        ),
    ]
