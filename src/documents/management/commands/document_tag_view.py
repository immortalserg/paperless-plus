import os
import unicodedata
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from pathvalidate import sanitize_filename

from documents.media_lock import media_lock
from documents.models import Document
from documents.models import Tag
from documents.tag_view import MODES
from documents.tag_view import POLICIES
from documents.tag_view import check_target
from documents.tag_view import path_key
from documents.tag_view import reconcile
from documents.tag_view import safe_relative
from documents.tag_view import selected_tags


def tag_folders(tags):
    parents = {tag.pk: tag.tn_parent_id for tag in tags}
    names = {
        tag.pk: sanitize_filename(
            unicodedata.normalize("NFC", tag.name),
            replacement_text="-",
            max_len=180,
        )
        for tag in tags
    }
    folders = {}
    seen_paths = set()
    for tag in tags:
        parts = []
        seen = set()
        current = tag.pk
        while current is not None:
            if current in seen or current not in parents:
                raise ValueError("Invalid global tag hierarchy")
            seen.add(current)
            name = names[current]
            if name in {"", ".", ".."}:
                raise ValueError("Invalid tag folder name")
            parts.append(name)
            current = parents[current]
        folder = Path(*reversed(parts))
        key = path_key(folder)
        if key in seen_paths:
            raise ValueError(f"Ambiguous tag folder: {folder}")
        seen_paths.add(key)
        folders[tag.pk] = folder
    return folders, parents


def make_plan(root, originals, mode, policy):
    if mode == "disabled":
        return [], {}
    folders, parents = tag_folders(list(Tag.objects.filter(owner__isnull=True)))
    desired = {}
    documents = (
        Document.objects.filter(root_document__isnull=True, filename__isnull=False)
        .exclude(filename="")
        .prefetch_related("tags")
        .order_by("pk")
    )
    for doc in documents.iterator(chunk_size=200):
        assigned = {tag.pk for tag in doc.tags.all()} & folders.keys()
        if not assigned:
            continue
        source = originals / safe_relative(str(doc.filename))
        public = Path(doc.get_public_filename(max_bytes=160))
        name = f"{public.stem} [{doc.pk}]{public.suffix}"
        for tag_id in selected_tags(assigned, parents, policy):
            path = folders[tag_id] / name
            absolute = root / "tags" / path
            target = os.path.relpath(source, absolute.parent)
            checked = check_target(root, originals, absolute, target)
            if not checked.is_file():
                raise ValueError(f"Original is missing: {source}")
            for kind, suffix in (("linux", ""), ("windows", ".lnk")):
                if mode not in {kind, "both"}:
                    continue
                key = str(path.with_name(path.name + suffix))
                if key in desired:
                    raise ValueError(f"Link collision: {key}")
                desired[key] = {"kind": kind, "target": target}
    return [str(folder) for folder in folders.values()], desired


class Command(BaseCommand):
    help = "Preview or reconcile administrator-only filesystem views by tag."

    def add_arguments(self, parser):
        parser.add_argument("--root", required=True, type=Path)
        parser.add_argument("--mode", choices=MODES, default="linux")
        parser.add_argument("--policy", choices=POLICIES, default="deepest_assigned")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--allow-global-view", action="store_true")

    def handle(self, *args, **options):
        if options["apply"] and not options["allow_global_view"]:
            raise CommandError(
                "Filesystem access bypasses ACLs; confirm administrator-only access "
                "with --allow-global-view.",
            )
        root = Path(options["root"]).absolute()
        if not root.is_dir() or root != root.resolve():
            raise CommandError("Root must be an existing directory without symlinks.")
        originals = Path(settings.ORIGINALS_DIR).absolute()
        if (
            originals != originals.resolve()
            or not originals.is_relative_to(root)
            or originals == root
        ):
            raise CommandError(
                "Originals must be below the common root without symlinks.",
            )
        view = root / "tags"
        for directory in (
            originals,
            Path(settings.ARCHIVE_DIR).resolve(),
            Path(settings.CONSUMPTION_DIR).resolve(),
            Path(settings.THUMBNAIL_DIR).resolve(),
        ):
            if view.is_relative_to(directory) or directory.is_relative_to(view):
                raise CommandError(
                    "Tag view must be separate from media and consume directories.",
                )
        try:
            with media_lock():
                folders, desired = make_plan(
                    root,
                    originals,
                    options["mode"],
                    options["policy"],
                )
                remove, create = reconcile(
                    root,
                    originals,
                    folders,
                    desired,
                    apply=options["apply"],
                )
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc

        for name in remove:
            self.stdout.write(f"REMOVE {name}")
        for name in create:
            self.stdout.write(f"CREATE {name}")
        self.stdout.write(
            f"{'Applied' if options['apply'] else 'Preview'}: "
            f"{len(folders)} folders, {len(create)} links to create, "
            f"{len(remove)} links to remove.",
        )
