"""Build read-only plans for ownership-aware DAT deployment."""

import hashlib
import os
import stat
from pathlib import Path

from .logger import ByteProgress

from .deployment_manifest import (
    validate_manifest,
)


REPARSE_POINT = 0x400


def file_sha256(path, *, on_bytes=None):
    """Calculate a file's SHA-256 without loading it all into memory."""
    digest = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
            if on_bytes is not None:
                on_bytes(len(chunk))

    return digest.hexdigest()


def file_location(root, relative_path):
    """Classify a destination without following reparse points.

    Returns (status, path), where status is:
      missing: destination or an ancestor is absent
      file:    an ordinary file exists
      unsafe:  a reparse point, invalid directory or other object exists
    """
    root = Path(root)
    parts = relative_path.split("/")
    current = root

    for index, part in enumerate(("", *parts)):
        if index:
            current = current / part

        try:
            info = current.lstat()
        except FileNotFoundError:
            return "missing", root.joinpath(*parts)

        is_reparse = bool(
            getattr(info, "st_file_attributes", 0) & REPARSE_POINT
        )

        if stat.S_ISLNK(info.st_mode) or is_reparse:
            return "unsafe", current

        is_last = index == len(parts)

        if is_last:
            if stat.S_ISREG(info.st_mode):
                return "file", current
            return "unsafe", current

        if not stat.S_ISDIR(info.st_mode):
            return "unsafe", current

    raise AssertionError("Unreachable file-location state.")


def matches_record(path, record, *, emit=None, description="Verifying DAT"):
    """Check that an existing file matches its ownership record."""
    if path.stat().st_size != record["size"]:
        return False

    progress = ByteProgress(emit, f"{description} ({path.name})", record["size"])
    return file_sha256(path, on_bytes=progress.advance).casefold() == record["sha256"].casefold()


def flatten_collections(manifest):
    """Index the manifest's files by case-insensitive destination path."""
    result = {}

    for collection_id, collection in manifest["collections"].items():
        for record in collection["files"]:
            result[record["path"].casefold()] = {
                "collection": collection_id,
                "version": collection["version"],
                "record": record,
            }

    return result


def build_deployment_plan(
    existing_manifest,
    proposed_manifest,
    source,
    destination_root,
):
    """Compare desired files with recorded ownership and the filesystem.

    Both manifests must be valid and refer to the same source/root.
    This function never changes the destination or either manifest.
    """
    validate_manifest(existing_manifest, source, destination_root)
    validate_manifest(proposed_manifest, source, destination_root)

    old_files = flatten_collections(existing_manifest)
    new_files = flatten_collections(proposed_manifest)

    root = Path(destination_root)
    actions = []

    for key in sorted(set(old_files) | set(new_files)):
        old = old_files.get(key)
        new = new_files.get(key)
        entry = new or old

        relative_path = entry["record"]["path"]
        action = {
            "path": relative_path,
            "collection": entry["collection"],
            "action": None,
            "reason": "",
        }

        if old and new and (
            old["record"]["path"] != new["record"]["path"]
        ):
            action["action"] = "conflict"
            action["reason"] = "Destination filename case changed."
            actions.append(action)
            continue

        status, destination = file_location(root, relative_path)

        if status == "unsafe":
            action["action"] = "conflict"
            action["reason"] = "Unsafe destination or parent directory."

        elif old is None:
            if status == "missing":
                action["action"] = "add"
            else:
                action["action"] = "conflict"
                action["reason"] = "An unowned destination file exists."

        elif status == "missing":
            if new is None:
                action["action"] = "missing"
                action["reason"] = "Previously owned file is absent."
            else:
                action["action"] = "add"
                action["reason"] = "Previously owned file is absent."

        elif not matches_record(destination, old["record"]):
            action["action"] = "conflict"
            action["reason"] = "Previously owned file was modified."

        elif new is None:
            action["action"] = "remove"

        elif (
            old["record"]["size"] == new["record"]["size"]
            and old["record"]["sha256"].casefold()
            == new["record"]["sha256"].casefold()
        ):
            action["action"] = "unchanged"

        else:
            action["action"] = "replace"

        actions.append(action)

    return actions
