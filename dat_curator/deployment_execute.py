"""Controlled execution of ownership-aware DAT deployments.

Verified individual additions, replacements and removals.

Does not persist ownership or provide automatic rollback.
"""

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from .logger import ByteProgress

from .deployment_manifest import validate_manifest
from .deployment_plan import (
    file_location,
    flatten_collections,
    matches_record,
)
from .deployment_preflight import (
    require_matching_file,
    verify_prepared_transaction,
)
from .deployment_transaction import copy_verified, check_workspace
from .path_safety import validate_windows_parts


REPARSE_POINT = 0x400


class DeploymentExecutionError(Exception):
    """Raised when a deployment operation cannot safely proceed."""


def require_directory(path):
    """Require an ordinary directory, not a link or reparse point."""
    try:
        info = path.lstat()
    except OSError as exc:
        raise DeploymentExecutionError(
            f"Directory is missing or inaccessible: {path}"
        ) from exc

    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & REPARSE_POINT
    ):
        raise DeploymentExecutionError(
            f"Unsafe deployment directory: {path}"
        )


def validate_deployment_root(project_root, datroot_parent, folder):
    """Validate an absolute source root without creating directories."""
    parent = Path(datroot_parent)
    parts = validate_windows_parts(folder)
    if not parent.is_absolute() or ".." in parent.parts:
        raise DeploymentExecutionError("Configure an absolute DatRoot parent.")

    for directory in (*reversed(parent.parents), parent):
        require_directory(directory)

    root = parent.joinpath(*parts)
    current = parent
    for part in parts:
        current = current / part
        try:
            current.lstat()
        except FileNotFoundError:
            break
        require_directory(current)

    identity = root.resolve()
    for protected in (project_root / "data", project_root / "config"):
        protected = protected.resolve()
        if (
            identity.is_relative_to(protected)
            or protected.is_relative_to(identity)
        ):
            raise DeploymentExecutionError("DatRoot overlaps project data or config.")

    return root


def ensure_safe_parents(root, relative_path):
    """Create missing parent folders, rejecting unexpected objects.

    Only called after transaction preflight has succeeded.
    Does not remove or replace existing directories.
    """
    parts = validate_windows_parts(relative_path)

    require_directory(root)
    current = root

    for part in parts[:-1]:
        current = current / part

        try:
            current.mkdir()
        except FileExistsError:
            pass
        except OSError as exc:
            raise DeploymentExecutionError(
                f"Unable to create deployment directory: {current}"
            ) from exc

        require_directory(current)


def apply_single_addition(
    existing_manifest,
    proposed_manifest,
    actions,
    source,
    destination_root,
    workspace,
):
    """Deploy exactly one new, previously unowned file.

    Requires a prepared and verified transaction.

    The destination must not exist. File creation is exclusive,
    so this function never intentionally overwrites an existing
    destination.

    The ownership manifest is not saved by this function.
    """
    validate_manifest(
        existing_manifest, source, destination_root
    )
    validate_manifest(
        proposed_manifest, source, destination_root
    )

    root = Path(destination_root)
    workspace = check_workspace(root, workspace)

    verified_actions = verify_prepared_transaction(
        existing_manifest,
        proposed_manifest,
        actions,
        source,
        root,
        workspace,
    )

    if len(verified_actions) != 1:
        raise DeploymentExecutionError(
            "This stage supports exactly one deployment action."
        )

    action = verified_actions[0]

    if action["action"] != "add":
        raise DeploymentExecutionError(
            "This stage supports additions only."
        )

    relative_path = action["path"]
    proposed_files = flatten_collections(proposed_manifest)
    record = proposed_files[relative_path.casefold()]["record"]

    return apply_verified_addition(relative_path, record, root, workspace)


