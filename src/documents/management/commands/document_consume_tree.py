import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from pathvalidate import sanitize_filename

from documents.management.commands.document_consumer import _safe_consume_path
from documents.models import StoragePath
from documents.models import Tag


class Command(BaseCommand):
    help = "Create consumption folders for global storage paths and tags."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--enabled-only", action="store_true")

    def handle(self, *args, **options):
        root = Path(settings.CONSUMPTION_DIR).resolve()
        if not root.is_dir():
            raise CommandError("Consumption directory does not exist.")

        paths: dict[tuple[str, ...], Path] = {}
        storage_enabled = os.getenv(
            "PAPERLESS_PLUS_CONSUME_STORAGE_PATHS",
            "false",
        ).lower() in {"1", "true", "yes"}
        if storage_enabled or not options["enabled_only"]:
            folders = {
                folder.pk: folder
                for folder in StoragePath.objects.filter(owner__isnull=True)
            }
            paths[("unfiled",)] = root / "unfiled"
            for folder in folders.values():
                parts = []
                seen = set()
                current = folder
                while current is not None:
                    if current.pk in seen:
                        raise CommandError("Storage hierarchy contains a cycle.")
                    seen.add(current.pk)
                    name = sanitize_filename(current.name, replacement_text="-")
                    if name in {"", ".", ".."} or name.casefold() in {
                        "unfiled",
                        "by-tags",
                    }:
                        raise CommandError("Invalid storage folder name.")
                    parts.append(name)
                    if current.parent_id is None:
                        break
                    current = folders.get(current.parent_id)
                    if current is None:
                        raise CommandError("Global folder has a non-global parent.")
                parts.reverse()
                key = tuple(part.casefold() for part in parts)
                if key in paths:
                    raise CommandError("Ambiguous storage folder names.")
                paths[key] = root.joinpath(*parts)

        if os.getenv("PAPERLESS_PLUS_CONSUME_TAG_PATHS", "false").lower() in {
            "1",
            "true",
            "yes",
        }:
            paths[("by-tags",)] = root / "by-tags"
            tags = {tag.pk: tag for tag in Tag.objects.filter(owner__isnull=True)}
            for tag in tags.values():
                parts = []
                seen = set()
                current = tag
                while current is not None:
                    if current.pk in seen:
                        raise CommandError("Tag hierarchy contains a cycle.")
                    seen.add(current.pk)
                    name = sanitize_filename(current.name, replacement_text="-")
                    if name in {"", ".", ".."}:
                        raise CommandError("Invalid tag folder name.")
                    parts.append(name)
                    if current.tn_parent_id is None:
                        break
                    current = tags.get(current.tn_parent_id)
                    if current is None:
                        raise CommandError("Global tag has a non-global parent.")
                parts = ["by-tags", *reversed(parts)]
                key = tuple(part.casefold() for part in parts)
                if key in paths:
                    raise CommandError("Ambiguous tag folder names.")
                paths[key] = root.joinpath(*parts)

        ordered = sorted(paths.values(), key=lambda path: (len(path.parts), str(path)))
        for path in ordered:
            if not _safe_consume_path(path, root):
                raise CommandError(f"Unsafe consumption folder: {path}")
            if path.exists() and not path.is_dir():
                raise CommandError(f"Consumption folder conflicts with a file: {path}")

        for path in ordered:
            if options["apply"]:
                if not _safe_consume_path(path, root):
                    raise CommandError(f"Unsafe consumption folder: {path}")
                path.mkdir(parents=True, exist_ok=True)
            self.stdout.write(str(path.relative_to(root)))
