"""Prepare verified DAT deployment files and recovery snapshots.

All writes are confined to a caller-provided transaction workspace.
This module never modifies DatRoot.
"""

import hashlib
import zipfile
from pathlib import Path

from .archive_inspection import (
    ArchiveInspectionError,
    validate_destination,
    validate_deployment_paths,
    validate_zip_member,
)
from .deployment_manifest import validate_manifest
from .deployment_plan import file_location, flatten_collections


class TransactionPreparationError(Exception):
    """Raised when transaction preparation cannot be completed safely."""


def check_workspace(destination_root, workspace):
    """Require an existing workspace outside the deployment root."""
    root = Path(destination_root).resolve()
    workspace = Path(workspace).resolve()

    if not workspace.is_dir():
        raise TransactionPreparationError(
            f"Transaction workspace does not exist: {workspace}"
        )

    if workspace == root or workspace.is_relative_to(root):
        raise TransactionPreparationError(
            "Transaction workspace must be outside DatRoot."
        )

    return workspace


def copy_verified(source, destination, expected):
    """Copy a stream to a new file, verifying size and SHA-256."""
    digest = hashlib.sha256()
    size = 0
    created = False

    destination.parent.mkdir(parents=True, exist_ok=True)

    try:
        with destination.open("xb") as output:
            created = True

            while True:
                block = source.read(1024 * 1024)
                if not block:
                    break

                size += len(block)

                if size > expected["size"]:
                    raise TransactionPreparationError(
                        f"Unexpected file size: {destination}"
                    )

                digest.update(block)
                output.write(block)

        if (
            size != expected["size"]
            or digest.hexdigest().casefold()
            != expected["sha256"].casefold()
        ):
            raise TransactionPreparationError(
                f"File integrity mismatch: {destination}"
            )

    except Exception:
        if created:
            destination.unlink(missing_ok=True)
        raise


def stage_zip_files(
    zip_path,
    destination_prefix,
    expected_records,
    destination_root,
    workspace,
):
    """Stage and verify one ZIP archive's proposed destination files."""
    workspace = check_workspace(destination_root, workspace)

    try:
        prefix = validate_destination(destination_prefix)
        expected = {}

        for record in expected_records:
            path = record["path"]
            expected[path.casefold()] = record

        validate_deployment_paths(
            record["path"] for record in expected_records
        )

        with zipfile.ZipFile(zip_path, "r") as archive:
            members = {}

            # Validate the complete archive before writing staged files.
            for member in archive.infolist():
                parts = validate_zip_member(member)

                if member.is_dir():
                    continue

                relative_path = "/".join(prefix + parts)
                key = relative_path.casefold()

                if key in members:
                    raise TransactionPreparationError(
                        f"Duplicate ZIP destination: {relative_path}"
                    )

                members[key] = (relative_path, member)

            if set(members) != set(expected):
                raise TransactionPreparationError(
                    "ZIP contents differ from the proposed manifest."
                )

            for key, (relative_path, member) in members.items():
                record = expected[key]

                if relative_path != record["path"]:
                    raise TransactionPreparationError(
                        f"Destination spelling changed: {relative_path}"
                    )

                target = (
                    workspace
                    / "staged"
                    / Path(*relative_path.split("/"))
                )

                with archive.open(member, "r") as source:
                    copy_verified(source, target, record)

    except (OSError, zipfile.BadZipFile, RuntimeError,
            ArchiveInspectionError) as exc:
        raise TransactionPreparationError(
            f"Unable to stage archive {zip_path}: {exc}"
        ) from exc


def snapshot_owned_files(
    existing_manifest,
    actions,
    source,
    destination_root,
    workspace,
):
    """Preserve verified copies of files planned for replacement/removal.

    Never removes, renames or rewrites the original destination files.
    """
    validate_manifest(
        existing_manifest, source, destination_root
    )

    workspace = check_workspace(destination_root, workspace)
    owned = flatten_collections(existing_manifest)

    if any(item["action"] == "conflict" for item in actions):
        raise TransactionPreparationError(
            "Deployment plan contains unresolved conflicts."
        )

    snapshots = []

    for action in actions:
        if action["action"] not in ("replace", "remove"):
            continue

        relative_path = action["path"]
        previous = owned.get(relative_path.casefold())

        if previous is None:
            raise TransactionPreparationError(
                f"No ownership record for {relative_path}"
            )

        record = previous["record"]

        if record["path"] != relative_path:
            raise TransactionPreparationError(
                f"Owned path spelling differs: {relative_path}"
            )

        status, source_path = file_location(
            destination_root, relative_path
        )

        if status != "file":
            raise TransactionPreparationError(
                f"Owned file is missing or unsafe: {relative_path}"
            )

        target = (
            workspace
            / "backups"
            / Path(*relative_path.split("/"))
        )

        try:
            with source_path.open("rb") as original:
                copy_verified(original, target, record)
        except OSError as exc:
            raise TransactionPreparationError(
                f"Unable to snapshot {relative_path}: {exc}"
            ) from exc

        snapshots.append(relative_path)

    return snapshots
