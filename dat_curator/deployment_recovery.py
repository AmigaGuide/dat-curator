"""Inspect, reconcile and finalise recorded DAT deployment transactions.

Inspection and reconciliation are read-only. Finalisation persists
verified ownership and updates the journal phase without modifying
DatRoot or deleting recovery information.
"""

import json
from pathlib import Path

from .deployment_manifest import (
    DeploymentManifestError,
    manifest_path,
    new_manifest,
    save_manifest,
    validate_manifest,
)
from .deployment_journal import (
    journal_path,
    load_transaction_journal,
    validate_journal,
    write_journal_update,
)
from .deployment_plan import (
    file_location,
    flatten_collections,
    matches_record,
)


class DeploymentRecoveryError(Exception):
    """Raised when recovery inspection or finalisation cannot proceed."""


def inspect_transaction_recovery(
    source,
    destination_root,
    workspace,
):
    """Classify the on-disk result of a recorded transaction.

    Possible states:
        original         - previous owned content is present
        proposed         - intended new content is present
        missing          - destination is absent
        unexpected       - content matches neither record
        unsafe           - path contains an unsafe filesystem object
        unreadable       - destination could not be reliably inspected
        indistinguishable - both records describe matching content

    The journal phase is reported separately and is never treated
    as evidence that a filesystem operation completed.
    """
    journal = load_transaction_journal(
        source,
        destination_root,
        workspace,
    )

    return _inspect_journal_destination(journal, destination_root)


def _inspect_journal_destination(journal, destination_root):
    """Classify destination content using an already loaded journal."""
    action = journal["actions"][0]
    relative_path = action["path"]
    key = relative_path.casefold()

    previous_files = flatten_collections(
        journal["existing_manifest"]
    )
    proposed_files = flatten_collections(
        journal["proposed_manifest"]
    )

    previous_entry = previous_files.get(key)
    proposed_entry = proposed_files.get(key)

    if proposed_entry is None:
        raise DeploymentRecoveryError(
            f"Missing proposed file record: {relative_path}"
        )

    old_record = (
        previous_entry["record"]
        if previous_entry is not None
        else None
    )
    new_record = proposed_entry["record"]

    result = {
        "phase": journal["phase"],
        "operation": action["action"],
        "path": relative_path,
        "state": None,
        "matches_original": False,
        "matches_proposed": False,
    }

    try:
        status, destination = file_location(
            destination_root,
            relative_path,
        )
    except OSError:
        result["state"] = "unreadable"
        return result

    if status == "missing":
        result["state"] = "missing"
        return result

    if status == "unsafe":
        result["state"] = "unsafe"
        return result

    try:
        if old_record is not None:
            result["matches_original"] = matches_record(
                destination,
                old_record,
            )

        result["matches_proposed"] = matches_record(
            destination,
            new_record,
        )

    except OSError:
        result["state"] = "unreadable"
        return result

    old_matches = result["matches_original"]
    new_matches = result["matches_proposed"]

    if old_matches and new_matches:
        result["state"] = "indistinguishable"
    elif new_matches:
        result["state"] = "proposed"
    elif old_matches:
        result["state"] = "original"
    else:
        result["state"] = "unexpected"

    return result


def _inspect_persistent_manifest(
    project_root,
    source,
    destination_root,
    journal,
):
    """Identify the current ownership record without writing state."""
    relative_path = manifest_path(
        project_root, source
    ).relative_to(project_root).as_posix()

    try:
        location, path = file_location(project_root, relative_path)
    except OSError:
        return "unreadable", "unreadable"

    if location == "unsafe":
        return location, "unsafe"

    try:
        if location == "missing":
            current = new_manifest(source, destination_root)
        else:
            with path.open("r", encoding="utf-8") as input_file:
                current = json.load(input_file)

            validate_manifest(current, source, destination_root)

    except OSError:
        return location, "unreadable"
    except (ValueError, DeploymentManifestError):
        return location, "invalid"

    original = current == journal["existing_manifest"]
    proposed = current == journal["proposed_manifest"]

    if original and proposed:
        state = "both"
    elif original:
        state = "original"
    elif proposed:
        state = "proposed"
    else:
        state = "unexpected"

    return location, state


