import django.db.models.deletion
from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0032_workflowaction_extract_metadata"),
    ]

    operations = [
        migrations.AddField(
            model_name="storagepath",
            name="parent",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="children",
                to="documents.storagepath",
                verbose_name="Parent",
            ),
        ),
    ]
