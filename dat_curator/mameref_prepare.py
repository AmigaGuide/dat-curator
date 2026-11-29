"""Prepare MAME Reference Sets deployment ownership records.

Reads selected local ZIP archives without modifying DatRoot,
extracting files, or saving ownership manifests.
"""

import hashlib
import stat
import zipfile
from pathlib import Path

from .deployment_manifest import (
    new_manifest,
    validate_manifest,
    validate_relative_path,
)


class MameRefPreparationError(Exception):
    """Raised when a proposed deployment cannot be prepared safely."""


def destination_parts(value):
    """Validate a configured folder relative to the source root."""
    if not isinstance(value, str):
        raise MameRefPreparationError(
            "Deployment destination must be a string."
        )

    if value in ("", "."):
        return []

    try:
        validate_relative_path(value)
    except Exception as exc:
        raise MameRefPreparationError(
            f"Unsafe deployment destination: {value!r}"
        ) from exc

    return value.split("/")


def member_parts(member):
    """Validate a ZIP member's original relative pathname."""
    name = member.filename

    try:
        validate_relative_path(name)
    except Exception as exc:
        raise MameRefPreparationError(
            f"Unsafe ZIP member: {name!r}"
        ) from exc

    unix_mode = member.external_attr >> 16

    if stat.S_ISLNK(unix_mode):
        raise MameRefPreparationError(
            f"ZIP symbolic link is not supported: {name!r}"
        )

    return name.split("/")


def member_digest(archive, member):
    """Read and hash an uncompressed ZIP member in chunks."""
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
        raise MameRefPreparationError(
            f"ZIP member size mismatch: {member.filename!r}"
        )

    return size, digest.hexdigest()


def prepare_mameref_manifest(
    selected,
    archive_paths,
    destination_root,
):
    """Describe the files a MAME Reference Sets run would deploy.

    selected:
        Mapping of collection names to dictionaries containing
        their configured relative 'destination'.

    archive_paths:
        Mapping of collection names to existing local ZIP paths.

    destination_root:
        Configured MAME Reference Sets DatRoot folder.

    Returns a validated, in-memory deployment manifest.
    """
    manifest = new_manifest("mameref", destination_root)
    occupied = set()

    for collection_name, selection in selected.items():
        if (
            not isinstance(collection_name, str)
            or not collection_name
        ):
            raise MameRefPreparationError(
                "Invalid MAME Reference Sets collection name."
            )

        if not isinstance(selection, dict):
            raise MameRefPreparationError(
                f"Invalid selection: {collection_name}"
            )

        prefix = destination_parts(
            selection.get("destination")
        )

        if collection_name not in archive_paths:
            raise MameRefPreparationError(
                f"Missing archive for selected entry: {collection_name}"
            )

        zip_path = Path(archive_paths[collection_name])

        files = []

        try:
            with zipfile.ZipFile(zip_path, "r") as archive:
                for member in archive.infolist():
                    if member.is_dir():
                        continue

                    parts = prefix + member_parts(member)
                    relative_path = "/".join(parts)
                    key = relative_path.casefold()

                    if key in occupied:
                        raise MameRefPreparationError(
                            f"Duplicate deployment path: {relative_path}"
                        )

                    size, digest = member_digest(archive, member)

                    occupied.add(key)
                    files.append({
                        "path": relative_path,
                        "size": size,
                        "sha256": digest,
                    })

        except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
            raise MameRefPreparationError(
                f"Unable to inspect archive: {zip_path}"
            ) from exc

        if not files:
            raise MameRefPreparationError(
                f"Archive contains no deployable files: {zip_path}"
            )

        manifest["collections"][collection_name] = {
            # Preserve the upstream identity until version extraction
            # is standardised across sources.
            "version": collection_name,
            "files": files,
        }

    # Reject file/directory collisions (e.g. A.dat and A.dat/B.dat).
    for key in occupied:
        parts = key.split("/")

        for end in range(1, len(parts)):
            if "/".join(parts[:end]) in occupied:
                raise MameRefPreparationError(
                    "A proposed file conflicts with a "
                    f"deployment directory: {key}"
                )

    validate_manifest(
        manifest,
        "mameref",
        destination_root,
    )

    return manifest
