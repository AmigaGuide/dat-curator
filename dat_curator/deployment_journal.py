"""Persistent intent journal for prepared DAT deployments.

Records validated transaction intentions before filesystem changes.
Provides locked workspace creation and unfinished transaction discovery.
Does not execute or recover deployment operations.
"""

import copy
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from .logger import FileProgress
from contextlib import contextmanager

from .archive_inspection import (
    ArchiveInspectionError,
    validate_deployment_paths,
)
from .deployment_manifest import (
    SOURCES,
    normalise_root,
    validate_manifest,
)
from .deployment_plan import file_location, flatten_collections, matches_record
from .deployment_preflight import verify_prepared_transaction
from .deployment_transaction import (
    LOCK_FILENAME,
    TransactionPreparationError,
    check_workspace,
    deployment_lock,
    require_transaction_directory,
)


SCHEMA = "dat-curator.transaction.v1"
JOURNAL_FILENAME = "transaction.json"
REPARSE_POINT = 0x400
PHASES = {
    "prepared",
    "applying",
    "recovery_required",
    "committed",
    "rolling_back",
    "rolled_back",
}

# Finalisation and rollback phases require their dedicated recovery functions.
ALLOWED_TRANSITIONS = {
    "prepared": {"applying"},
    "applying": {"recovery_required"},
    "recovery_required": set(),
    "committed": set(),
    "rolling_back": set(),
    "rolled_back": set(),
}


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
    """Validate every operation in a recorded transaction."""
    if not isinstance(journal, dict):
        raise DeploymentJournalError(
            "Transaction journal must be a JSON object."
        )

    if journal.get("schema") != SCHEMA:
        raise DeploymentJournalError(
            "Unrecognised transaction journal schema."
        )

    if journal.get("phase") not in PHASES:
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

    if not isinstance(actions, list) or not actions:
        raise DeploymentJournalError(
            "Journal must describe at least one operation."
        )

    previous_files = flatten_collections(old)
    proposed_files = flatten_collections(proposed)
    expected_paths = set(previous_files) | set(proposed_files)
    seen = set()

    for action in actions:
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

        if operation not in ("add", "replace", "unchanged", "remove", "missing"):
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

        key = relative_path.casefold()

        if key in seen:
            raise DeploymentJournalError(
                f"Duplicate transaction destination: {relative_path}"
            )

        seen.add(key)

        old_entry = previous_files.get(key)
        new_entry = proposed_files.get(key)

        if operation in ("remove", "missing"):
            if journal.get("removals_approved") is not True:
                raise DeploymentJournalError(
                    "Removal or relinquishment of ownership is not approved."
                )

            if (
                old_entry is None
                or new_entry is not None
                or old_entry["record"]["path"] != relative_path
                or old_entry["collection"] != action["collection"]
            ):
                raise DeploymentJournalError(
                    "Removal differs from previous or proposed ownership."
                )

            continue

        if new_entry is None:
            raise DeploymentJournalError(
                "Journal destination has no proposed ownership."
            )

        new_record = new_entry["record"]

        if (
            new_record["path"] != relative_path
            or new_entry["collection"] != action["collection"]
        ):
            raise DeploymentJournalError(
                "Journal operation differs from proposed ownership."
            )

        if old_entry is not None:
            old_record = old_entry["record"]

            if old_record["path"] != relative_path:
                raise DeploymentJournalError(
                    "Transaction changes previous filename spelling."
                )

            same_content = (
                old_record["size"] == new_record["size"]
                and old_record["sha256"].casefold()
                == new_record["sha256"].casefold()
            )

        else:
            same_content = False

        if operation in ("replace", "unchanged") and old_entry is None:
            raise DeploymentJournalError(
                "Operation has no matching previous ownership."
            )

        if (
            (operation == "replace" and same_content)
            or (operation == "unchanged" and not same_content)
        ):
            raise DeploymentJournalError(
                "Operation does not match the recorded file contents."
            )

    if seen != expected_paths:
        raise DeploymentJournalError(
            "Journal does not cover every recorded file."
        )

    try:
        validate_deployment_paths(
            action["path"] for action in actions
        )
    except ArchiveInspectionError as exc:
        raise DeploymentJournalError(
            f"Conflicting transaction paths: {exc}"
        ) from exc

    return journal


