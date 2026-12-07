"""Manage transaction workspaces and prepare verified deployment files.

Managed workspaces and the project-wide lock live under data/state.
Preparation writes only into transaction workspaces, never DatRoot.
"""

import hashlib
import os
import stat
import zipfile
from contextlib import contextmanager
from pathlib import Path

from .logger import ByteProgress

from .archive_inspection import (
    ArchiveInspectionError,
    validate_deployment_paths,
    validate_destination,
    zip_deployment_members,
)
from .deployment_manifest import validate_manifest
from .deployment_plan import (
    REPARSE_POINT,
    file_location,
    flatten_collections,
)


LOCK_FILENAME = ".deployment.lock"


class TransactionPreparationError(Exception):
    """Raised when transaction preparation cannot be completed safely."""


def require_transaction_directory(path):
    """Require an existing ordinary directory, not a reparse point."""
    path = Path(path)

    try:
        info = path.lstat()
    except OSError as exc:
        raise TransactionPreparationError(
            f"Transaction directory missing or inaccessible: {path}"
        ) from exc

    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & REPARSE_POINT
    ):
        raise TransactionPreparationError(
            f"Unsafe transaction directory: {path}"
        )

    return path


def check_workspace(destination_root, workspace):
    """Require an ordinary workspace separate from the deployment root."""
    root = Path(destination_root).resolve()
    workspace = require_transaction_directory(workspace).resolve()

    if workspace.is_relative_to(root) or root.is_relative_to(workspace):
        raise TransactionPreparationError(
            "Transaction workspace and DatRoot must not overlap."
        )

    return workspace


def _transaction_root(project_root, destination_root):
    """Create the managed state directory without following unsafe children."""
    project = require_transaction_directory(project_root).absolute()
    root = project / "data" / "state" / "transactions"
    destination = Path(destination_root).resolve()
    resolved_root = root.resolve()

    if (
        resolved_root.is_relative_to(destination)
        or destination.is_relative_to(resolved_root)
    ):
        raise TransactionPreparationError(
            "Transaction state and DatRoot must not overlap."
        )

    current = project

    for part in ("data", "state", "transactions"):
        current = current / part

        try:
            current.mkdir(exist_ok=True)
        except OSError as exc:
            raise TransactionPreparationError(
                f"Unable to create transaction directory: {current}"
            ) from exc

        require_transaction_directory(current)

    return current.resolve()


@contextmanager
def deployment_lock(project_root, destination_root):
    """Acquire a non-blocking project-wide OS lock.

    The lock file is retained permanently; closing its handle (including
    on process exit) releases the operating-system lock.
    All cooperating deployment and recovery callers must hold this lock.
    """
    root = _transaction_root(project_root, destination_root)
    status, lock_path = file_location(root, LOCK_FILENAME)

    if status not in ("missing", "file"):
        raise TransactionPreparationError(
            f"Unsafe deployment lock: {lock_path}"
        )

    try:
        handle = lock_path.open("a+b")
    except OSError as exc:
        raise TransactionPreparationError(
            f"Unable to open deployment lock: {lock_path}"
        ) from exc

    with handle:
        try:
            handle.seek(0)

            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(
                    handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                )

        except OSError as exc:
            raise TransactionPreparationError(
                "Deployment lock unavailable; another process may be running."
            ) from exc

        yield root


def copy_verified(source, destination, expected, *, emit=None, description="Copying DAT"):
    """Copy a stream to a new file, verifying size and SHA-256."""
    digest = hashlib.sha256()
    size = 0
    created = False
    progress = ByteProgress(emit, f"{description} ({destination.name})", expected["size"])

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
                progress.advance(len(block))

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
    *, inner_file=None, dat_folder=None, flat_dat=False, flat_member=None,
    on_file=None, emit=None,
):
    """Stage and verify the explicitly selected ZIP contents."""
    workspace = check_workspace(destination_root, workspace)

    try:
        expected = {}

        for record in expected_records:
            path = record["path"]
            expected[path.casefold()] = record

        validate_deployment_paths(
            record["path"] for record in expected_records
        )

        with zipfile.ZipFile(zip_path, "r") as archive:
            members = {
                relative_path.casefold(): (relative_path, member)
                for relative_path, member in zip_deployment_members(
                    archive, destination_prefix, inner_file=inner_file, dat_folder=dat_folder, flat_dat=flat_dat, flat_member=flat_member
                )
            }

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
                    copy_verified(source, target, record, emit=emit, description="Staging DAT")
                if on_file is not None:
                    on_file()

    except (OSError, zipfile.BadZipFile, RuntimeError,
            ArchiveInspectionError) as exc:
        raise TransactionPreparationError(
            f"Unable to stage archive {zip_path}: {exc}"
        ) from exc


def stage_plain_dat(source_path, destination_prefix, expected_records, destination_root, workspace, *, emit=None):
    """Stage a single uncompressed DAT with its verified destination identity."""
    workspace = check_workspace(destination_root, workspace)
    parts = validate_destination(destination_prefix) + [Path(source_path).name]
    relative = "/".join(parts)
    validate_deployment_paths([relative])
    if len(expected_records) != 1 or expected_records[0]["path"] != relative:
        raise TransactionPreparationError("Plain DAT differs from proposed manifest.")
    with Path(source_path).open("rb") as source:
        copy_verified(source, workspace / "staged" / Path(*parts), expected_records[0],
                      emit=emit, description="Staging DAT")


def snapshot_owned_files(
    existing_manifest,
    actions,
    source,
    destination_root,
    workspace,
    *, on_file=None, emit=None,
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
                copy_verified(original, target, record, emit=emit, description="Backing up DAT")
        except OSError as exc:
            raise TransactionPreparationError(
                f"Unable to snapshot {relative_path}: {exc}"
            ) from exc

        snapshots.append(relative_path)
        if on_file is not None:
            on_file()

    return snapshots
