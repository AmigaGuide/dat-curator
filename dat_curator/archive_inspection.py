"""Shared, read-only inspection of ZIP deployment contents.

Validates proposed Windows destination paths and calculates file
metadata without extracting archives or modifying DatRoot.
"""

import hashlib
import stat
import zipfile
from pathlib import Path

from .logger import ByteProgress

from .path_safety import PathSafetyError
from .path_safety import validate_windows_parts as check_windows_parts


class ArchiveInspectionError(Exception):
    """Raised when an archive or destination path is unsafe."""


def validate_windows_parts(value):
    """Validate a Windows deployment path for archive inspection."""
    try:
        return check_windows_parts(value)
    except PathSafetyError as exc:
        raise ArchiveInspectionError(
            f"Unsafe relative path: {value!r}"
        ) from exc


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


def hash_zip_member(archive, member, *, emit=None):
    """Calculate an uncompressed member's size and SHA-256."""
    digest = hashlib.sha256()
    size = 0
    progress = ByteProgress(emit, f"Inspecting archive member ({member.filename})", member.file_size)

    with archive.open(member, "r") as stream:
        while True:
            block = stream.read(1024 * 1024)

            if not block:
                break

            digest.update(block)
            size += len(block)
            progress.advance(len(block))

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


def zip_deployment_members(archive, destination="", *, inner_file=None, dat_folder=None, flat_dat=False, flat_member=None):
    """Validate ZIP paths and select all files or explicitly identified DAT members."""
    prefix = validate_destination(destination)
    if sum((inner_file is not None, dat_folder is not None, flat_dat, flat_member is not None)) > 1:
        raise ArchiveInspectionError("Conflicting ZIP selectors.")
    if flat_member is not None:
        validate_windows_parts(flat_member)
    if dat_folder is not None:
        if inner_file is not None or len(validate_windows_parts(dat_folder)) != 1:
            raise ArchiveInspectionError("DAT folder selector must be one top-level folder.")
    if inner_file is not None and len(validate_windows_parts(inner_file)) != 1:
        raise ArchiveInspectionError("Selected ZIP member must be a filename.")

    members = []
    for member in archive.infolist():
        parts = validate_zip_member(member)
        if not member.is_dir():
            members.append(("/".join(prefix + parts), member))

    # Validate the whole archive even when only one member is selected.
    validate_deployment_paths(path for path, _ in members)

    if inner_file is not None:
        members = [
            (path, member) for path, member in members
            if member.filename.rsplit("/", 1)[-1].casefold() == inner_file.casefold()
        ]
        if (
            len(members) != 1
            or members[0][1].filename.rsplit("/", 1)[-1] != inner_file
        ):
            raise ArchiveInspectionError(
                f"Missing or ambiguous selected ZIP member: {inner_file!r}"
            )

    if dat_folder is not None:
        members = [
            (path, member) for path, member in members
            if member.filename.startswith(dat_folder + "/")
            and member.filename.casefold().endswith(".dat")
        ]

    if flat_member is not None:
        members = [
            ("/".join(prefix + [path.rsplit("/", 1)[-1]]), member)
            for path, member in members if member.filename == flat_member
        ]
        if (len(members) != 1 or not members[0][1].file_size
                or Path(flat_member).suffix.casefold() not in (".dat", ".xml")):
            raise ArchiveInspectionError(f"Missing, empty or invalid selected DAT: {flat_member!r}")

    if flat_dat:
        members = [
            ("/".join(prefix + [path.rsplit("/", 1)[-1]]), member)
            for path, member in members
            if Path(path).suffix.casefold() in (".dat", ".xml")
        ]
        if len(members) != 1 or not members[0][1].file_size:
            raise ArchiveInspectionError("Expected exactly one non-empty DAT/XML member.")
    return members


def inspect_zip(zip_path, destination="", *, inner_file=None, dat_folder=None, flat_dat=False, flat_member=None):
    """Describe selected ZIP contents without extracting them.

    Returns file records with paths relative to the source DatRoot.
    """
    records = []

    try:
        with zipfile.ZipFile(Path(zip_path), "r") as archive:
            for relative_path, member in zip_deployment_members(
                archive, destination, inner_file=inner_file, dat_folder=dat_folder, flat_dat=flat_dat, flat_member=flat_member
            ):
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

    return records
