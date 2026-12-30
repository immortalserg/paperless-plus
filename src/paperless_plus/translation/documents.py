"""
Translations as separate documents, linked to their original.

The original is authoritative for everything except the file and its text:
title, dates, tags, storage path, owner and permissions are copied from it and
kept in sync by documents.signals.translations.
"""

import logging
import os
import re
import shutil
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from documents.file_handling import create_source_path_directory
from documents.file_handling import generate_unique_filename
from documents.file_handling import validate_path_in_root
from documents.file_moves import defer_file_moves
from documents.media_lock import media_lock
from documents.models import Document
from documents.models import PaperlessTask
from documents.utils import compute_checksum
from documents.versioning import latest_version
from paperless_plus.translation import TranslationError
from paperless_plus.translation.provider import LANGUAGE
from paperless_plus.translation.provider import LibreTranslate
from paperless_plus.translation.render import translate_pdf

logger = logging.getLogger("paperless.translation")

MIRRORED_FIELDS = (
    "correspondent_id",
    "document_type_id",
    "storage_path_id",
    "owner_id",
    "created",
)
TITLE_LENGTH = Document._meta.get_field("title").max_length
# Longer than a worker may run. An older unfinished task was lost
LOST_AFTER = timedelta(hours=2)


def is_enabled() -> bool:
    return bool(os.getenv("PAPERLESS_PLUS_TRANSLATE_URL", "").strip())


def target_languages() -> list[str]:
    configured = os.getenv("PAPERLESS_PLUS_TRANSLATE_LANGUAGES", "ru,en,fr,de")
    return [
        language
        for language in dict.fromkeys(re.split(r"[\s,]+", configured.strip()))
        if LANGUAGE.match(language)
    ]


def get_provider() -> LibreTranslate:
    return LibreTranslate(
        os.getenv("PAPERLESS_PLUS_TRANSLATE_URL"),
        os.getenv("PAPERLESS_PLUS_TRANSLATE_API_KEY", ""),
    )


def pdf_of(document: Document) -> Path:
    """The PDF to translate. The archive version of a scan has the text of OCR."""
    if document.has_archive_version:
        path = document.archive_path
    elif document.mime_type == "application/pdf":
        path = document.source_path
    else:
        raise TranslationError("The document has no PDF version.")
    if not path.is_file():
        raise TranslationError("The file of the document is missing.")
    return path


def translated_title(original: Document, language: str) -> str:
    suffix = f"_{language}"
    return f"{original.title[: TITLE_LENGTH - len(suffix)]}{suffix}"


def mirrored_values(original: Document, language: str) -> dict:
    return {
        "title": translated_title(original, language),
        **{name: getattr(original, name) for name in MIRRORED_FIELDS},
    }


def active_tasks(original: Document):
    return PaperlessTask.objects.filter(
        task_type=PaperlessTask.TaskType.TRANSLATE_DOCUMENT,
        input_data__document_id=original.pk,
        status__in=(PaperlessTask.Status.PENDING, PaperlessTask.Status.STARTED),
        date_created__gt=timezone.now() - LOST_AFTER,
    )


def describe(document: Document, original: Document) -> dict:
    """The state of all translations of a document, for clients."""
    checksum = latest_version(original).checksum
    translations = original.translations.order_by("translation_language")
    running = list(active_tasks(original).values_list("input_data", flat=True))
    failed = {}
    for task in PaperlessTask.objects.filter(
        task_type=PaperlessTask.TaskType.TRANSLATE_DOCUMENT,
        input_data__document_id=original.pk,
        status__in=PaperlessTask.COMPLETE_STATUSES,
    ).order_by("date_created"):
        # Only the last attempt for each language counts
        failed[task.input_data.get("language")] = (
            (task.result_data or {}).get("error_message") or "Unknown error"
            if task.status != PaperlessTask.Status.SUCCESS
            else None
        )
    active = sorted({data["language"] for data in running if data.get("language")})
    return {
        "enabled": is_enabled(),
        "languages": target_languages() if is_enabled() else [],
        "original": {"id": original.pk, "title": original.title},
        "language": document.translation_language,
        "translations": [
            {
                "id": translation.pk,
                "title": translation.title,
                "language": translation.translation_language,
                "outdated": translation.translation_source_checksum != checksum,
            }
            for translation in translations
        ],
        "active": active,
        "errors": {
            language: error
            for language, error in failed.items()
            if language and error and language not in active
        },
    }