def create_transaction_journal(
    existing_manifest,
    proposed_manifest,
    actions,
    source,
    destination_root,
    workspace,
    *,
    removals_approved=False,
    emit=None,
):
    """Create a prepared journal, refusing to overwrite an existing one.

    All transaction inputs must pass preflight before journal creation.
    Approve removals only after a successful, complete, approved acquisition.
    """
    path = journal_path(destination_root, workspace)

    verified_actions = verify_prepared_transaction(
        existing_manifest,
        proposed_manifest,
        actions,
        source,
        destination_root,
        workspace,
        emit=emit,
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

    if any(
        action["action"] in ("remove", "missing")
        for action in verified_actions
    ):
        if removals_approved is not True:
            raise DeploymentJournalError("Removal approval is required.")

        journal["removals_approved"] = True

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
    journal = _read_journal_file(path)

    return validate_journal(journal, source, destination_root)


def _read_journal_file(path):
    """Read an ordinary journal file before validating its contents."""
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

    return journal


def write_journal_update(path, journal):
    """Atomically replace a journal using a temporary sibling file.

    The original journal is preserved if writing or replacing fails.
    This does not provide transaction locking or power-loss guarantees.
    """
    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".transaction-",
            suffix=".tmp",
            delete=False,
        ) as output:
            temporary_path = Path(output.name)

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

        # Recheck the journal immediately before replacing its entry.
        info = path.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & REPARSE_POINT
        ):
            raise DeploymentJournalError(
                f"Unsafe transaction journal: {path}"
            )

        os.replace(temporary_path, path)
        temporary_path = None

    except OSError as exc:
        raise DeploymentJournalError(
            f"Unable to update transaction journal: {path}"
        ) from exc

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def transition_transaction_journal(
    source,
    destination_root,
    workspace,
    expected_phase,
    new_phase,
):
    """Perform a permitted journal phase transition.

    Moving from prepared to applying requires a fresh deployment
    preflight. Moving from applying to recovery_required does not,
    because the filesystem may already have changed.

    Does not execute deployment operations or update manifests.
    """
    path = journal_path(destination_root, workspace)

    journal = load_transaction_journal(
        source,
        destination_root,
        workspace,
    )

    current_phase = journal["phase"]

    if current_phase != expected_phase:
        raise DeploymentJournalError(
            f"Journal phase changed: expected {expected_phase!r}, "
            f"found {current_phase!r}."
        )

    if new_phase not in ALLOWED_TRANSITIONS[current_phase]:
        raise DeploymentJournalError(
            f"Invalid journal transition: "
            f"{current_phase!r} -> {new_phase!r}"
        )

    if new_phase == "applying":
        # We must not authorise execution from an outdated plan.
        verify_prepared_transaction(
            journal["existing_manifest"],
            journal["proposed_manifest"],
            journal["actions"],
            source,
            destination_root,
            workspace,
        )

    updated = copy.deepcopy(journal)
    updated["phase"] = new_phase

    validate_journal(updated, source, destination_root)
    write_journal_update(path, updated)

    return updated


