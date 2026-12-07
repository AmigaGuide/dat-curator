"""Read-only verification of a prepared DAT deployment transaction.

Checks the current deployment, staged replacements and recovery
snapshots immediately before a future execution step.

This module never modifies DatRoot or the workspace.
"""

from pathlib import Path

from .logger import FileProgress

from .deployment_manifest import validate_manifest
from .deployment_plan import (
    build_deployment_plan,
    file_location,
    flatten_collections,
    matches_record,
)
from .deployment_transaction import check_workspace


class DeploymentPreflightError(Exception):
    """Raised when a prepared deployment cannot safely proceed."""


def require_matching_file(root, relative_path, record, description, *, emit=None):
    """Require an ordinary file matching the expected size and hash."""
    status, path = file_location(root, relative_path)

    if status != "file":
        raise DeploymentPreflightError(
            f"{description} is missing or unsafe: {relative_path}"
        )

    try:
        if not matches_record(path, record, emit=emit, description=f"Verifying {description}"):
            raise DeploymentPreflightError(
                f"{description} has changed: {relative_path}"
            )
    except OSError as exc:
        raise DeploymentPreflightError(
            f"Unable to verify {description}: {relative_path}"
        ) from exc


def verify_prepared_transaction(
    existing_manifest,
    proposed_manifest,
    actions,
    source,
    destination_root,
    workspace,
    *, emit=None,
):
    """Revalidate a prepared transaction without changing any files.

    The supplied plan must match a freshly calculated plan.
    Staged files and recovery copies must match their manifests.
    """
    validate_manifest(existing_manifest, source, destination_root)
    validate_manifest(proposed_manifest, source, destination_root)

    root = Path(destination_root).resolve()
    workspace = check_workspace(root, workspace)

    # A workspace must not contain the deployment root either.
    if root.is_relative_to(workspace):
        raise DeploymentPreflightError(
            "DatRoot must not be inside the transaction workspace."
        )

    current_actions = build_deployment_plan(
        existing_manifest,
        proposed_manifest,
        source,
        destination_root,
    )

    if current_actions != actions:
        raise DeploymentPreflightError(
            "Deployment plan has changed since preparation."
        )

    if any(
        action["action"] == "conflict"
        for action in current_actions
    ):
        raise DeploymentPreflightError(
            "Deployment contains unresolved conflicts."
        )

    old_files = flatten_collections(existing_manifest)
    new_files = flatten_collections(proposed_manifest)

    progress = FileProgress(emit, f"{source}: Verifying prepared transaction", len(current_actions))
    for action in current_actions:
        relative_path = action["path"]
        key = relative_path.casefold()
        operation = action["action"]

        if operation in ("add", "replace"):
            proposed = new_files.get(key)

            if proposed is None:
                raise DeploymentPreflightError(
                    f"Missing proposed ownership: {relative_path}"
                )

            require_matching_file(
                workspace / "staged",
                relative_path,
                proposed["record"],
                "Staged DAT", emit=emit,
            )

        if operation in ("replace", "remove"):
            previous = old_files.get(key)

            if previous is None:
                raise DeploymentPreflightError(
                    f"Missing previous ownership: {relative_path}"
                )

            require_matching_file(
                workspace / "backups",
                relative_path,
                previous["record"],
                "Recovery snapshot", emit=emit,
            )

        if operation not in (
            "add",
            "replace",
            "remove",
            "missing",
            "unchanged",
        ):
            raise DeploymentPreflightError(
                f"Unsupported deployment action: {operation}"
            )

        progress.advance()

    return current_actions
