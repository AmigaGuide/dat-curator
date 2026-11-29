"""Shared, read-only inspection of ZIP deployment contents.

Validates proposed Windows destination paths and calculates file
metadata without extracting archives or modifying DatRoot.
"""

import hashlib
import re
import stat
import zipfile
from pathlib import Path

from .deployment_manifest import validate_relative_path


class ArchiveInspectionError(Exception):
    """Raised when an archive or destination path is unsafe."""


RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

INVALID_WINDOWS_CHARACTERS = set('<>:"\\|?*')


def validate_windows_parts(value):
    """Validate a relative path for ordinary Windows file deployment.

    The path must use forward slashes, including for ZIP members.
    Returns its individual pathname components.
    """
    try:
        validate_relative_path(value)
    except Exception as exc:
        raise ArchiveInspectionError(
            f"Unsafe relative path: {value!r}"
        ) from exc

    parts = value.split("/")

    for part in parts:
        if part.endswith((" ", ".")):
            raise ArchiveInspectionError(
                f"Trailing space or dot in path: {value!r}"
            )

        if any(
            character in INVALID_WINDOWS_CHARACTERS
            or ord(character) < 32
            for character in part
        ):
            raise ArchiveInspectionError(
                f"Invalid Windows filename: {value!r}"
            )

        base_name = part.split(".", 1)[0].upper()

        if base_name in RESERVED_NAMES:
            raise ArchiveInspectionError(
                f"Reserved Windows device name: {value!r}"
            )

    return parts


def validate_destination(value):
    """Validate a configured folder relative to the source root."""
    if not isinstance(value, str):
        raise ArchiveInspectionError(
            "Deployment destination must be a string."
        )

    if value in ("", "."):
        return []

    return validate_windows_parts(value)


def validate_zip_member(member):
    """Validate a ZIP entry and return its relative path components."""
    name = member.filename

    if member.is_dir():
        # ZIP directory entries normally end in a slash.
        name = name.rstrip("/")

    parts = validate_windows_parts(name)

    unix_mode = member.external_attr >> 16
    file_type = stat.S_IFMT(unix_mode)

    if member.create_system == 3 and file_type not in (
        0,
        stat.S_IFREG,
        stat.S_IFDIR,
    ):
        raise ArchiveInspectionError(
            f"Unsupported ZIP member type: {member.filename!r}"
        )

    if stat.S_ISLNK(unix_mode):
        raise ArchiveInspectionError(
            f"ZIP symbolic link is not supported: {member.filename!r}"
        )

    return parts


def hash_zip_member(archive, member):
    """Calculate an uncompressed member's size and SHA-256."""
    digest = hashlib.sha256()
    size = 0

    with archive.open(member, "r") as stream:
        while True:
            block = stream.read(1024 * 1024)

            if not block:
                break

            digest.update(block)
            size += len(block)

    if size != member.file_size:
        raise ArchiveInspectionError(
            f"ZIP member size mismatch: {member.filename!r}"
        )

    return {
        "size": size,
        "sha256": digest.hexdigest(),
    }


def validate_deployment_paths(paths):
    """Reject duplicate filenames and file/directory collisions."""
    occupied = set()

    for relative_path in paths:
        validate_windows_parts(relative_path)
        key = relative_path.casefold()

        if key in occupied:
            raise ArchiveInspectionError(
                f"Duplicate deployment path: {relative_path}"
            )

        occupied.add(key)

    for key in occupied:
        parts = key.split("/")

        for end in range(1, len(parts)):
            parent = "/".join(parts[:end])

            if parent in occupied:
                raise ArchiveInspectionError(
                    "A deployed file conflicts with a directory: "
                    f"{key}"
                )


def inspect_zip(zip_path, destination=""):
    """Describe every file in a local ZIP without extracting it.

    Returns file records with paths relative to the source DatRoot.
    """
    prefix = validate_destination(destination)
    records = []

    try:
        with zipfile.ZipFile(Path(zip_path), "r") as archive:
            for member in archive.infolist():
                parts = validate_zip_member(member)

                if member.is_dir():
                    continue

                relative_path = "/".join(prefix + parts)

                metadata = hash_zip_member(archive, member)

                records.append({
                    "path": relative_path,
                    "size": metadata["size"],
                    "sha256": metadata["sha256"],
                })

    except (
        OSError,
        zipfile.BadZipFile,
        RuntimeError,
        EOFError,
    ) as exc:
        raise ArchiveInspectionError(
            f"Unable to inspect ZIP archive: {zip_path}"
        ) from exc

    validate_deployment_paths(
        record["path"] for record in records
    )

    return records
