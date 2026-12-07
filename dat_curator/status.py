"""Read-only workflow status reporting for dat-curator."""

from dataclasses import dataclass
from pathlib import Path

from .paths import CONFIG_FILE, PROJECT_ROOT, SOURCES_DIR, STATE_DIR
from .deployment_journal import find_project_recovery_blockers
from .utils import source_is_enabled
from .result import (
    RESULT_ARCHIVE_FAILURE,
    RESULT_CONFIG_FAILURE,
    RESULT_DEPLOYMENT_FAILURE,
    RESULT_METADATA_FAILURE,
    RESULT_NETWORK_FAILURE,
    RESULT_UNEXPECTED_FAILURE,
    load_source_result,
    log_action_required,
    RESULT_REVIEW_REQUIRED,
    REVIEW_REASON_TERMS_ACCEPTANCE,
)


RECOVERY_REQUIRED = "recovery_required"
RECOVERY_NEXT_ACTION = (
    "Run python -m dat_curator recovery in the project directory. "
    "Resolve the reported recovery state before running any source, "
    "then refresh statuses."
)


def get_recovery_blockers(project_root=None):
    """Return project-wide recovery blockers without initialising state.

    This is an advisory, read-only gate. The deployment engine still
    performs its own authoritative check under the deployment lock.
    """
    project = Path(
        PROJECT_ROOT if project_root is None else project_root
    ).absolute()
    try:
        return [
            f"{path.relative_to(project).as_posix()}: {reason}"
            for path, reason in find_project_recovery_blockers(project)
        ]
    except Exception as error:
        return [f"Unable to inspect transaction state: {error}"]


SOURCE_LABELS = {
    "redump": "Redump",
    "nointro": "No-Intro",
    "mame": "MAME",
    "mameref": "MAME Reference Sets",
    "hbmame": "HBMAME",
    "nonmame": "NonMAME",
    "teknoparrot": "TeknoParrot",
}

FAILURE_OUTCOMES = {
    RESULT_NETWORK_FAILURE,
    RESULT_METADATA_FAILURE,
    RESULT_ARCHIVE_FAILURE,
    RESULT_CONFIG_FAILURE,
    RESULT_DEPLOYMENT_FAILURE,
    RESULT_UNEXPECTED_FAILURE,
}

@dataclass
class SourceStatus:
    """Derived read-only status for one source."""

    name: str
    label: str
    enabled: bool
    status: str
    detail: str
    next_action: str
    action_type: str
    action_target: str | None = None
    last_outcome: str | None = None
    last_message: str | None = None
    last_details: tuple[str, ...] = ()
    last_recorded_at: str | None = None
    last_review_reason: str | None = None
    last_review_resolved_at: str | None = None


def source_config_path(source_name):
    """Return the expected source YAML path."""
    return SOURCES_DIR / f"{source_name}.yaml"


def source_changes_path(source_name):
    """Return the expected review-gate YAML path."""
    return SOURCES_DIR / f"{source_name}_changes.yaml"


def source_inventory_path(source_name):
    """Return the expected inventory JSON path."""
    return STATE_DIR / f"{source_name}_inventory.json"


def get_last_result_metadata(source_name):
    """Return persisted last-run result fields for a source."""
    result = load_source_result(STATE_DIR, source_name)

    if not isinstance(result, dict) or not result:
        return {}

    return {
        "last_outcome": result.get("outcome"),
        "last_message": result.get("message"),
        "last_details": tuple(result.get("details", [])),
        "last_recorded_at": result.get("recorded_at"),
        "last_review_reason": result.get("review_reason"),
        "last_review_resolved_at": result.get("review_resolved_at"),
    }


