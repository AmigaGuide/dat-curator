"""Runtime result reporting for dat-curator source execution."""

import os
import tempfile
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

RESULT_COMPLETED = "completed"
RESULT_SKIPPED_DISABLED = "skipped_disabled"
RESULT_REVIEW_REQUIRED = "review_required"
REVIEW_REASON_TERMS_ACCEPTANCE = "terms_acceptance_required"
RESULT_NETWORK_FAILURE = "network_failure"
RESULT_METADATA_FAILURE = "metadata_failure"
RESULT_ARCHIVE_FAILURE = "archive_failure"
RESULT_CONFIG_FAILURE = "config_failure"
RESULT_DEPLOYMENT_FAILURE = "deployment_failure"
RESULT_USER_ABORTED = "user_aborted"
RESULT_UNEXPECTED_FAILURE = "unexpected_failure"


@dataclass
class SourceResult:
    """Runtime result for one source execution."""

    source_name: str
    source_label: str
    outcome: str
    message: str
    details: list[str] = field(default_factory=list)
    review_reason: str | None = None


BATCH_COMPLETED = "completed"
BATCH_STOPPED = "stopped"
BATCH_FAILED = "failed"
BATCH_BLOCKED = "blocked"


@dataclass
class BatchResult:
    """Outcome and source results for a sequential batch run."""

    outcome: str
    total_sources: int
    results: list[SourceResult] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    @property
    def completed_count(self):
        """Count sources that completed successfully."""
        return sum(
            result.outcome == RESULT_COMPLETED
            for result in self.results
        )

    @property
    def not_started_count(self):
        """Count sources that were not attempted."""
        return self.total_sources - len(self.results)


def save_source_result(state_dir, result):
    """Persist the most recent runtime result for a source."""
    state_dir.mkdir(parents=True, exist_ok=True)

    result_path = state_dir / f"{result.source_name}_result.json"

    data = {
        "source_name": result.source_name,
        "source_label": result.source_label,
        "outcome": result.outcome,
        "message": result.message,
        "details": result.details,
        "review_reason": result.review_reason,
        "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }

    result_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def load_source_result(state_dir, source_name):
    """Load the most recent persisted runtime result for a source."""
    result_path = state_dir / f"{source_name}_result.json"

    if not result_path.exists():
        return None

    try:
        return json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None




def nointro_terms_acceptance_pending(state_dir):
    """Return whether No-Intro has an unresolved Terms requirement."""
    result = load_source_result(state_dir, "nointro")

    if not isinstance(result, dict):
        return False

    return (
        result.get("outcome") == RESULT_REVIEW_REQUIRED
        and result.get("review_reason") == REVIEW_REASON_TERMS_ACCEPTANCE
        and not result.get("review_resolved_at")
    )


def resolve_nointro_terms_acceptance(state_dir):
    """Record verified Terms acceptance without rewriting run history."""
    state_dir = Path(state_dir)

    if not nointro_terms_acceptance_pending(state_dir):
        return False

    result_path = state_dir / "nointro_result.json"
    result = load_source_result(state_dir, "nointro")

    if not isinstance(result, dict):
        raise ValueError("Cannot load the No-Intro Terms requirement.")

    result["review_resolved_at"] = (
        datetime.now().astimezone().isoformat(timespec="seconds")
    )

    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".nointro-result-",
            suffix=".tmp",
            dir=state_dir,
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(result, handle, indent=2, ensure_ascii=False)

        os.replace(temporary_path, result_path)
        temporary_path = None

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    return True


def log_action_required(logger, title, lines):
    """Highlight an actionable stop in terminal and file logs without ANSI codes."""
    border = "=" * 60
    logger.log("")
    logger.log(border)
    logger.log(f"ACTION REQUIRED - {title}")
    logger.log(border)
    for line in lines:
        logger.log(line)
    logger.log(border)
    logger.log("")


def log_source_result(logger, result):
    """Log a single source result."""
    if result.review_reason == REVIEW_REASON_TERMS_ACCEPTANCE:
        logger.log(
            f"{result.source_label}: DAT-o-MATIC Terms acceptance required"
        )
    else:
        logger.log(f"{result.source_label}: {result.outcome}")

    logger.log(f"  {result.message}")

    for detail in result.details:
        logger.log(f"  {detail}")


def log_run_summary(logger, results):
    """Log a summary of source execution results."""
    logger.log("")
    logger.log("========== Run summary ==========")

    for result in results:
        logger.log(f"{result.source_label}: {result.outcome}")
