import logging
import os
from io import StringIO

from django.db import transaction
from django.db.models.signals import post_delete
from django.db.models.signals import post_save
from django.dispatch import receiver

from documents.models import StoragePath
from documents.models import Tag

logger = logging.getLogger(__name__)


def refresh_consume_tree():
    from django.core.management import call_command

    if not any(
        os.getenv(flag, "false").lower() in {"1", "true", "yes"}
        for flag in (
            "PAPERLESS_PLUS_CONSUME_STORAGE_PATHS",
            "PAPERLESS_PLUS_CONSUME_TAG_PATHS",
        )
    ):
        return

    try:
        call_command(
            "document_consume_tree",
            apply=True,
            enabled_only=True,
            stdout=StringIO(),
            stderr=StringIO(),
        )
    except Exception:
        logger.exception("Could not refresh consumption directory tree.")


@receiver(post_save, sender=StoragePath)
@receiver(post_delete, sender=StoragePath)
def storage_path_changed(sender, instance, **kwargs):
    if kwargs.get("raw"):
        return
    if os.getenv("PAPERLESS_PLUS_CONSUME_STORAGE_PATHS", "false").lower() not in {
        "1",
        "true",
        "yes",
    }:
        return
    transaction.on_commit(refresh_consume_tree, using=kwargs.get("using"))


@receiver(post_save, sender=Tag)
@receiver(post_delete, sender=Tag)
def tag_changed(sender, instance, **kwargs):
    if kwargs.get("raw"):
        return
    if os.getenv("PAPERLESS_PLUS_CONSUME_TAG_PATHS", "false").lower() not in {
        "1",
        "true",
        "yes",
    }:
        return
    transaction.on_commit(refresh_consume_tree, using=kwargs.get("using"))