def apply_verified_addition(
    relative_path, record, root, workspace, *, from_backup=False, emit=None
):
    """Create an absent destination from verified staging or recovery data."""
    root = Path(root)
    workspace = check_workspace(root, workspace)
    validate_windows_parts(relative_path)

    if record["path"] != relative_path:
        raise DeploymentExecutionError("Addition record path differs.")

    folder = "backups" if from_backup else "staged"
    status, source_path = file_location(
        workspace, f"{folder}/{relative_path}"
    )

    if status != "file":
        raise DeploymentExecutionError(
            f"DAT source is missing or unsafe: {relative_path}"
        )

    if from_backup:
        require_matching_file(
            workspace, f"backups/{relative_path}", record, "Recovery snapshot", emit=emit
        )

    # Verify that the destination is still absent.
    status, destination = file_location(root, relative_path)

    if status != "missing":
        raise DeploymentExecutionError(
            f"Destination is no longer available: {relative_path}"
        )

    # Removals never delete directories; do not recreate a missing
    # directory hierarchy when restoring a removed file.
    if from_backup:
        require_directory(destination.parent)
    else:
        ensure_safe_parents(root, relative_path)

    # Check again after directory creation.
    status, destination = file_location(root, relative_path)

    if status != "missing":
        raise DeploymentExecutionError(
            f"Destination changed during preparation: {relative_path}"
        )

    try:
        with source_path.open("rb") as source_file:
            copy_verified(source_file, destination, record, emit=emit, description="Adding DAT")

    except (OSError, ValueError) as exc:
        raise DeploymentExecutionError(
            f"Unable to add DAT file: {relative_path}"
        ) from exc

    # Confirm the newly written destination is still ordinary.
    status, deployed = file_location(root, relative_path)

    if status != "file" or not matches_record(deployed, record, emit=emit):
        raise DeploymentExecutionError(
            f"Unexpected destination state after addition: {relative_path}"
        )

    return {
        "action": "add",
        "path": relative_path,
        "size": record["size"],
        "sha256": record["sha256"],
    }


def apply_single_replacement(
    existing_manifest,
    proposed_manifest,
    actions,
    source,
    destination_root,
    workspace,
):
    """Replace exactly one previously owned DAT.

    Requires verified staging and a verified recovery snapshot.
    The replacement is prepared in the destination directory
    before being atomically renamed over the original.

    Does not update manifests or provide automatic rollback.
    """
    validate_manifest(
        existing_manifest, source, destination_root
    )
    validate_manifest(
        proposed_manifest, source, destination_root
    )

    root = Path(destination_root)
    workspace = check_workspace(root, workspace)

    verified_actions = verify_prepared_transaction(
        existing_manifest,
        proposed_manifest,
        actions,
        source,
        root,
        workspace,
    )

    if len(verified_actions) != 1:
        raise DeploymentExecutionError(
            "Replacement requires exactly one deployment action."
        )

    action = verified_actions[0]

    if action["action"] != "replace":
        raise DeploymentExecutionError(
            "This operation supports replacements only."
        )

    relative_path = action["path"]
    key = relative_path.casefold()

    previous = flatten_collections(existing_manifest)[key]["record"]
    proposed = flatten_collections(proposed_manifest)[key]["record"]

    return apply_verified_replacement(
        relative_path, previous, proposed, root, workspace
    )


