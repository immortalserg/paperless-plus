"""
Quarantine for files dropped into consumption folders which cannot be routed.

The files are kept below "_quarantine" with their original folder, so that the
folder can be checked again later. Nothing in here overwrites or deletes files.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Final

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger("paperless.management.consumer")

QUARANTINE_DIR: Final = "_quarantine"
MAX_LISTED: Final = 200


class ConsumeFolderError(ValueError):
    """The folder of a file cannot be used. `reason` is a code for clients."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_quarantined(filepath: Path, consumption_dir: Path) -> bool:
    parts = filepath.relative_to(consumption_dir).parts
    return bool(parts) and parts[0].casefold() == QUARANTINE_DIR


def _move(source: Path, target: Path, consumption_dir: Path) -> Path:
    """Move within the consumption directory, choosing a free name."""
    from documents.management.commands.document_consumer import _safe_consume_path

    # Checked before creating folders, which would follow a symlink
    if not _safe_consume_path(target, consumption_dir):
        raise OSError(f"Unsafe consumption folder: {target.parent}")
    target.parent.mkdir(parents=True, exist_ok=True)
    candidate = target
    counter = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = target.with_name(f"{target.stem} ({counter}){target.suffix}")
        counter += 1
    source.rename(candidate)
    return candidate


def quarantine_file(filepath: Path, consumption_dir: Path, reason: str) -> None:
    """Move a file out of the import folders. A failure leaves it in place."""
    relative = filepath.relative_to(consumption_dir)
    try:
        moved = _move(
            filepath,
            consumption_dir / QUARANTINE_DIR / relative,
            consumption_dir,
        )
    except OSError:
        logger.exception("Could not quarantine %s (%s)", filepath, reason)
        return
    logger.warning(
        "Moved %s to %s: consumption folder cannot be used (%s)",
        relative,
        moved.relative_to(consumption_dir),
        reason,
    )


def _files(consumption_dir: Path) -> Iterator[Path]:
    root = consumption_dir / QUARANTINE_DIR
    if root.is_symlink() or not root.is_dir():
        return
    # Path.walk() needs Python 3.12
    for directory, folders, names in os.walk(root, followlinks=False):
        folders.sort()
        for name in sorted(names):
            path = Path(directory) / name
            if path.is_file() and not path.is_symlink():
                yield path


def list_quarantine(consumption_dir: Path) -> dict:
    """List the files with the reason which applies now, or None once resolved."""
    from documents.management.commands.document_consumer import folder_problem

    root = consumption_dir / QUARANTINE_DIR
    results = []
    count = 0
    reasons: dict[Path, str | None] = {}
    for path in _files(consumption_dir):
        count += 1
        if count > MAX_LISTED:
            continue
        try:
            stat = path.stat()
        except OSError:
            # Removed while listing
            count -= 1
            continue
        relative = path.relative_to(root)
        if relative.parent not in reasons:
            reasons[relative.parent] = folder_problem(
                consumption_dir / relative,
                consumption_dir,
            )
        results.append(
            {
                "path": relative.as_posix(),
                "reason": reasons[relative.parent],
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            },
        )
    return {"count": count, "results": results}


def release_file(consumption_dir: Path, name: str, *, keep_folder: bool) -> None:
    """
    Return a file to its folder, or to the consumption root to import it without
    a folder. The running consumer then picks it up like any new file.
    """
    from documents.management.commands.document_consumer import _safe_consume_path
    from documents.management.commands.document_consumer import folder_problem

    root = consumption_dir / QUARANTINE_DIR
    relative = Path(name)
    source = root / relative
    if (
        relative.is_absolute()
        or not relative.parts
        or not _safe_consume_path(source, consumption_dir)
        or not source.is_file()
    ):
        raise FileNotFoundError(name)
    target = consumption_dir / (relative if keep_folder else relative.name)
    reason = folder_problem(target, consumption_dir)
    if reason is not None:
        raise ConsumeFolderError(reason)
    _move(source, target, consumption_dir)

    # Only empty folders can be removed this way
    for folder in source.parents:
        if folder == consumption_dir:
            break
        try:
            folder.rmdir()
        except OSError:
            break
