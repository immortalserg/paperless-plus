"""Keep the filesystem tag view current when PAPERLESS_PLUS_TAG_VIEW enables it."""

import logging
import os

from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import m2m_changed
from django.db.models.signals import post_delete
from django.db.models.signals import post_save
from django.dispatch import receiver

from documents.models import Correspondent
from documents.models import Document
from documents.models import Tag

logger = logging.getLogger("paperless.tag_view")

PENDING_KEY = "paperless-plus-tag-view-pending"
# Collect the changes of a bulk edit or import in one run
DELAY_SECONDS = 5
# Allows a new request if the queued task got lost
PENDING_TIMEOUT_SECONDS = 300


def tag_view_mode() -> str:
    return os.getenv("PAPERLESS_PLUS_TAG_VIEW", "disabled").strip().lower()


def tag_view_policy() -> str:
    return (
        os.getenv("PAPERLESS_PLUS_TAG_VIEW_POLICY", "deepest_assigned").strip().lower()
    )


def request_tag_view_refresh() -> None:
    """Queue a refresh after commit, unless one is already waiting."""
    if tag_view_mode() == "disabled":
        return
    transaction.on_commit(_enqueue, robust=True)


def _enqueue() -> None:
    from documents.tasks import refresh_tag_view

    if not cache.add(PENDING_KEY, 1, PENDING_TIMEOUT_SECONDS):
        return
    try:
        refresh_tag_view.apply_async(countdown=DELAY_SECONDS)
    except Exception:
        # Never fail the user's change because of the view. The schedule catches up.
        cache.delete(PENDING_KEY)
        logger.exception("Could not queue a tag view refresh")


@receiver([post_save, post_delete], sender=Tag)
@receiver([post_save, post_delete], sender=Document)
@receiver([post_save, post_delete], sender=Correspondent)
@receiver(m2m_changed, sender=Document.tags.through)
def tag_view_source_changed(sender, **kwargs) -> None:
    if not kwargs.get("raw"):
        request_tag_view_refresh()
