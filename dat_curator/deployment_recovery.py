"""Inspect, reconcile, finalise and roll back recorded DAT deployments.

Inspection and reconciliation are read-only. Explicit finalisation
and rollback coordinate ownership and journal updates. Rollback may
restore or remove a verified transaction destination; neither operation
deletes recovery information.
"""

import json
import os
import shutil
import tempfile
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
from .deployment_execute import require_directory
from .deployment_plan import (
    file_location,
    flatten_collections,
    matches_record,
)


class DeploymentRecoveryError(Exception):
    """Raised when a deployment recovery operation cannot proceed."""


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

    For multiple destinations, the result contains a files list and
    a summary state: original, proposed, indistinguishable, mixed or
    unexpected. The phase is reported separately from observed content.
    """
    journal = load_transaction_journal(
        source,
        destination_root,
        workspace,
    )

    return _inspect_journal_destination(journal, destination_root)


def _file_progress(result):
    """Return whether one file matches its before and after states."""
    operation = result["operation"]
    state = result["state"]

    if operation == "unchanged":
        matches = state == "indistinguishable"
        return matches, matches

    if operation == "add":
        return (
            state == "missing",
            state in ("proposed", "indistinguishable"),
        )

    if operation == "replace":
        return state == "original", state == "proposed"

    return False, False


def _transaction_progress(files):
    """Report all-before, all-after and whether every file is understood."""
    states = [_file_progress(item) for item in files]

    return (
        all(before for before, after in states),
        all(after for before, after in states),
        all(before or after for before, after in states),
    )


def _inspect_journal_destination(journal, destination_root):
    """Inspect all journalled destinations, retaining single-file results."""
    previous_files = flatten_collections(journal["existing_manifest"])
    proposed_files = flatten_collections(journal["proposed_manifest"])

    files = [
        _inspect_action(
            journal["phase"],
            action,
            destination_root,
            previous_files,
            proposed_files,
        )
        for action in journal["actions"]
    ]

    if len(files) == 1:
        return files[0]

    before, after, known = _transaction_progress(files)

    if before and after:
        state = "indistinguishable"
    elif before:
        state = "original"
    elif after:
        state = "proposed"
    elif known:
        state = "mixed"
    else:
        state = "unexpected"

    return {
        "phase": journal["phase"],
        "operation": "multiple",
        "state": state,
        "files": files,
    }


def _inspect_action(
    phase,
    action,
    destination_root,
    previous_files,
    proposed_files,
):
    """Classify one destination against its journalled file records."""
    relative_path = action["path"]
    key = relative_path.casefold()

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
        "phase": phase,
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

    files = result.get("files", [result])
    before, after, known = _transaction_progress(files)
    phase = result["phase"]

    if phase in ("rolling_back", "rolled_back"):
        if before and manifest_state in ("original", "both"):
            reconciliation = "rollback_consistent"

        elif (
            phase == "rolling_back"
            and known
            and manifest_state in ("original", "proposed", "both")
        ):
            reconciliation = "rollback_pending"

        else:
            reconciliation = "investigate"

    elif phase == "committed":
        reconciliation = (
            "consistent"
            if after and manifest_state in ("proposed", "both")
            else "investigate"
        )

    elif phase == "prepared":
        reconciliation = (
            "not_applied"
            if before and manifest_state in ("original", "both")
            else "investigate"
        )

    elif after:
        if manifest_state in ("proposed", "both"):
            reconciliation = "consistent"
        elif manifest_state == "original":
            reconciliation = "ownership_pending"
        else:
            reconciliation = "investigate"

    elif before and manifest_state in ("original", "both"):
        reconciliation = "not_applied"

    elif known and manifest_state in ("original", "both"):
        reconciliation = "partially_applied"

    else:
        reconciliation = "investigate"

    result["reconciliation"] = reconciliation
    return result


def _check_recovery_project(
    project_root,
    source,
    destination_root,
    workspace,
):
    """Keep persistent ownership separate from the transaction and DatRoot."""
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

    return project_root


def _require_single_file_recovery(journal):
    """Prevent batch journals from reaching the legacy mutation functions."""
    actions = journal["actions"]

    if (
        len(actions) != 1
        or actions[0]["action"] not in ("add", "replace")
    ):
        raise DeploymentRecoveryError(
            "Multi-file or unchanged-only recovery is not yet enabled."
        )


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
    project_root = _check_recovery_project(
        project_root, source, destination_root, workspace
    )

    journal = load_transaction_journal(
        source, destination_root, workspace
    )
    _require_single_file_recovery(journal)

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


def _verified_rollback_backup(workspace, journal):
    """Locate and verify the original DAT snapshot for a replacement."""
    relative = journal["actions"][0]["path"]
    original = flatten_collections(
        journal["existing_manifest"]
    )[relative.casefold()]["record"]

    try:
        status, backup = file_location(workspace, f"backups/{relative}")
        verified = status == "file" and matches_record(backup, original)
    except OSError as exc:
        raise DeploymentRecoveryError(
            f"Unable to verify recovery backup: {relative}"
        ) from exc

    if not verified:
        raise DeploymentRecoveryError(
            f"Missing, unsafe or changed recovery backup: {relative}"
        )

    return backup, original


def _check_rollback_progress(
    project_root,
    source,
    root,
    workspace,
    journal,
):
    """Recheck journal identity, destination and ownership during rollback."""
    require_directory(Path(root))
    require_directory(Path(workspace))

    if load_transaction_journal(source, root, workspace) != journal:
        raise DeploymentRecoveryError(
            "Transaction journal changed during rollback."
        )

    result = _reconcile_journal(project_root, source, root, journal)

    if result["reconciliation"] not in (
        "rollback_pending", "rollback_consistent"
    ):
        raise DeploymentRecoveryError(
            f"Rollback requires investigation: {result['state']}"
        )

    return result


def _restore_rollback_backup(
    project_root,
    source,
    root,
    workspace,
    journal,
):
    """Prepare a verified sibling file before replacing proposed content."""
    backup, original = _verified_rollback_backup(workspace, journal)
    destination = Path(root).joinpath(*original["path"].split("/"))
    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination.parent,
            prefix=".dat-curator-rollback-",
            suffix=".tmp",
            delete=False,
        ) as output:
            temporary = Path(output.name)

            with backup.open("rb") as input_file:
                shutil.copyfileobj(input_file, output, 1024 * 1024)

            output.flush()
            os.fsync(output.fileno())

        if not matches_record(temporary, original):
            raise DeploymentRecoveryError(
                "Recovery copy does not match original ownership."
            )

        result = _check_rollback_progress(
            project_root, source, root, workspace, journal
        )

        if result["state"] != "proposed":
            raise DeploymentRecoveryError(
                "Destination changed before rollback replacement."
            )

        os.replace(temporary, destination)
        temporary = None

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def rollback_transaction(
    project_root,
    source,
    destination_root,
    workspace,
):
    """Explicitly undo an uncommitted single-file deployment.

    Requires exclusive access and a trusted transaction workspace.
    Never rolls back committed transactions or changes unexpected files.
    Retains the journal, staging and recovery snapshots.
    """
    project_root = _check_recovery_project(
        project_root, source, destination_root, workspace
    )

    root = Path(destination_root)
    workspace = Path(workspace)

    require_directory(root)
    require_directory(workspace)

    journal = load_transaction_journal(source, root, workspace)
    _require_single_file_recovery(journal)
    result = _reconcile_journal(project_root, source, root, journal)
    phase = journal["phase"]

    if phase == "rolled_back":
        if result["reconciliation"] == "rollback_consistent":
            return journal

        raise DeploymentRecoveryError(
            "Rolled-back transaction no longer matches original state."
        )

    if phase in ("applying", "recovery_required"):
        if result["reconciliation"] not in (
            "not_applied", "ownership_pending", "consistent"
        ):
            raise DeploymentRecoveryError(
                "Transaction cannot safely begin rollback."
            )

        # Verify the necessary backup before recording rollback intent.
        if result["operation"] == "replace" and result["state"] == "proposed":
            _verified_rollback_backup(workspace, journal)

        if load_transaction_journal(source, root, workspace) != journal:
            raise DeploymentRecoveryError(
                "Transaction journal changed before rollback."
            )

        journal = {**journal, "phase": "rolling_back"}

        validate_journal(journal, source, root)
        write_journal_update(journal_path(root, workspace), journal)

    elif phase != "rolling_back":
        raise DeploymentRecoveryError(
            f"Rollback is not permitted from phase: {phase}"
        )

    result = _check_rollback_progress(
        project_root, source, root, workspace, journal
    )

    before_state = (
        "missing" if result["operation"] == "add" else "original"
    )

    try:
        if result["state"] != before_state:
            if result["operation"] == "replace":
                _restore_rollback_backup(
                    project_root, source, root, workspace, journal
                )
            else:
                # Only verified proposed content may be removed.
                destination = root.joinpath(*result["path"].split("/"))
                destination.unlink()

        result = _check_rollback_progress(
            project_root, source, root, workspace, journal
        )

        if result["state"] != before_state:
            raise DeploymentRecoveryError(
                "Original filesystem state was not restored."
            )

        if result["manifest_state"] == "proposed":
            save_manifest(
                project_root, source, root, journal["existing_manifest"]
            )

    except OSError as exc:
        raise DeploymentRecoveryError(
            "Unable to complete rollback; recovery information retained."
        ) from exc

    result = _check_rollback_progress(
        project_root, source, root, workspace, journal
    )

    if result["reconciliation"] != "rollback_consistent":
        raise DeploymentRecoveryError(
            "Original deployment and ownership do not agree."
        )

    updated = {**journal, "phase": "rolled_back"}

    validate_journal(updated, source, root)
    write_journal_update(journal_path(root, workspace), updated)

    return updated