def find_unfinished_transactions(transaction_root):
    """List blocking workspace paths and reasons, without modifying state.

    Valid terminal journals are historical records. Missing, invalid,
    unsafe and non-terminal journals all require attention.
    Call under the project deployment lock for a stable cooperative view.
    """
    root = require_transaction_directory(transaction_root)
    blockers = []

    for source_dir in sorted(root.iterdir(), key=lambda p: p.name):
        if source_dir.name == LOCK_FILENAME:
            continue

        source = source_dir.name

        if source not in SOURCES:
            blockers.append(
                (source_dir, "Unrecognised transaction source")
            )
            continue

        try:
            require_transaction_directory(source_dir)
        except TransactionPreparationError as exc:
            blockers.append((source_dir, str(exc)))
            continue

        for workspace in sorted(
            source_dir.iterdir(), key=lambda p: p.name
        ):
            try:
                require_transaction_directory(workspace)
                journal = _read_journal_file(
                    workspace / JOURNAL_FILENAME
                )

                recorded_root = (
                    journal.get("destination_root")
                    if isinstance(journal, dict) else None
                )

                if (
                    not isinstance(recorded_root, str)
                    or not Path(recorded_root).is_absolute()
                ):
                    raise DeploymentJournalError(
                        "Missing or invalid recorded deployment root."
                    )

                journal_path(recorded_root, workspace)
                validate_journal(journal, source, recorded_root)

            except Exception as exc:
                # Any journal that cannot be verified is a blocker.
                blockers.append(
                    (workspace, f"Unverifiable journal: {exc}")
                )
                continue

            if journal["phase"] not in ("committed", "rolled_back"):
                blockers.append(
                    (workspace, f"Phase: {journal['phase']}")
                )

    return blockers


def find_project_recovery_blockers(project_root):
    """Inspect managed transaction state without creating directories or locks.

    Missing transaction state is normal. Unsafe directory or lock objects
    must not be mistaken for a clean project. This is an advisory snapshot;
    destructive operations still require the deployment lock.
    """
    root = require_transaction_directory(Path(project_root).absolute())
    for part in ("data", "state", "transactions"):
        root = root / part
        try:
            root.lstat()
        except FileNotFoundError:
            return []
        require_transaction_directory(root)

    blockers = find_unfinished_transactions(root)
    location, path = file_location(root, LOCK_FILENAME)
    if location not in ("missing", "file"):
        blockers.insert(0, (path, "Unsafe deployment lock object"))
    return blockers


def require_no_unfinished_transactions(transaction_root):
    """Block new deployment work until outstanding state is resolved."""
    blockers = find_unfinished_transactions(transaction_root)
    if blockers:
        path, reason = blockers[0]
        raise TransactionPreparationError(
            f"Unfinished transaction state: {path}: {reason}"
        )


def create_transaction_workspace(transaction_root, source):
    """Allocate a persistent workspace; caller must hold the project lock."""
    if source not in SOURCES:
        raise TransactionPreparationError(
            f"Unsupported deployment source: {source}"
        )

    require_no_unfinished_transactions(transaction_root)
    source_dir = transaction_root / source
    source_dir.mkdir(exist_ok=True)
    require_transaction_directory(source_dir)

    workspace = Path(
        tempfile.mkdtemp(prefix="txn-", dir=source_dir)
    )
    (workspace / "staged").mkdir()
    (workspace / "backups").mkdir()
    return workspace


@contextmanager
def new_transaction_workspace(project_root, source, destination_root):
    """Create a unique persistent workspace while holding the project lock.

    Refuses to start if any existing workspace requires attention.
    Retains the workspace on both success and failure.
    """
    if source not in SOURCES:
        raise TransactionPreparationError(
            f"Unsupported deployment source: {source}"
        )

    with deployment_lock(project_root, destination_root) as root:
        yield create_transaction_workspace(root, source)


