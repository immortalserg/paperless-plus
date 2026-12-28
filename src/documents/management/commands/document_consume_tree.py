import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from pathvalidate import sanitize_filename

from documents.consume_quarantine import QUARANTINE_DIR
from documents.management.commands.document_consumer import _safe_consume_path
from documents.models import StoragePath
from documents.models import Tag


def _enabled(flag: str) -> bool:
    return os.getenv(flag, "false").lower() in {"1", "true", "yes"}


def _folder_paths(
    model: type[StoragePath] | type[Tag],
    parent_field: str,
    *,
    prefix: tuple[str, ...] = (),
    reserved: frozenset[str] = frozenset(),
) -> tuple[list[tuple[str, ...]], list[tuple[str, ...]]]:
    """
    Return folders which are global up to their root, and those skipped because
    they or an ancestor have an owner. Folder imports cannot verify an uploader,
    so owned folders are never routed.
    """
    kind = "storage" if model is StoragePath else "tag"
    items = {item.pk: item for item in model.objects.all()}
    included = []
    skipped = []
    for item in items.values():
        parts: list[str] = []
        seen = set()
        is_global = True
        current = item
        while current is not None:
            if current.pk in seen:
                raise CommandError(f"The {kind} hierarchy contains a cycle.")
            seen.add(current.pk)
            is_global = is_global and current.owner_id is None
            parts.append(sanitize_filename(current.name, replacement_text="-"))
            current = items.get(getattr(current, parent_field))
        path = (*prefix, *reversed(parts))
        if not is_global:
            skipped.append(path)
            continue
        if any(
            part in {"", ".", ".."} or part.casefold() in reserved for part in parts
        ):
            raise CommandError(f"Invalid {kind} folder name.")
        included.append(path)
    if len({tuple(p.casefold() for p in path) for path in included}) != len(included):
        raise CommandError(f"Ambiguous {kind} folder names.")
    return included, skipped


class Command(BaseCommand):
    help = "Create consumption folders for global storage paths and tags."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--enabled-only", action="store_true")

    def handle(self, *args, **options):
        root = Path(settings.CONSUMPTION_DIR).resolve()
        if not root.is_dir():
            raise CommandError("Consumption directory does not exist.")

        folders: list[tuple[str, ...]] = []
        skipped: list[tuple[str, ...]] = []
        if (
            _enabled("PAPERLESS_PLUS_CONSUME_STORAGE_PATHS")
            or not options["enabled_only"]
        ):
            included, owned = _folder_paths(
                StoragePath,
                "parent_id",
                reserved=frozenset({"unfiled", "by-tags", QUARANTINE_DIR}),
            )
            folders += [("unfiled",), *included]
            skipped += owned

        if _enabled("PAPERLESS_PLUS_CONSUME_TAG_PATHS"):
            included, owned = _folder_paths(Tag, "tn_parent_id", prefix=("by-tags",))
            folders += [("by-tags",), *included]
            skipped += owned

        ordered = sorted(
            (root.joinpath(*parts) for parts in folders),
            key=lambda path: (len(path.parts), str(path)),
        )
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

        # Reported separately so that callers can explain the missing folders
        for parts in sorted(skipped):
            self.stderr.write("/".join(parts))
