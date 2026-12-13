import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from documents.file_handling import UnsafeFilePathError
from documents.file_handling import generate_filename
from documents.file_handling import validate_path_in_root
from documents.models import Document


class Command(BaseCommand):
    help = "Preview physical storage changes without moving any files"

    def handle(self, *args, **options):
        destinations = set()
        documents = Document.objects.select_related("storage_path", "root_document")
        for document in documents.order_by("pk").iterator():
            for archive, filename, root in (
                (False, document.filename, settings.ORIGINALS_DIR),
                (True, document.archive_filename, settings.ARCHIVE_DIR),
            ):
                if not filename:
                    continue
                record = {
                    "document_id": document.pk,
                    "archive": archive,
                    "source": str(filename),
                }
                try:
                    source = root / Path(filename)
                    target = root / generate_filename(
                        document,
                        archive_filename=archive,
                    )
                    validate_path_in_root(source, root)
                    validate_path_in_root(target, root)
                    record["target"] = str(target.relative_to(root))
                    key = (root, target.resolve())
                    if not source.is_file():
                        status = "missing_source"
                    elif key in destinations:
                        status = "conflict"
                    elif source == target:
                        status = "unchanged"
                    elif target.exists():
                        status = "conflict"
                    else:
                        status = "move"
                    destinations.add(key)
                    record["status"] = status
                except (UnsafeFilePathError, OSError, ValueError):
                    record["status"] = "invalid_path"
                self.stdout.write(json.dumps(record, ensure_ascii=False))
