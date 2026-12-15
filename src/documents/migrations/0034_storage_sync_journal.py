from django.db import migrations
from django.db import models
from django.db.models import deletion


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0033_storagepath_parent"),
    ]

    operations = [
        migrations.CreateModel(
            name="StorageSyncRun",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("task_id", models.CharField(max_length=36, unique=True)),
                ("state", models.CharField(default="PENDING", max_length=16)),
                ("created", models.DateTimeField(auto_now_add=True)),
                ("finished", models.DateTimeField(blank=True, null=True)),
                ("total", models.PositiveIntegerField(default=0)),
                ("processed", models.PositiveIntegerField(default=0)),
                ("skipped", models.PositiveIntegerField(default=0)),
                ("errors", models.PositiveIntegerField(default=0)),
            ],
        ),
        migrations.CreateModel(
            name="StorageSyncEntry",
            fields=[
                (
                    "id",
                    models.AutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("document_id", models.PositiveBigIntegerField()),
                ("before", models.JSONField(default=dict)),
                ("after", models.JSONField(default=dict)),
                ("state", models.CharField(max_length=16)),
                ("created", models.DateTimeField(auto_now_add=True)),
                (
                    "run",
                    models.ForeignKey(
                        on_delete=deletion.CASCADE,
                        related_name="entries",
                        to="documents.storagesyncrun",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("run", "document_id"),
                        name="unique_storage_sync_document",
                    ),
                ],
            },
        ),
    ]
