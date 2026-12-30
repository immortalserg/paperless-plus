"""Keep translations in sync with the document they were made from."""

from django.db import transaction
from django.db.models.signals import m2m_changed
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from django_softdelete.signals import post_restore
from django_softdelete.signals import post_soft_delete

from documents.models import Document


def sync_translations(document: Document) -> None:
    """
    Copy the metadata of the original to its translations. Changes made to a
    translation are reverted, because its file is stored with the original.
    """
    original_id = document.translation_of_id or document.pk
    # Those in the trash catch up when they are restored
    translations = list(Document.objects.filter(translation_of_id=original_id))
    if not translations:
        return
    from paperless_plus.translation.documents import mirrored_values

    # The instance of the signal may be older than the database
    original = Document.global_objects.get(pk=original_id)
    tags = set(original.tags.values_list("pk", flat=True))
    for translation in translations:
        values = mirrored_values(original, translation.translation_language)
        changed = {
            name: value
            for name, value in values.items()
            if getattr(translation, name) != value
        }
        if changed:
            # Not save(), which would start this again. The files follow with
            # those of the original.
            Document.global_objects.filter(pk=translation.pk).update(
                **changed,
                modified=timezone.now(),
            )
        if set(translation.tags.values_list("pk", flat=True)) != tags:
            translation.tags.set(tags)
            changed["tags"] = tags
        if changed:
            _index_after_commit(translation.pk)


def _index_after_commit(pk: int) -> None:
    def update() -> None:
        from documents.caching import clear_document_caches
        from documents.search import get_backend

        clear_document_caches(pk)
        document = Document.objects.filter(pk=pk).first()
        if document is None:
            get_backend().remove(pk)
        else:
            get_backend().add_or_update(document)

    transaction.on_commit(update, robust=True)


@receiver(post_save, sender=Document)
def document_saved(sender, instance, *, raw=False, **kwargs) -> None:
    if not raw and instance.root_document_id is None:
        sync_translations(instance)


@receiver(m2m_changed, sender=Document.tags.through)
def document_tags_changed(sender, instance, action, *, reverse, **kwargs) -> None:
    if action not in {"post_add", "post_remove", "post_clear"}:
        return
    if not reverse:
        sync_translations(instance)
        return
    # tag.documents.add(...): the instance is the tag
    documents = Document.global_objects.filter(translations__isnull=False)
    if kwargs.get("pk_set") is not None:
        documents = documents.filter(pk__in=kwargs["pk_set"])
    for document in documents.distinct():
        sync_translations(document)


@receiver([post_soft_delete, post_restore], sender=Document)
def translation_trashed_or_restored(sender, instance, **kwargs) -> None:
    # Trashed and restored together with the original, which the caller indexes
    if instance.translation_of_id is not None:
        sync_translations(instance)
        _index_after_commit(instance.pk)