def prune_terminal_payloads(project_root, source, transaction, *, dry_run=True, emit=None):
    """Verify or reclaim only journal-owned payloads in a terminal workspace.

    The caller must hold the project deployment lock for mutation.
    A dry run creates no state. Absent payloads are permitted so interrupted
    pruning can be retried. Never reconcile historical journals against the
    current DatRoot, which may already contain a later deployment.
    """
    if source not in SOURCES or not isinstance(transaction, str) or not re.fullmatch(
        r"txn-[a-zA-Z0-9_-]+", transaction
    ):
        raise DeploymentJournalError("Invalid transaction identity.")

    def checked_workspace():
        path = require_transaction_directory(Path(project_root).absolute())
        for part in ("data", "state", "transactions", source, transaction):
            path = require_transaction_directory(path / part)
        return path

    workspace = checked_workspace()
    path = workspace / JOURNAL_FILENAME

    def checked_directory(directory):
        current = checked_workspace()
        for part in directory.relative_to(workspace).parts:
            current = require_transaction_directory(current / part)
        return current

    def ordinary_file(root, relative):
        location, target = file_location(root, relative)
        if location != "file":
            raise DeploymentJournalError(f"Missing or unsafe file: {target}")
        info = target.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & REPARSE_POINT
            or info.st_nlink != 1
        ):
            raise DeploymentJournalError(f"Unsafe or multiply linked file: {target}")
        return target, (info.st_dev, info.st_ino, info.st_size,
                        info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)

    _, journal_identity = ordinary_file(workspace, JOURNAL_FILENAME)
    journal = _read_journal_file(path)
    recorded = journal.get("destination_root") if isinstance(journal, dict) else None
    if not isinstance(recorded, str) or not Path(recorded).is_absolute():
        raise DeploymentJournalError("Invalid recorded deployment root.")
    journal_path(recorded, workspace)
    validate_journal(journal, source, recorded)
    transaction_root = workspace.parent.parent.resolve()
    destination = Path(recorded).resolve()
    if destination.is_relative_to(transaction_root) or transaction_root.is_relative_to(destination):
        raise DeploymentJournalError("Recorded DatRoot overlaps transaction state.")
    if journal["phase"] not in ("committed", "rolled_back"):
        raise DeploymentJournalError("Only terminal transaction payloads may be pruned.")

    # Staging includes all DATs in each changed collection, not every DAT
    # in the proposed manifest. Backups cover only replacement/removal.
    changed = {a["collection"] for a in journal["actions"]
               if a["action"] in ("add", "replace")}
    previous = flatten_collections(journal["existing_manifest"])
    expected = {
        "staged": {r["path"]: r for c, v in journal["proposed_manifest"]["collections"].items()
                   if c in changed for r in v["files"]},
        "backups": {a["path"]: previous[a["path"].casefold()]["record"]
                    for a in journal["actions"] if a["action"] in ("replace", "remove")},
    }
    files = []
    directories = []
    # Historical workspaces may already have missing payloads; no invented total.
    progress = FileProgress(emit, f"{source}: Checking transaction payloads")

    def verify(relative, record):
        checked_workspace()
        target, before = ordinary_file(workspace, relative)
        if not matches_record(target, record, emit=emit, description="Verifying transaction payload"):
            raise DeploymentJournalError(f"Payload contents differ: {target}")
        if ordinary_file(workspace, relative)[1] != before:
            raise DeploymentJournalError(f"Payload changed during verification: {target}")
        return target

    for entry in workspace.iterdir():
        if entry.name not in (JOURNAL_FILENAME, "staged", "backups"):
            raise DeploymentJournalError(f"Unexpected workspace entry: {entry}")

    for folder, records in expected.items():
        allowed_dirs = {p.as_posix() for r in records for p in Path(r).parents}
        base = workspace / folder
        try:
            base.lstat()
        except FileNotFoundError:
            continue
        pending = [base]
        while pending:
            directory = checked_directory(pending.pop())
            directories.append(directory)
            for entry in sorted(directory.iterdir()):
                relative = entry.relative_to(base).as_posix()
                info = entry.lstat()
                if stat.S_ISDIR(info.st_mode):
                    if relative not in allowed_dirs:
                        raise DeploymentJournalError(f"Unrecorded payload directory: {entry}")
                    pending.append(require_transaction_directory(entry))
                else:
                    if relative not in records:
                        raise DeploymentJournalError(f"Unrecorded payload file: {entry}")
                    target = f"{folder}/{relative}"
                    verify(target, records[relative])
                    files.append((target, records[relative]))
                    progress.advance()

    def check_journal():
        checked_workspace()
        if ordinary_file(workspace, JOURNAL_FILENAME)[1] != journal_identity:
            raise DeploymentJournalError("Journal changed during payload verification.")

    check_journal()
    result = {
        "phase": journal["phase"],
        "staged_files": sum(p.startswith("staged/") for p, _ in files),
        "backup_files": sum(p.startswith("backups/") for p, _ in files),
        "bytes": sum(r["size"] for _, r in files),
    }
    if dry_run:
        return result

    # All present payloads passed verification before the first mutation.
    # Recheck each file immediately before unlinking; never use rmtree.
    progress = FileProgress(emit, f"{source}: Reclaiming transaction payloads", len(files))
    for relative, record in files:
        check_journal()
        target = verify(relative, record)
        check_journal()
        target.unlink()
        progress.advance()
    for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        check_journal()
        checked_directory(directory).rmdir()

    return result


