"""Apply, inspect, reconcile, finalise and roll back recorded DAT deployments.

Inspection and reconciliation are read-only. Explicit application,
finalisation and rollback act on verified journalled destinations.
Unfinished recovery information and terminal journals are retained.
"""

import errno
import json
import os
import shutil
import tempfile
from pathlib import Path

from .logger import FileProgress
from .deployment_manifest import (
    DeploymentManifestError,
    manifest_path,
    new_manifest,
    save_manifest,
    validate_manifest,
)
from .deployment_journal import (
    create_transaction_journal,
    create_transaction_workspace,
    journal_path,
    load_transaction_journal,
    prune_terminal_payloads,
    transition_transaction_journal,
    validate_journal,
    write_journal_update,
)
from .deployment_execute import (
    apply_verified_addition,
    apply_verified_replacement,
    apply_verified_removal,
    DeploymentExecutionError,
    require_directory,
    ensure_safe_parents,
)
from .deployment_preflight import require_matching_file
from .deployment_transaction import stage_zip_files, stage_plain_dat, snapshot_owned_files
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

    if operation == "remove":
        return state == "original", state == "missing"

    if operation == "missing":
        matches = state == "missing"
        return matches, matches

    return False, False


def _transaction_progress(files):
    """Report all-before, all-after and whether every file is understood."""
    states = [_file_progress(item) for item in files]

    return (
        all(before for before, after in states),
        all(after for before, after in states),
        all(before or after for before, after in states),
    )