def apply_verified_replacement(relative_path, previous, proposed, root, workspace, *, emit=None):
    """Apply one validated and preflighted replacement under exclusive access."""
    root = Path(root)
    workspace = check_workspace(root, workspace)
    validate_windows_parts(relative_path)

    if previous["path"] != relative_path or proposed["path"] != relative_path:
        raise DeploymentExecutionError("Replacement record path differs.")

    require_matching_file(
        workspace, f"backups/{relative_path}", previous, "Recovery snapshot", emit=emit
    )

    status, destination = file_location(root, relative_path)

    if status != "file":
        raise DeploymentExecutionError(
            f"Owned destination is missing or unsafe: {relative_path}"
        )

    status, staged = file_location(workspace, f"staged/{relative_path}")

    if status != "file":
        raise DeploymentExecutionError(
            f"Staged replacement is missing or unsafe: {relative_path}"
        )

    # Revalidate the original immediately before preparing a replacement.
    try:
        if not matches_record(destination, previous, emit=emit):
            raise DeploymentExecutionError(
                f"Owned destination has changed: {relative_path}"
            )
    except OSError as exc:
        raise DeploymentExecutionError(
            f"Unable to read owned destination: {relative_path}"
        ) from exc

    temporary = None

    try:
        # Place the temporary file beside the original so the final
        # rename remains on the same filesystem.
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".dat-curator-",
            suffix=".tmp",
            dir=destination.parent,
        )
        temporary = Path(temporary_name)

        digest = hashlib.sha256()
        size = 0
        progress = ByteProgress(emit, f"Preparing replacement ({destination.name})", proposed["size"])

        with os.fdopen(descriptor, "wb") as output:
            with staged.open("rb") as source_file:
                while True:
                    block = source_file.read(1024 * 1024)

                    if not block:
                        break

                    size += len(block)

                    if size > proposed["size"]:
                        raise DeploymentExecutionError(
                            f"Replacement exceeds expected size: "
                            f"{relative_path}"
                        )

                    digest.update(block)
                    output.write(block)
                    progress.advance(len(block))

            output.flush()
            os.fsync(output.fileno())

        if (
            size != proposed["size"]
            or digest.hexdigest().casefold()
            != proposed["sha256"].casefold()
        ):
            raise DeploymentExecutionError(
                f"Replacement integrity mismatch: {relative_path}"
            )

        # Recheck this operation, not the original full deployment plan.
        require_matching_file(
            workspace, f"staged/{relative_path}", proposed, "Staged DAT", emit=emit
        )
        require_matching_file(
            workspace, f"backups/{relative_path}", previous, "Recovery snapshot", emit=emit
        )

        status, current_destination = file_location(
            root, relative_path
        )

        if status != "file":
            raise DeploymentExecutionError(
                f"Destination changed before replacement: {relative_path}"
            )

        if not matches_record(current_destination, previous, emit=emit):
            raise DeploymentExecutionError(
                f"Destination content changed: {relative_path}"
            )

        # The prepared replacement is complete and verified.
        os.replace(temporary, current_destination)
        temporary = None

    except OSError as exc:
        raise DeploymentExecutionError(
            f"Unable to replace DAT: {relative_path}: {exc}"
        ) from exc

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    return {
        "action": "replace",
        "path": relative_path,
        "size": proposed["size"],
        "sha256": proposed["sha256"],
    }


def apply_verified_removal(relative_path, previous, root, workspace, *, emit=None):
    """Remove one preflighted, previously owned DAT under exclusive access.

    Caller must validate the approved journal and hold the deployment lock.
    The verified backup is retained, and directories are never removed.
    """
    root = Path(root)
    workspace = check_workspace(root, workspace)
    require_directory(root)
    validate_windows_parts(relative_path)

    if previous["path"] != relative_path:
        raise DeploymentExecutionError("Removal record path differs.")

    require_matching_file(
        workspace, f"backups/{relative_path}", previous, "Recovery snapshot", emit=emit
    )

    try:
        status, destination = file_location(root, relative_path)

        if status != "file" or not matches_record(destination, previous, emit=emit):
            raise DeploymentExecutionError(
                f"Owned destination missing, unsafe or changed: {relative_path}"
            )

        destination.unlink()

        status, destination = file_location(root, relative_path)

        if status != "missing":
            raise DeploymentExecutionError(
                f"Unexpected destination after removal: {relative_path}"
            )

        require_directory(destination.parent)

    except OSError as exc:
        raise DeploymentExecutionError(
            f"Unable to remove owned DAT: {relative_path}"
        ) from exc

    return {"action": "remove", "path": relative_path}


def validate_handoff_root(project, datroot_parent, base, folder):
    """Check the independent ToSort path; allow absent ordinary directories."""
    base = Path(base)
    if not base.is_absolute() or ".." in base.parts:
        raise DeploymentExecutionError("Configure an absolute ToSort folder.")
    root = base.joinpath(*validate_windows_parts(folder))
    for parent in (*reversed(root.parents), root):
        try:
            parent.lstat()
        except FileNotFoundError:
            break
        require_directory(parent)
    for protected in (datroot_parent, project / "data", project / "config"):
        identity = protected.resolve()
        target = root.resolve()
        if target.is_relative_to(identity) or identity.is_relative_to(target):
            raise DeploymentExecutionError("ToSort overlaps DatRoot or project state.")
    return root


