"""Persistent intent journal for prepared DAT deployments.

Records validated transaction intentions before filesystem changes.
Does not execute, recover or update deployment operations.
"""

import copy
import json
import os
import stat
from pathlib import Path

from .deployment_manifest import (
    normalise_root,
    validate_manifest,
)
from .deployment_plan import flatten_collections
from .deployment_preflight import verify_prepared_transaction
from .deployment_transaction import check_workspace


SCHEMA = "dat-curator.transaction.v1"
JOURNAL_FILENAME = "transaction.json"
REPARSE_POINT = 0x400


class DeploymentJournalError(Exception):
    """Raised when a transaction journal is invalid or unavailable."""


def journal_path(destination_root, workspace):
    """Locate the journal in a workspace separate from DatRoot."""
    root = Path(destination_root).resolve()
    workspace = check_workspace(root, workspace)

    if root.is_relative_to(workspace):
        raise DeploymentJournalError(
            "DatRoot must not be inside the transaction workspace."
        )

    return workspace / JOURNAL_FILENAME


def validate_journal(journal, source, destination_root):
    """Validate a recorded single-file transaction intention."""
    if not isinstance(journal, dict):
        raise DeploymentJournalError(
            "Transaction journal must be a JSON object."
        )

    if journal.get("schema") != SCHEMA:
        raise DeploymentJournalError(
            "Unrecognised transaction journal schema."
        )

    if journal.get("phase") != "prepared":
        raise DeploymentJournalError(
            "Unsupported transaction journal phase."
        )

    if journal.get("source") != source:
        raise DeploymentJournalError(
            "Transaction journal belongs to another source."
        )

    if journal.get("destination_root") != normalise_root(
        destination_root
    ):
        raise DeploymentJournalError(
            "Transaction journal belongs to another DatRoot."
        )

    old = journal.get("existing_manifest")
    proposed = journal.get("proposed_manifest")

    validate_manifest(old, source, destination_root)
    validate_manifest(proposed, source, destination_root)

    actions = journal.get("actions")

    if not isinstance(actions, list) or len(actions) != 1:
        raise DeploymentJournalError(
            "Journal must describe exactly one operation."
        )

    action = actions[0]

    if not isinstance(action, dict):
        raise DeploymentJournalError(
            "Invalid transaction operation."
        )

    if set(action) != {"path", "collection", "action", "reason"}:
        raise DeploymentJournalError(
            "Unexpected transaction operation fields."
        )

    operation = action["action"]
    relative_path = action["path"]

    if operation not in ("add", "replace"):
        raise DeploymentJournalError(
            "Journal operation is not yet supported."
        )

    if not isinstance(relative_path, str):
        raise DeploymentJournalError(
            "Invalid transaction destination."
        )

    if not isinstance(action["reason"], str):
        raise DeploymentJournalError(
            "Invalid transaction operation reason."
        )

    previous_files = flatten_collections(old)
    proposed_files = flatten_collections(proposed)

    key = relative_path.casefold()
    new_entry = proposed_files.get(key)
    old_entry = previous_files.get(key)

    if new_entry is None:
        raise DeploymentJournalError(
            "Journal destination has no proposed ownership."
        )

    if (
        new_entry["record"]["path"] != relative_path
        or new_entry["collection"] != action["collection"]
    ):
        raise DeploymentJournalError(
            "Journal operation differs from proposed ownership."
        )

    if operation == "replace":
        if (
            old_entry is None
            or old_entry["record"]["path"] != relative_path
        ):
            raise DeploymentJournalError(
                "Replacement has no matching previous ownership."
            )

    if operation == "add" and old_entry is not None:
        # An addition can restore a previously owned but missing file.
        # Its previous filename spelling must nevertheless match.
        if old_entry["record"]["path"] != relative_path:
            raise DeploymentJournalError(
                "Addition changes previous filename spelling."
            )

    return journal


def create_transaction_journal(
    existing_manifest,
    proposed_manifest,
    actions,
    source,
    destination_root,
    workspace,
):
    """Create a prepared journal, refusing to overwrite an existing one.

    All transaction inputs must pass preflight before journal creation.
    """
    path = journal_path(destination_root, workspace)

    verified_actions = verify_prepared_transaction(
        existing_manifest,
        proposed_manifest,
        actions,
        source,
        destination_root,
        workspace,
    )

    journal = {
        "schema": SCHEMA,
        "phase": "prepared",
        "source": source,
        "destination_root": normalise_root(destination_root),
        "existing_manifest": copy.deepcopy(existing_manifest),
        "proposed_manifest": copy.deepcopy(proposed_manifest),
        "actions": copy.deepcopy(verified_actions),
    }

    validate_journal(journal, source, destination_root)

    try:
        # Exclusive creation: an existing journal must never be
        # replaced or silently discarded.
        with path.open("x", encoding="utf-8") as output:
            json.dump(
                journal,
                output,
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())

    except OSError as exc:
        raise DeploymentJournalError(
            f"Unable to create transaction journal: {path}"
        ) from exc

    return journal


def load_transaction_journal(
    source,
    destination_root,
    workspace,
):
    """Load an existing journal without changing its recorded phase."""
    path = journal_path(destination_root, workspace)

    try:
        info = path.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & REPARSE_POINT
        ):
            raise DeploymentJournalError(
                f"Unsafe transaction journal: {path}"
            )

        with path.open("r", encoding="utf-8") as input_file:
            journal = json.load(input_file)

    except (OSError, ValueError) as exc:
        raise DeploymentJournalError(
            f"Unable to read transaction journal: {path}"
        ) from exc

    return validate_journal(
        journal,
        source,
        destination_root,
    )