def _inspect_journal_destination(journal, destination_root, *, emit=None):
    """Inspect all journalled destinations, retaining single-file results."""
    previous_files = flatten_collections(journal["existing_manifest"])
    proposed_files = flatten_collections(journal["proposed_manifest"])

    progress = FileProgress(emit, f"{journal['source']}: Checking transaction destinations",
                            len(journal["actions"]))
    files = []
    for action in journal["actions"]:
        files.append(_inspect_action(
            journal["phase"],
            action,
            destination_root,
            previous_files,
            proposed_files, emit=emit,
        ))
        progress.advance()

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
    *, emit=None,
):
    """Classify one destination against its journalled file records."""
    relative_path = action["path"]
    key = relative_path.casefold()

    previous_entry = previous_files.get(key)
    proposed_entry = proposed_files.get(key)

    if proposed_entry is None and action["action"] not in ("remove", "missing"):
        raise DeploymentRecoveryError(
            f"Missing proposed file record: {relative_path}"
        )

    old_record = (
        previous_entry["record"]
        if previous_entry is not None
        else None
    )
    new_record = (
        proposed_entry["record"]
        if proposed_entry is not None
        else None
    )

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
        if action["action"] == "remove":
            # Empty deployment directories may be pruned after a
            # successful commit. Before commitment, a missing parent
            # still indicates an unexpected filesystem change.
            try:
                if phase == "committed":
                    require_directory(Path(destination_root))
                else:
                    require_directory(destination.parent)
            except DeploymentExecutionError:
                result["state"] = "unexpected"
                return result

        result["state"] = "missing"
        return result

    if status == "unsafe":
        result["state"] = "unsafe"
        return result

    try:
        if old_record is not None:
            result["matches_original"] = matches_record(
                destination,
                old_record, emit=emit, description="Checking original DAT",
            )

        if new_record is not None:
            result["matches_proposed"] = matches_record(
                destination,
                new_record, emit=emit, description="Checking proposed DAT",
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


def _reconcile_journal(project_root, source, destination_root, journal, *, emit=None):
    """Reconcile an already loaded transaction journal."""
    result = _inspect_journal_destination(journal, destination_root, emit=emit)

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


def _check_transaction_intent(project_root, source, root, workspace, journal,
                              allowed_manifest_states):
    """Confirm journal identity and ownership before an individual operation."""
    require_directory(Path(root))
    require_directory(Path(workspace))

    if load_transaction_journal(source, root, workspace) != journal:
        raise DeploymentRecoveryError("Transaction journal changed.")

    _, state = _inspect_persistent_manifest(
        project_root, source, root, journal
    )

    if state not in allowed_manifest_states:
        raise DeploymentRecoveryError(
            f"Unexpected persistent ownership state: {state}"
        )


def apply_transaction(project_root, source, destination_root, workspace, *, emit=None):
    """Apply or resume a verified batch without persisting ownership.

    Caller must hold the project deployment lock throughout the lifecycle.
    Already-applied and unchanged DATs are not rewritten.
    """
    project_root = _check_recovery_project(
        project_root, source, destination_root, workspace
    )
    root = Path(destination_root)
    workspace = Path(workspace)
    require_directory(root)
    require_directory(workspace)

    journal = load_transaction_journal(source, root, workspace)
    result = _reconcile_journal(project_root, source, root, journal, emit=emit)

    if journal["phase"] == "prepared":
        if result["reconciliation"] != "not_applied":
            raise DeploymentRecoveryError("Prepared transaction is inconsistent.")

        journal = transition_transaction_journal(
            source, root, workspace, "prepared", "applying"
        )
        result = _reconcile_journal(project_root, source, root, journal, emit=emit)

    if journal["phase"] not in ("applying", "recovery_required"):
        raise DeploymentRecoveryError("Transaction cannot be applied in this phase.")

    if result["reconciliation"] in ("ownership_pending", "consistent"):
        return journal

    if result["reconciliation"] not in ("not_applied", "partially_applied"):
        raise DeploymentRecoveryError("Deployment requires investigation.")

    old_files = flatten_collections(journal["existing_manifest"])
    new_files = flatten_collections(journal["proposed_manifest"])
    files = result.get("files", [result])
    pending = []

    # Verify all outstanding staging and required backups before changing
    # another DAT, including backups for operations already applied.
    progress = FileProgress(emit, f"{source}: Verifying staged DATs and backups", len(files))
    for action, item in zip(journal["actions"], files):
        relative = action["path"]
        key = relative.casefold()
        _, after = _file_progress(item)

        if action["action"] in ("replace", "remove"):
            require_matching_file(
                workspace, f"backups/{relative}",
                old_files[key]["record"], "Recovery snapshot", emit=emit,
            )

        if not after:
            if action["action"] in ("add", "replace"):
                require_matching_file(
                    workspace, f"staged/{relative}",
                    new_files[key]["record"], "Staged DAT", emit=emit,
                )

            pending.append(action)
        progress.advance()

    progress = FileProgress(emit, f"{source}: Applying DAT changes", len(pending))
    for action in pending:
        _check_transaction_intent(
            project_root, source, root, workspace, journal,
            ("original", "both"),
        )
        item = _inspect_action(
            journal["phase"], action, root, old_files, new_files, emit=emit
        )
        before, after = _file_progress(item)

        if not before or after:
            raise DeploymentRecoveryError(
                f"Pending destination changed: {action['path']}"
            )

        relative = action["path"]
        key = relative.casefold()

        if action["action"] == "add":
            apply_verified_addition(
                relative, new_files[key]["record"], root, workspace, emit=emit
            )
        elif action["action"] == "replace":
            apply_verified_replacement(
                relative, old_files[key]["record"],
                new_files[key]["record"], root, workspace, emit=emit
            )
        elif action["action"] == "remove":
            apply_verified_removal(
                relative, old_files[key]["record"], root, workspace, emit=emit
            )
        else:
            raise DeploymentRecoveryError("Unexpected pending operation.")
        progress.advance()

    _check_transaction_intent(
        project_root, source, root, workspace, journal, ("original", "both")
    )
    result = _reconcile_journal(project_root, source, root, journal, emit=emit)

    if result["reconciliation"] not in ("ownership_pending", "consistent"):
        raise DeploymentRecoveryError("Deployment did not reach proposed state.")

    return journal


def finalise_transaction(
    project_root,
    source,
    destination_root,
    workspace,
    *, emit=None,
):
    """Persist verified ownership before marking a transaction committed.

    Safe to retry after an interrupted manifest or journal write.
    Does not modify DatRoot or delete any recovery information.
    Caller must hold the project deployment lock.
    """
    project_root = _check_recovery_project(
        project_root, source, destination_root, workspace
    )

    require_directory(Path(destination_root))
    require_directory(Path(workspace))

    journal = load_transaction_journal(
        source, destination_root, workspace
    )

    result = _reconcile_journal(
        project_root, source, destination_root, journal, emit=emit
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
        project_root, source, destination_root, journal, emit=emit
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


def _verified_rollback_backup(workspace, journal, relative):
    """Locate and verify the original DAT snapshot for recovery."""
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


def _verify_rollback_backups(workspace, journal, result):
    """Verify every backup needed before beginning or resuming rollback."""
    for item in result.get("files", [result]):
        if (
            (item["operation"] == "replace" and item["state"] == "proposed")
            or (item["operation"] == "remove" and item["state"] == "missing")
        ):
            _verified_rollback_backup(workspace, journal, item["path"])


def _check_rollback_file(project_root, source, root, workspace, journal, action):
    """Recheck one applied destination before undoing it."""
    _check_transaction_intent(
        project_root, source, root, workspace, journal,
        ("original", "proposed", "both"),
    )
    item = _inspect_action(
        journal["phase"], action, root,
        flatten_collections(journal["existing_manifest"]),
        flatten_collections(journal["proposed_manifest"]),
    )
    before, after = _file_progress(item)

    if before or not after:
        raise DeploymentRecoveryError(
            f"Destination changed before rollback: {action['path']}"
        )


def _restore_rollback_backup(
    project_root,
    source,
    root,
    workspace,
    journal,
    action,
):
    """Prepare a verified sibling file before replacing proposed content."""
    backup, original = _verified_rollback_backup(
        workspace, journal, action["path"]
    )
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

        _check_rollback_file(
            project_root, source, root, workspace, journal, action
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
    """Explicitly undo an uncommitted deployment.

    Caller must hold the project deployment lock; workspace must be trusted.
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
            "not_applied", "partially_applied", "ownership_pending", "consistent"
        ):
            raise DeploymentRecoveryError(
                "Transaction cannot safely begin rollback."
            )

        # Verify every necessary backup before recording rollback intent.
        _verify_rollback_backups(workspace, journal, result)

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

    _verify_rollback_backups(workspace, journal, result)
    files = result.get("files", [result])

    try:
        # Undo applied operations in reverse deployment order.
        for action, item in reversed(list(zip(journal["actions"], files))):
            before, _ = _file_progress(item)

            if before:
                continue

            _check_rollback_file(
                project_root, source, root, workspace, journal, action
            )

            if action["action"] == "replace":
                _restore_rollback_backup(
                    project_root, source, root, workspace, journal, action
                )
            elif action["action"] == "add":
                destination = root.joinpath(*action["path"].split("/"))
                destination.unlink()
            elif action["action"] == "remove":
                _, original = _verified_rollback_backup(
                    workspace, journal, action["path"]
                )
                apply_verified_addition(
                    action["path"], original, root, workspace,
                    from_backup=True,
                )
            else:
                raise DeploymentRecoveryError("Unexpected rollback operation.")

        result = _check_rollback_progress(
            project_root, source, root, workspace, journal
        )

        before, _, _ = _transaction_progress(result.get("files", [result]))

        if not before:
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


def _prune_committed_dat_directories(root, journal, emit):
    """Best-effort removal of empty folders vacated by verified DAT removals.

    Caller holds the deployment lock and has just committed the transaction.
    Never scan DatRoot for empty folders or remove an entire directory tree.
    The source root and every parent of a proposed owned DAT are protected.
    """
    def report(message):
        try:
            emit(message)
        except Exception:
            # Housekeeping must not turn a committed deployment into a failure.
            pass

    try:
        if journal["phase"] != "committed" or journal.get("removals_approved") is not True:
            return
        root = Path(root)
        validate_journal(journal, journal["source"], root)

        def parent_names(relative):
            parts = relative.split("/")
            return ("/".join(parts[:depth]) for depth in range(1, len(parts)))

        protected = {
            directory.casefold()
            for item in flatten_collections(journal["proposed_manifest"]).values()
            for directory in parent_names(item["record"]["path"])
        }
        candidates = {}
        for action in journal["actions"]:
            # A "missing" action relinquishes ownership but removes no DAT.
            if action["action"] == "remove":
                for directory in parent_names(action["path"]):
                    key = directory.casefold()
                    if key not in protected:
                        candidates.setdefault(key, directory)

        for relative in sorted(
            candidates.values(), key=lambda name: (-name.count("/"), name.casefold())
        ):
            directory = root.joinpath(*relative.split("/"))
            try:
                # Recheck the entire path without following symlinks/junctions.
                for ancestor in (*reversed(directory.parents), directory):
                    require_directory(ancestor)
                # rmdir refuses non-empty directories, including ones holding
                # unowned files or unrelated child directories.
                directory.rmdir()
            except (OSError, DeploymentExecutionError) as error:
                if (
                    getattr(error, "errno", None) in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT)
                    or getattr(error, "winerror", None) == 145
                ):
                    continue
                report(f"Warning: retained deployment folder {relative}: {error}")
            else:
                report(f"Removed empty deployment folder: {relative}")
    except Exception as error:
        report(f"Warning: deployment folder cleanup incomplete: {error}")


def _reclaim_terminal_transaction(project_root, source, workspace, emit):
    """Best-effort cleanup after successful terminal journal persistence.

    Caller holds the deployment lock. Cleanup must not change the outcome
    of a completed deployment or prevent subsequent handoffs.
    """
    try:
        result = prune_terminal_payloads(
            project_root, source, workspace.name, dry_run=False, emit=emit
        )
        message = (
            f"{source}: reclaimed {result['bytes']:,} bytes of transaction payload; "
            "historical journal retained."
        )
    except Exception as error:
        message = (
            f"Warning: {source} transaction payload cleanup incomplete: "
            f"{error or type(error).__name__}. Terminal journal retained; "
            "retry later with recovery prune --apply."
        )
    try:
        emit(message)
    except Exception:
        # Reporting a housekeeping result must not fail a committed deployment.
        pass


def deploy_zip_transaction(
    project_root, source, destination_root, datroot_parent,
    transaction_root, existing, proposed, actions, archives, logger,
    *, removals_approved=False, inner_files=None, dat_folders=None, flat_dats=(), flat_members=None,
):
    """Stage, journal, apply and finalise an approved ZIP deployment.

    Caller holds the deployment lock, checks source-specific acquisition
    and removal approval, and supplies collection -> (ZIP, prefix).
    Optional inner_files or dat_folders select members for a collection.
    flat_dats selects one flattened DAT/XML member or a plain DAT/XML file.
    flat_members selects an exact full ZIP member path and flattens its basename.
    No workspace is created for an unchanged deployment.
    """
    if any(action["action"] == "conflict" for action in actions):
        raise DeploymentRecoveryError("Deployment contains unresolved conflicts.")

    if any(action["action"] in ("remove", "missing") for action in actions):
        if removals_approved is not True:
            raise DeploymentRecoveryError("Removal approval is required.")

    if existing == proposed and all(
        action["action"] == "unchanged" for action in actions
    ):
        logger.log(f"{source} deployment is already current.")
        return None

    root = Path(destination_root)
    parent = Path(datroot_parent)
    ensure_safe_parents(parent, root.relative_to(parent).as_posix() + "/placeholder")

    workspace = create_transaction_workspace(transaction_root, source)
    logger.log(f"Transaction workspace: {workspace}")

    changed = {
        action["collection"] for action in actions
        if action["action"] in ("add", "replace")
    }
    progress = FileProgress(logger.log, f"{source}: Staging and verifying DATs",
                            sum(len(proposed["collections"][name]["files"]) for name in changed))
    for name in sorted(changed):
        zip_path, prefix = archives[name]
        records = proposed["collections"][name]["files"]
        if name in flat_dats and Path(zip_path).suffix.casefold() in (".dat", ".xml"):
            stage_plain_dat(zip_path, prefix, records, root, workspace, emit=logger.log)
            progress.advance()
        else:
            stage_zip_files(
                zip_path, prefix, records, root, workspace,
                inner_file=(inner_files or {}).get(name),
                dat_folder=(dat_folders or {}).get(name),
                flat_dat=name in flat_dats,
                flat_member=(flat_members or {}).get(name),
                on_file=progress.advance, emit=logger.log,
            )

    progress = FileProgress(logger.log, f"{source}: Backing up owned DATs",
                            sum(a["action"] in ("replace", "remove") for a in actions))
    snapshot_owned_files(existing, actions, source, root, workspace,
                         on_file=progress.advance, emit=logger.log)
    create_transaction_journal(
        existing, proposed, actions, source, root, workspace,
        removals_approved=removals_approved, emit=logger.log,
    )
    logger.report_progress(
        source=source, phase="deploying_dats", current=0, total=len(actions),
        message=f"Applying verified {source} transaction...",
    )
    apply_transaction(project_root, source, root, workspace, emit=logger.log)
    committed = finalise_transaction(project_root, source, root, workspace, emit=logger.log)
    logger.report_progress(
        source=source, phase="deploying_dats",
        current=len(actions), total=len(actions),
        message=f"{source} ownership committed.",
    )
    _prune_committed_dat_directories(root, committed, logger.log)
    _reclaim_terminal_transaction(project_root, source, workspace, logger.log)
    return workspace


def report_recovery_status(project_root, emit=print, *, on_candidate=None):
    """Report unfinished deployment state without modifying the project.

    This is an advisory snapshot intended for use while dat-curator
    is idle. Recovery actions must independently acquire the
    deployment lock and revalidate all relevant state.

    Optionally report a uniquely reconciled candidate to on_candidate.
    This callback is advisory, never permission to modify state.

    Returns True when no unfinished transactions are found.
    Returns False when recovery or investigation is required,
    or inspection cannot be completed reliably.
    """
    from collections import Counter

    from .deployment_execute import validate_deployment_root
    from .deployment_journal import find_project_recovery_blockers
    from .deployment_manifest import SOURCES
    from .yaml_utils import load_yaml

    project = Path(project_root).absolute()

    emit("Deployment recovery status")

    try:
        transaction_root = project / "data/state/transactions"
        blockers = find_project_recovery_blockers(project)

    except Exception as error:
        emit(f"Unable to inspect transaction state: {error}")
        emit("No recovery actions have been performed.")
        return False

    if not blockers:
        emit("No unfinished transactions found.")
        return True

    emit(f"Unfinished transaction entries: {len(blockers)}")

    # Configuration is only needed to reconcile a valid
    # non-terminal transaction against its configured destination.
    config = None
    config_error = None

    try:
        location, config_path = file_location(
            project,
            "config/config.yaml",
        )

        if location != "file":
            raise DeploymentRecoveryError(
                "Configuration file is missing or unsafe."
            )

        config = load_yaml(config_path)

        if not isinstance(config, dict):
            raise DeploymentRecoveryError(
                "Invalid deployment configuration."
            )

    except Exception as error:
        config_error = str(error)

    for workspace, reason in blockers:
        emit("")
        emit(
            "Workspace: "
            f"{workspace.relative_to(project).as_posix()}"
        )

        # The scanner also reports unknown sources, unsafe
        # directories, missing journals and malformed journals.
        # These must never be treated as valid transactions.
        if (
            workspace.parent.parent != transaction_root
            or workspace.parent.name not in SOURCES
            or not reason.startswith("Phase: ")
        ):
            emit(f"Investigation required: {reason}")
            continue

        source = workspace.parent.name

        emit(f"Source: {source}")
        emit(reason)

        if config_error is not None:
            emit(
                "Reconciliation unavailable: "
                f"{config_error}"
            )
            continue

        try:
            destination_root = validate_deployment_root(
                project,
                Path(config["romvault"]["datroot_parent"]),
                config["sources"][source]["romset_folder"],
            )

            journal = load_transaction_journal(
                source,
                destination_root,
                workspace,
            )

            # A concurrent operation may have changed the phase
            # since discovery. Do not present stale observations
            # as a reliable reconciliation.
            if reason != f"Phase: {journal['phase']}":
                raise DeploymentRecoveryError(
                    "Transaction phase changed during inspection."
                )

            result = reconcile_transaction_recovery(
                project,
                source,
                destination_root,
                workspace,
            )

            if result["phase"] != journal["phase"]:
                raise DeploymentRecoveryError(
                    "Transaction phase changed during reconciliation."
                )

            emit(f"Destination: {destination_root}")
            emit(
                "Reconciliation: "
                f"{result['reconciliation']}"
            )
            emit(
                "Persistent ownership: "
                f"{result['manifest_state']}"
            )

            files = result.get("files", [result])

            observations = Counter(
                (item["operation"], item["state"])
                for item in files
            )

            emit("Destination observations:")

            for (operation, state), count in sorted(
                observations.items()
            ):
                emit(f"  {operation} / {state}: {count}")

            for item in files:
                before, after = _file_progress(item)

                if not before and not after:
                    emit(
                        f"  Investigation required: "
                        f"{item['path']} ({item['state']})"
                    )

            if on_candidate is not None and len(blockers) == 1:
                on_candidate(source, workspace, destination_root, journal, result, config)

        except Exception as error:
            emit(f"Reconciliation unavailable: {error}")

    emit("")
    emit("Deployment recovery is required.")
    emit("No recovery actions have been performed.")

    return False


def _validate_recovery_action(action, phase, result, cleanup):
    """Check action eligibility against observed transaction state."""
    classification = result["reconciliation"]
    if action == "resume":
        if phase not in ("prepared", "applying", "recovery_required"):
            raise DeploymentRecoveryError(f"Cannot resume phase: {phase}")
        if classification not in (
            "not_applied", "partially_applied", "ownership_pending", "consistent",
        ):
            raise DeploymentRecoveryError(
                f"Cannot safely resume: {classification}"
            )
        files = result.get("files", [result])
        if not cleanup and any(
            item["operation"] == "remove" and not _file_progress(item)[1]
            for item in files
        ):
            raise DeploymentRecoveryError(
                "Pending owned DAT removal requires safety.allow_datroot_cleanup."
            )
    else:
        if phase not in ("applying", "recovery_required", "rolling_back"):
            raise DeploymentRecoveryError(f"Cannot roll back phase: {phase}")
        permitted = (
            ("rollback_pending", "rollback_consistent")
            if phase == "rolling_back" else
            ("not_applied", "partially_applied", "ownership_pending", "consistent")
        )
        if classification not in permitted:
            raise DeploymentRecoveryError(
                f"Cannot safely roll back: {classification}"
            )


def _valid_recovery_transaction_name(transaction):
    import re

    return isinstance(transaction, str) and re.fullmatch(
        r"txn-[a-zA-Z0-9_-]+", transaction
    ) is not None


def inspect_recovery_for_gui(project_root):
    """Return the shared read-only report and an advisory action target.

    Only one verified unfinished transaction may be offered for action.
    The locked execution path revalidates all state before confirmation.
    """
    messages = []
    target = None

    def candidate(source, workspace, root, journal, result, config):
        nonlocal target
        if not _valid_recovery_transaction_name(workspace.name):
            messages.append("Recovery actions unavailable: invalid transaction directory name.")
            return
        try:
            require_directory(root)
            cleanup = config["safety"]["allow_datroot_cleanup"]
            if type(cleanup) is not bool:
                raise DeploymentRecoveryError(
                    "safety.allow_datroot_cleanup must be boolean."
                )
        except Exception as error:
            messages.append(f"Recovery actions unavailable: {error}")
            return

        actions = []
        for action in ("resume", "rollback"):
            try:
                _validate_recovery_action(action, journal["phase"], result, cleanup)
            except DeploymentRecoveryError as error:
                messages.append(f"{action.capitalize()} unavailable: {error}")
            else:
                actions.append(action)
        if actions:
            target = (source, workspace.name, tuple(actions))
            messages.append(
                "Available actions: " + ", ".join(actions)
                + " (subject to locked verification and explicit confirmation)."
            )

    report_recovery_status(project_root, emit=messages.append, on_candidate=candidate)
    return "\n".join(messages), target


def run_recovery_action(project_root, action, source, transaction,
                        *, emit=print, confirm=input):
    """Explicitly resume or roll back one verified unfinished transaction.

    Hold the project deployment lock across confirmation and execution.
    Never start acquisition, deliver handoffs, prune archives or recover
    terminal transactions. A failed operation retains recovery evidence.
    """
    from collections import Counter

    from .deployment_execute import validate_deployment_root
    from .deployment_journal import find_unfinished_transactions
    from .deployment_manifest import SOURCES
    from .deployment_transaction import (
        deployment_lock, require_transaction_directory,
    )
    from .yaml_utils import load_yaml

    project = Path(project_root).absolute()
    started = False

    def read_configuration():
        location, path = file_location(project, "config/config.yaml")
        if location != "file":
            raise DeploymentRecoveryError("Configuration is missing or unsafe.")
        config = load_yaml(path)
        root = validate_deployment_root(
            project, Path(config["romvault"]["datroot_parent"]),
            config["sources"][source]["romset_folder"],
        )
        require_directory(root)
        cleanup = config["safety"]["allow_datroot_cleanup"]
        if type(cleanup) is not bool:
            raise DeploymentRecoveryError(
                "safety.allow_datroot_cleanup must be boolean."
            )
        return root, cleanup

    def inspect_locked(transaction_root, workspace, root, cleanup):
        blockers = find_unfinished_transactions(transaction_root)
        if len(blockers) != 1 or blockers[0][0] != workspace:
            raise DeploymentRecoveryError(
                "Recovery requires exactly one unfinished transaction, "
                "matching the requested source and transaction."
            )
        journal = load_transaction_journal(source, root, workspace)
        phase = journal["phase"]
        if blockers[0][1] != f"Phase: {phase}":
            raise DeploymentRecoveryError("Unverifiable transaction state.")

        result = _reconcile_journal(project, source, root, journal)
        _validate_recovery_action(action, phase, result, cleanup)

        return journal, result

    try:
        if action not in ("resume", "rollback") or source not in SOURCES:
            raise DeploymentRecoveryError("Unsupported recovery action or source.")
        if not _valid_recovery_transaction_name(transaction):
            raise DeploymentRecoveryError("Invalid transaction directory name.")

        # Do not initialise a missing project or follow unsafe directories.
        current = require_transaction_directory(project)
        for part in ("data", "state", "transactions", source, transaction):
            current = require_transaction_directory(current / part)
        workspace = current
        root, cleanup = read_configuration()

        with deployment_lock(project, root) as transaction_root:
            workspace = transaction_root / source / transaction
            if read_configuration() != (root, cleanup):
                raise DeploymentRecoveryError("Configuration changed before inspection.")
            journal, result = inspect_locked(
                transaction_root, workspace, root, cleanup
            )

            emit(f"Recovery action: {action}")
            emit(f"Source: {source}")
            emit(f"Workspace: {workspace}")
            emit(f"Destination: {root}")
            emit(f"Phase: {journal['phase']}")
            emit(f"Reconciliation: {result['reconciliation']}")
            emit(f"Persistent ownership: {result['manifest_state']}")
            counts = Counter(item["action"] for item in journal["actions"])
            emit("Recorded operations: " + ", ".join(
                f"{name}={count}" for name, count in sorted(counts.items())
            ))
            if action == "resume":
                emit("Resume applies outstanding changes and commits proposed ownership.")
            else:
                emit("Rollback restores original owned content and removes verified additions.")
            emit("No downloads, ToSort handoffs or archive pruning will run.")

            try:
                answer = confirm(f"Type {action.upper()} to confirm, or press Enter to cancel: ")
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer != action.upper():
                emit("Recovery cancelled. No deployment changes made.")
                return False

            # Recheck everything displayed before accepting the confirmation.
            if read_configuration() != (root, cleanup):
                raise DeploymentRecoveryError("Configuration changed during confirmation.")
            current_journal, current_result = inspect_locked(
                transaction_root, workspace, root, cleanup
            )
            if current_journal != journal or current_result != result:
                raise DeploymentRecoveryError("Transaction state changed during confirmation.")

            started = True
            if action == "resume":
                apply_transaction(project, source, root, workspace)
                committed = finalise_transaction(project, source, root, workspace)
                emit("Recovery completed: transaction committed.")
                if cleanup:
                    _prune_committed_dat_directories(root, committed, emit)
                emit("Run the source normally later to complete any outstanding handoffs.")
            else:
                rollback_transaction(project, source, root, workspace)
                emit("Recovery completed: transaction rolled back.")

            try:
                _reclaim_terminal_transaction(project, source, workspace, emit)
            except KeyboardInterrupt:
                emit("Transaction payload cleanup interrupted; terminal journal retained.")
            emit("Historical transaction journal retained.")
            return True

    except (Exception, KeyboardInterrupt) as error:
        emit(f"Recovery stopped: {error or type(error).__name__}")
        if started:
            emit("Recovery may be incomplete. Inspect recovery status before retrying.")
        else:
            emit("No recovery actions have been performed.")
        emit("No transaction workspace has been removed.")
        return False