def run_terminal_prune(project_root, *, apply=False, emit=print, confirm=input):
    """Inspect or explicitly prune historical payloads, never the journals.

    Preview is read-only. Apply holds the project deployment lock across
    verification, confirmation and cleanup. No unfinished state is allowed.
    """
    project = Path(project_root).absolute()
    root = project / "data/state/transactions"

    def entries():
        blockers = find_project_recovery_blockers(project)
        if blockers:
            path, reason = blockers[0]
            raise DeploymentJournalError(f"Recovery required: {path}: {reason}")
        try:
            root.lstat()
        except FileNotFoundError:
            return []
        require_transaction_directory(root)
        result = []
        for directory in sorted(root.iterdir()):
            if directory.name == LOCK_FILENAME:
                continue
            require_transaction_directory(directory)
            for workspace in sorted(directory.iterdir()):
                require_transaction_directory(workspace)
                journal = _read_journal_file(workspace / JOURNAL_FILENAME)
                result.append((directory.name, workspace.name, journal))
        return result

    def verified_plan():
        return [
            (source, transaction, journal,
             prune_terminal_payloads(project, source, transaction))
            for source, transaction, journal in entries()
        ]

    def report(plan):
        total = sum(result["bytes"] for _, _, _, result in plan)
        for source, transaction, _, result in plan:
            emit(f"{source}/{transaction}: {result['phase']}, "
                 f"{result['staged_files']:,} staged, {result['backup_files']:,} backup, "
                 f"{result['bytes']:,} bytes")
        emit(f"Verified terminal journals: {len(plan)}; payload: {total:,} bytes.")
        return total

    started = False
    try:
        candidates = entries()
        if not candidates:
            emit("No completed transactions to prune.")
            return True
        if not apply:
            report(verified_plan())
            emit("Preview only. No payloads or journals were removed.")
            return True

        # The lock is project-wide. Any validated historical destination
        # provides the disjoint-root check; no current DatRoot is modified.
        recorded = candidates[0][2]["destination_root"]
        with deployment_lock(project, recorded):
            plan = verified_plan()
            total = report(plan)
            if total == 0:
                # Empty payload directories may remain after an interrupted
                # cleanup, so still allow an explicit maintenance pass.
                emit("No payload bytes remain; only empty managed directories may remain.")
            emit("Only verified terminal staging and backup payloads will be removed.")
            emit("Historical journals, DatRoot, ToSort and archives will be retained.")
            try:
                answer = confirm("Type PRUNE to confirm, or press Enter to cancel: ")
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer != "PRUNE":
                emit("Cleanup cancelled. No payloads or journals were removed.")
                return False
            if verified_plan() != plan:
                raise DeploymentJournalError("Transaction state changed during confirmation.")
            started = True
            removed = 0
            for source, transaction, _, _ in plan:
                result = prune_terminal_payloads(project, source, transaction, dry_run=False)
                removed += result["bytes"]
                emit(f"{source}/{transaction}: reclaimed {result['bytes']:,} bytes.")
            emit(f"Reclaimed {removed:,} bytes. Historical journals retained.")
            return True

    except (Exception, KeyboardInterrupt) as error:
        emit(f"Transaction cleanup stopped: {error or type(error).__name__}")
        if started:
            emit("Some payload cleanup may have completed; retry after investigating.")
        else:
            emit("No payloads or journals were removed.")
        return False
