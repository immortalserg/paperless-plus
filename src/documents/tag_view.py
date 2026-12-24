"""Managed, administrator-only views of original document files by tag."""

import json
import os
import struct
import tempfile
import unicodedata
import uuid
from pathlib import Path
from pathlib import PurePosixPath

MANIFEST = ".paperless-plus-links.json"
MODES = ("linux", "windows", "both", "disabled")
POLICIES = ("all_assigned", "deepest_assigned")


def path_key(path):
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in path.parts)


def safe_relative(value):
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ValueError(f"Unsafe relative path: {value}")
    return Path(*path.parts)


def safe_directory(root, path):
    """Check every component, including case collisions, without following links."""
    current = root
    for part in path.relative_to(root).parts:
        if current.is_dir():
            for child in current.iterdir():
                if (
                    path_key(Path(child.name)) == path_key(Path(part))
                    and child.name != part
                ):
                    raise ValueError(f"Case or Unicode collision: {current / part}")
        current /= part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise ValueError(f"Unsafe directory: {current}")


def selected_tags(assigned, parents, policy):
    selected = set(assigned)
    if policy == "all_assigned":
        return selected
    for tag in assigned:
        seen = {tag}
        parent = parents[tag]
        while parent is not None:
            if parent in seen:
                raise ValueError("Tag hierarchy contains a cycle")
            seen.add(parent)
            selected.discard(parent)
            parent = parents[parent]
    return selected


def shell_link(target):
    """MS-SHLLINK header, Unicode RELATIVE_PATH StringData, terminal block."""
    if any(char in target for char in '<>:"|?*\\'):
        raise ValueError("Invalid character in Windows shortcut target")
    data = target.replace("/", "\\").encode("utf-16-le")
    count = len(data) // 2
    if not 0 < count <= 260:
        raise ValueError("Windows shortcut relative target exceeds 260 UTF-16 units")
    header = struct.pack(
        "<I16sIIQQQIiIHHII",
        76,
        uuid.UUID("00021401-0000-0000-c000-000000000046").bytes_le,
        0x88,  # HasRelativePath | IsUnicode
        0x80,  # FILE_ATTRIBUTE_NORMAL
        0,
        0,
        0,
        0,
        0,
        1,
        0,
        0,
        0,
        0,
    )
    return header + struct.pack("<H", count) + data + bytes(4)


def check_target(root, originals, link, target):
    if not isinstance(target, str) or not target or "\\" in target:
        raise ValueError("Invalid manifest target")
    if PurePosixPath(target).is_absolute():
        raise ValueError("Absolute link target")
    resolved = Path(os.path.normpath(link.parent / target))
    if not resolved.is_relative_to(originals) or resolved == originals:
        raise ValueError(f"Target outside originals: {link}")
    safe_directory(root, resolved.parent)
    if resolved.is_symlink():
        raise ValueError(f"Symlink target is not an original file: {resolved}")
    return resolved


def read_manifest(view):
    path = view / MANIFEST
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Unsafe link manifest")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unsupported link manifest")
    links = data.get("links")
    if not isinstance(links, dict):
        raise ValueError("Invalid link manifest")
    return links


def matches(path, entry):
    if entry["kind"] == "linux":
        return path.is_symlink() and str(path.readlink()) == entry["target"]
    content = shell_link(entry["target"])
    return (
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_size == len(content)
        and path.read_bytes() == content
    )


def write_atomic(path, data, *, replace=False):
    """Publish a complete file; never overwrite a link at an unowned path."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            if replace:
                temporary.replace(path)
            else:
                path.hardlink_to(temporary)
        finally:
            temporary.unlink(missing_ok=True)


def present(path):
    return path.exists() or path.is_symlink()


def reconcile(root, originals, folders, desired, *, apply=False):
    """Preflight all paths, then reconcile only manifest-owned link files."""
    view = root / "tags"
    safe_directory(root, view)
    old = read_manifest(view)
    if not folders and not desired and not old:
        return [], []
    keys = {}
    folder_keys = {path_key(Path(MANIFEST))}
    for folder in folders:
        relative = safe_relative(folder)
        key = path_key(relative)
        if key in folder_keys:
            raise ValueError(f"Conflicting tag folder: {folder}")
        folder_keys.add(key)
        safe_directory(root, view / relative)

    for entries in (old, desired):
        for name, entry in entries.items():
            relative = safe_relative(name)
            if str(relative) != name or path_key(relative) in folder_keys:
                raise ValueError(f"Invalid managed link name: {name}")
            key = path_key(relative)
            if key in keys and keys[key] != name:
                raise ValueError(f"Case or Unicode link collision: {name}")
            keys[key] = name
            if not isinstance(entry, dict) or entry.get("kind") not in {
                "linux",
                "windows",
            }:
                raise ValueError("Invalid managed link record")
            if entry["kind"] == "windows" and relative.suffix.lower() != ".lnk":
                raise ValueError("Invalid Windows shortcut name")
            path = view / relative
            safe_directory(root, path.parent)
            target = check_target(root, originals, path, entry.get("target"))
            if entries is desired and not target.is_file():
                raise ValueError(f"Original is missing: {target}")
            if entry["kind"] == "windows":
                shell_link(entry["target"])
            if path.parent.is_dir():
                for child in path.parent.iterdir():
                    if (
                        path_key(Path(child.name)) == path_key(Path(path.name))
                        and child.name != path.name
                    ):
                        raise ValueError(f"Case or Unicode collision: {path}")

    for name, entry in old.items():
        path = view / name
        if present(path) and not matches(path, entry):
            raise ValueError(f"Managed link has been modified: {path}")
    for name in desired:
        path = view / name
        if name not in old and present(path):
            raise ValueError(f"Unmanaged file conflicts with link: {path}")

    remove = sorted(name for name, entry in old.items() if desired.get(name) != entry)
    create = sorted(
        name
        for name, entry in desired.items()
        if old.get(name) != entry or not present(view / name)
    )
    if not apply:
        return remove, create

    view.mkdir(mode=0o700, exist_ok=True)
    for folder in sorted(folders):
        (view / folder).mkdir(parents=True, exist_ok=True)
    for name in remove:
        path = view / name
        if present(path):
            if not matches(path, old[name]):
                raise ValueError(f"Managed link has been modified: {path}")
            path.unlink()

    # Publish ownership before creating links. A restart can recreate missing
    # entries without adopting unrelated existing files. The view is admin-only.
    manifest_data = json.dumps(
        {"version": 1, "links": desired},
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    write_atomic(view / MANIFEST, manifest_data, replace=True)
    for name in create:
        path = view / name
        entry = desired[name]
        safe_directory(root, path.parent)
        target = check_target(root, originals, path, entry["target"])
        if not target.is_file():
            raise ValueError(f"Original is missing: {target}")
        if entry["kind"] == "linux":
            path.symlink_to(entry["target"])
        else:
            write_atomic(path, shell_link(entry["target"]))
    return remove, create
