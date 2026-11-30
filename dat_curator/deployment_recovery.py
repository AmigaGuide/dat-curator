"""Read-only classification of interrupted DAT deployment transactions.

Compares the destination file against the original and proposed
ownership records stored in a persistent transaction journal.

Never modifies DatRoot, transaction workspaces or ownership manifests.
"""

from .deployment_journal import load_transaction_journal
from .deployment_plan import (
    file_location,
    flatten_collections,
    matches_record,
)


class DeploymentRecoveryError(Exception):
    """Raised when a recovery transaction cannot be classified."""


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