def get_source_status(source_name, *, recovery_blockers=None):
    """Return the derived workflow status for a single source."""
    label = SOURCE_LABELS[source_name]
    result_metadata = get_last_result_metadata(source_name)

    if recovery_blockers is None:
        recovery_blockers = get_recovery_blockers()

    if recovery_blockers:
        enabled = (
            CONFIG_FILE.exists()
            and source_is_enabled(CONFIG_FILE, source_name)
        )
        return SourceStatus(
            name=source_name,
            label=label,
            enabled=enabled,
            status="Recovery required",
            detail="; ".join(recovery_blockers),
            next_action=RECOVERY_NEXT_ACTION,
            action_type=RECOVERY_REQUIRED,
            **result_metadata,
        )

    if not CONFIG_FILE.exists():
        return SourceStatus(
            name=source_name,
            label=label,
            enabled=False,
            status="Config required",
            detail="config/config.yaml does not exist.",
            next_action=(
                "Run python -m dat_curator setup or open the GUI "
                "and save valid Settings."
            ),
            action_type="edit_config",
            action_target=str(CONFIG_FILE),
            **result_metadata,
        )

    enabled = source_is_enabled(CONFIG_FILE, source_name)

    if not enabled:
        return SourceStatus(
            name=source_name,
            label=label,
            enabled=False,
            status="Disabled",
            detail="Source is disabled in config/config.yaml.",
            next_action=(
                "Enable this source in config/config.yaml if you want "
                "to use it."
            ),
            action_type="edit_config",
            action_target=str(CONFIG_FILE),
            **result_metadata,
        )

    changes_path = source_changes_path(source_name)
    if changes_path.exists():
        return SourceStatus(
            name=source_name,
            label=label,
            enabled=True,
            status="Review required",
            detail=f"{changes_path} exists.",
            next_action="Complete the review section below.",
            action_type="review_required",
            action_target=str(changes_path),
            **result_metadata,
        )

    if (
        source_name == "nointro"
        and result_metadata.get("last_outcome") == RESULT_REVIEW_REQUIRED
        and result_metadata.get("last_review_reason")
        == REVIEW_REASON_TERMS_ACCEPTANCE
        and not result_metadata.get("last_review_resolved_at")
    ):
        return SourceStatus(
            name=source_name,
            label=label,
            enabled=True,
            status="Terms acceptance required",
            detail="DAT-o-MATIC requires explicit Terms acceptance.",
            next_action=(
                "Review and accept the DAT-o-MATIC Terms and Conditions "
                "using the controls below, then run No-Intro again."
            ),
            action_type=REVIEW_REASON_TERMS_ACCEPTANCE,
            **result_metadata,
        )

    config_path = source_config_path(source_name)
    if not config_path.exists():
        return SourceStatus(
            name=source_name,
            label=label,
            enabled=True,
            status="First run required",
            detail=f"{config_path} does not exist.",
            next_action=(
                "Run this source once to generate its initial source "
                "configuration."
            ),
            action_type="run_source",
            action_target=source_name,
            **result_metadata,
        )

    inventory_path = source_inventory_path(source_name)
    if not inventory_path.exists():
        return SourceStatus(
            name=source_name,
            label=label,
            enabled=True,
            status="Inventory required",
            detail=f"{inventory_path} does not exist.",
            next_action="Run this source to generate or refresh its inventory data.",
            action_type="run_source",
            action_target=source_name,
            **result_metadata,
        )

    return SourceStatus(
        name=source_name,
        label=label,
        enabled=True,
        status="Ready",
        detail="Source appears ready to run.",
        next_action="Run this source when you want to check for updates.",
        action_type="run_source",
        action_target=source_name,
        **result_metadata,
    )


def get_all_source_statuses():
    """Return derived workflow statuses for all supported sources."""
    recovery_blockers = get_recovery_blockers()
    return [
        get_source_status(source_name, recovery_blockers=recovery_blockers)
        for source_name in SOURCE_LABELS
    ]


def cli_review_action(source_name, *, gate_path=None, state_dir=None):
    """Describe a gate without assuming that it is safe to delete."""
    gate = source_changes_path(source_name) if gate_path is None else gate_path
    state = STATE_DIR if state_dir is None else state_dir
    pending_names = {
        "nointro": "nointro_pending_inventory.json",
        "redump": "redump_inventory_pending.json",
    }
    pending_name = pending_names.get(source_name)
    if pending_name:
        pending = state / pending_name
        if pending.exists() or pending.is_symlink():
            return (
                f"Run python -m dat_curator review {source_name} or use the GUI. "
                "Do not delete this later review gate manually."
            )
    return (
        f"Read {gate} and follow its review instructions. "
        "Do not remove the gate before resolving the requirements."
    )


def cli_next_action(status):
    """Translate GUI-oriented status guidance for CLI reports only."""
    if status.action_type == "review_required":
        return cli_review_action(status.name)
    if status.action_type == REVIEW_REASON_TERMS_ACCEPTANCE:
        return (
            "Run python -m dat_curator nointro-terms to review and explicitly "
            "accept the Terms, then run python -m dat_curator nointro."
        )
    return status.next_action


def log_status_report(logger):
    """Write a status report to the configured logger."""
    statuses = get_all_source_statuses()

    logger.log("dat-curator source status")
    logger.log("")

    header = f"{'Source':<22} {'Enabled':<8} {'Status'}"
    logger.log(header)
    logger.log("-" * len(header))

    for item in statuses:
        enabled = "Yes" if item.enabled else "No"
        logger.log(f"{item.label:<22} {enabled:<8} {item.status}")

    logger.log("")
    logger.log("Details:")

    for item in statuses:
        logger.log(f"- {item.label}: {item.detail}")

    logger.log("")
    logger.log("Next actions:")

    for item in statuses:
        logger.log(f"- {item.label}: {cli_next_action(item)}")

    logger.log("")
    logger.log("Action metadata:")

    for item in statuses:
        target = item.action_target or "-"
        logger.log(f"- {item.label}: {item.action_type} -> {target}")

    reviews = [
        item for item in statuses if item.enabled and item.action_type in (
            "review_required", REVIEW_REASON_TERMS_ACCEPTANCE, RECOVERY_REQUIRED,
        )
    ]
    if reviews:
        log_action_required(logger, "Outstanding reviews", [
            f"{item.label}: {item.status} - {cli_next_action(item)}"
            for item in reviews
        ])