def create_tosort(root):
    parent = root
    while not parent.exists():
        parent = parent.parent
    require_directory(parent)
    if parent != root:
        ensure_safe_parents(parent, root.relative_to(parent).as_posix() + "/placeholder")
    require_directory(root)


def copy_handoff(root, filename, record, open_source, logger):
    """Publish to an unoccupied name, without opening existing ToSort objects."""
    if len(validate_windows_parts(filename)) != 1:
        raise DeploymentExecutionError("Invalid handoff filename.")
    stem, suffix = Path(filename).stem, Path(filename).suffix
    number = 0
    while True:
        require_directory(root)
        candidate = filename if number == 0 else f"{stem} ({number}){suffix}"
        validate_windows_parts(candidate)
        occupied = [p for p in root.iterdir() if p.name.casefold() == candidate.casefold()]
        if occupied:
            # ToSort belongs to the ROM manager. Only names are relevant.
            number += 1
            continue
        try:
            with open_source() as source:
                copy_verified(source, root / candidate, record)
        except FileExistsError:
            # File appeared before exclusive creation; re-evaluate the collision.
            continue
        logger.log(f"  ToSort copied: {root / candidate}")
        return

HANDOFF_SCHEMA = "dat-curator.handoff-receipts.v1"


def handoff_receipt_key(project, root, archive, member, filename, record):
    """Identify outgoing archive content, not the resulting ToSort file.

    Include the archive version/location, selected ZIP member, verified
    content and configured handoff root. A new version or destination can
    require delivery even when the supporting file's bytes are unchanged.
    """
    relative = Path(archive).relative_to(project).as_posix()
    validate_windows_parts(relative)
    if len(validate_windows_parts(filename)) != 1:
        raise DeploymentExecutionError("Invalid handoff filename.")
    if member is not None:
        validate_windows_parts(member)
    identity = [
        os.path.normcase(str(Path(root).resolve())),
        relative, member, filename, record["size"], record["sha256"].lower(),
    ]
    return hashlib.sha256(
        json.dumps(identity, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _handoff_receipt_path(project, source):
    if source not in ("redump", "teknoparrot"):
        raise DeploymentExecutionError(f"Unsupported handoff source: {source}")
    return file_location(project, f"data/state/{source}_handoffs.json")


def load_handoff_receipts(project, source):
    """Read only our outgoing-delivery history; never inspect ToSort files."""
    status, path = _handoff_receipt_path(project, source)
    if status == "missing":
        return set()
    if status != "file":
        raise DeploymentExecutionError(f"Unsafe handoff receipt state: {path}")
    try:
        with path.open("r", encoding="utf-8") as stream:
            data = json.load(stream)
        if (not isinstance(data, dict)
                or set(data) != {"schema", "source", "receipts"}
                or data["schema"] != HANDOFF_SCHEMA or data["source"] != source
                or not isinstance(data["receipts"], list)):
            raise ValueError("Invalid schema or source")
        receipts = data["receipts"]
        if any(not isinstance(key, str) or len(key) != 64
               or any(c not in "0123456789abcdef" for c in key)
               for key in receipts) or len(receipts) != len(set(receipts)):
            raise ValueError("Invalid or duplicate receipt identifier")
        return set(receipts)
    except (OSError, ValueError) as error:
        raise DeploymentExecutionError(f"Invalid handoff receipt state: {path}: {error}") from error


def record_handoff(project, source, receipts, key):
    """Persist one completed handoff under the existing deployment lock.

    A failure between publication and receipt persistence may cause a
    numbered duplicate on retry. Never infer success from ToSort contents.
    """
    if key in receipts:
        return
    if load_handoff_receipts(project, source) != receipts:
        raise DeploymentExecutionError("Handoff receipts changed during deployment.")
    status, path = _handoff_receipt_path(project, source)
    if status not in ("file", "missing"):
        raise DeploymentExecutionError(f"Unsafe handoff receipt state: {path}")
    require_directory(path.parent)
    updated = receipts | {key}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{source}-handoffs-", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump({"schema": HANDOFF_SCHEMA, "source": source,
                       "receipts": sorted(updated)}, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if load_handoff_receipts(project, source) != receipts:
            raise DeploymentExecutionError("Handoff receipts changed during deployment.")
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    receipts.add(key)