def reconcile_transaction_recovery(
    project_root,
    source,
    destination_root,
    workspace,
):
    """Compare journal intent, destination content and persistent ownership.

    Reports observed consistency only; never authorises writes, changes
    journal phase or removes recovery information.
    """
    journal = load_transaction_journal(
        source, destination_root, workspace
    )
    return _reconcile_journal(
        project_root, source, destination_root, journal
    )


def _reconcile_journal(project_root, source, destination_root, journal):
    """Reconcile an already loaded transaction journal."""
    result = _inspect_journal_destination(journal, destination_root)

    location, manifest_state = _inspect_persistent_manifest(
        project_root, source, destination_root, journal
    )
    result["manifest_location"] = location
    result["manifest_state"] = manifest_state

    operation = result["operation"]
    state = result["state"]

    before = (
        (operation == "add" and state == "missing")
        or (operation == "replace" and state == "original")
    )
    after = (
        state == "proposed"
        or (operation == "add" and state == "indistinguishable")
    )

    if result["phase"] == "committed":
        reconciliation = (
            "consistent"
            if after and manifest_state in ("proposed", "both")
            else "investigate"
        )
    elif before and manifest_state in ("original", "both"):
        reconciliation = "not_applied"
    elif after and result["phase"] != "prepared":
        if manifest_state in ("proposed", "both"):
            reconciliation = "consistent"
        elif manifest_state == "original":
            reconciliation = "ownership_pending"
        else:
            reconciliation = "investigate"
    else:
        reconciliation = "investigate"

    result["reconciliation"] = reconciliation
    return result


def finalise_transaction(
    project_root,
    source,
    destination_root,
    workspace,
):
    """Persist verified ownership before marking a transaction committed.

    Safe to retry after an interrupted manifest or journal write.
    Does not modify DatRoot or delete any recovery information.
    Requires exclusive access by the caller; locking is not implemented.
    """
    project_root = Path(project_root)
    ownership_path = manifest_path(project_root, source).resolve()

    if (
        ownership_path.is_relative_to(Path(destination_root).resolve())
        or ownership_path.is_relative_to(Path(workspace).resolve())
    ):
        raise DeploymentRecoveryError(
            "Ownership manifest must be outside DatRoot and the workspace."
        )

    if not project_root.is_dir():
        raise DeploymentRecoveryError("Project root does not exist.")

    journal = load_transaction_journal(
        source, destination_root, workspace
    )

    result = _reconcile_journal(
        project_root, source, destination_root, journal
    )

    if journal["phase"] == "committed":
        if result["reconciliation"] == "consistent":
            return journal

        raise DeploymentRecoveryError(
            "Committed transaction no longer matches recorded ownership."
        )

    if (
        journal["phase"] not in ("applying", "recovery_required")
        or result["reconciliation"] not in (
            "ownership_pending", "consistent"
        )
    ):
        raise DeploymentRecoveryError(
            f"Transaction cannot be finalised: {result['reconciliation']}"
        )

    # Check that the recorded intention has not changed.
    if load_transaction_journal(
        source, destination_root, workspace
    ) != journal:
        raise DeploymentRecoveryError(
            "Transaction journal changed during finalisation."
        )

    if result["reconciliation"] == "ownership_pending":
        try:
            save_manifest(
                project_root,
                source,
                destination_root,
                journal["proposed_manifest"],
            )
        except OSError as exc:
            raise DeploymentRecoveryError(
                "Unable to persist transaction ownership."
            ) from exc

    # Do not mark the journal committed merely because saving returned.
    # Verify the actual DAT and persistent ownership again.
    result = _reconcile_journal(
        project_root, source, destination_root, journal
    )

    if (
        result["reconciliation"] != "consistent"
        or result["manifest_location"] != "file"
    ):
        raise DeploymentRecoveryError(
            "Transaction is not consistent after ownership persistence."
        )

    if load_transaction_journal(
        source, destination_root, workspace
    ) != journal:
        raise DeploymentRecoveryError(
            "Transaction journal changed during finalisation."
        )

    updated = {**journal, "phase": "committed"}
    validate_journal(updated, source, destination_root)

    write_journal_update(
        journal_path(destination_root, workspace), updated
    )

    return updated
