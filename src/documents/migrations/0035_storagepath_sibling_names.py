from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0034_storage_sync_journal"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="storagepath",
            name="documents_storagepath_unique_name_owner",
        ),
        migrations.RemoveConstraint(
            model_name="storagepath",
            name="documents_storagepath_name_uniq",
        ),
        migrations.AddConstraint(
            model_name="storagepath",
            constraint=models.UniqueConstraint(
                fields=("name", "owner", "parent"),
                name="documents_storagepath_unique_name_owner_parent",
            ),
        ),
        migrations.AddConstraint(
            model_name="storagepath",
            constraint=models.UniqueConstraint(
                condition=models.Q(("parent__isnull", True)),
                fields=("name", "owner"),
                name="documents_storagepath_unique_root_name_owner",
            ),
        ),
        migrations.AddConstraint(
            model_name="storagepath",
            constraint=models.UniqueConstraint(
                condition=models.Q(("owner__isnull", True)),
                fields=("name", "parent"),
                name="documents_storagepath_unique_global_name_parent",
            ),
        ),
        migrations.AddConstraint(
            model_name="storagepath",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("owner__isnull", True),
                    ("parent__isnull", True),
                ),
                fields=("name",),
                name="documents_storagepath_unique_global_root_name",
            ),
        ),
    ]