def _read_text(path: Path) -> tuple[str, int]:
    with pypdfium2.PdfDocument(path) as pdf:
        pages = [page.get_textpage().get_text_bounded() for page in pdf]
    text = "\n\n".join(pages).replace("\r\n", "\n").replace("\x00", "")
    return text.strip(), len(pages)


def translate(document_id: int, language: str) -> tuple[Document, dict]:
    """Translate a document and store the result as its linked document."""
    from documents.parsers import make_thumbnail_from_pdf

    original = Document.objects.filter(pk=document_id).first()
    if original is None:
        raise TranslationError("The document does not exist any more.")
    if original.root_document_id or original.translation_of_id:
        raise TranslationError("Only original documents can be translated.")
    if not LANGUAGE.match(language):
        raise TranslationError(f"Invalid language code: {language}")

    settings.SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=settings.SCRATCH_DIR) as directory:
        source = Path(directory) / "source.pdf"
        translated = Path(directory) / "translated.pdf"
        # The file may be moved during the translation, so work on a copy
        with media_lock():
            current = latest_version(Document.objects.get(pk=original.pk))
            shutil.copyfile(pdf_of(current), source)
        with translated.open("wb") as file:
            report = translate_pdf(source, file, get_provider(), language)
        content, page_count = _read_text(translated)
        thumbnail = make_thumbnail_from_pdf(translated, Path(directory))
        result = _store(
            original.pk,
            language,
            translated,
            thumbnail,
            {
                "content": content,
                "page_count": page_count,
                "checksum": compute_checksum(translated),
                "translation_source_checksum": current.checksum,
            },
        )

    _update_index(result)
    logger.info(
        "Translated document %s to %s as document %s",
        original.pk,
        language,
        result.pk,
    )
    return result, asdict(report)


def _update_index(document: Document) -> None:
    from documents.caching import clear_document_caches
    from documents.search import get_backend

    clear_document_caches(document.pk)
    get_backend().add_or_update(document)


def _store(original_id, language, file, thumbnail, values) -> Document:
    """
    Create the translation or replace its file. Always takes the media lock before
    the transaction, like all other code which writes documents and files.
    """
    created_path = None
    try:
        with defer_file_moves(), media_lock(), transaction.atomic():
            # Changed or deleted while the translation was running?
            original = Document.objects.filter(pk=original_id).first()
            if original is None:
                raise TranslationError("The document does not exist any more.")
            values = {
                **values,
                **mirrored_values(original, language),
                "mime_type": "application/pdf",
                "original_filename": (
                    f"{Path(original.original_filename or original.title).stem}"
                    f"_{language}.pdf"
                ),
            }
            document = Document.global_objects.filter(
                translation_of=original,
                translation_language=language,
            ).first()
            if document is None:
                document = Document.objects.create(
                    translation_of=original,
                    translation_language=language,
                    **values,
                )
                document.filename = str(generate_unique_filename(document))
                validate_path_in_root(document.source_path, settings.ORIGINALS_DIR)
                create_source_path_directory(document.source_path)
                created_path = document.source_path
                replaced_archive = None
            else:
                # Reuses the document if it is in the trash, too
                if document.is_deleted:
                    document.restore(strict=False)
                replaced_archive = document.archive_path
                for name, value in values.items():
                    setattr(document, name, value)
                document.archive_filename = None
                document.archive_checksum = None
            document.save(write_file_paths=True)
            document.tags.set(original.tags.all())
            _copy_permissions(original, document)

            # Written completely before it replaces the previous file
            temporary = document.source_path.with_name(
                f".{document.pk}.translation.tmp",
            )
            try:
                shutil.copyfile(file, temporary)
                shutil.copyfile(thumbnail, document.thumbnail_path)
                temporary.replace(document.source_path)
            finally:
                temporary.unlink(missing_ok=True)
            if replaced_archive is not None:
                replaced_archive.unlink(missing_ok=True)
    except BaseException:
        if created_path is not None:
            created_path.unlink(missing_ok=True)
        raise
    document.refresh_from_db()
    return document


def _copy_permissions(original: Document, translation: Document) -> None:
    from documents.permissions import get_permission_grantees
    from documents.permissions import set_permissions_for_objects

    grantees = get_permission_grantees(Document, [original.pk])[original.pk]
    set_permissions_for_objects(grantees, Document, [translation.pk])
