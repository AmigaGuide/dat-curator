"""Runtime result reporting for dat-curator source execution."""

from dataclasses import dataclass, field
import json
from datetime import datetime


RESULT_COMPLETED = "completed"
RESULT_SKIPPED_DISABLED = "skipped_disabled"
RESULT_REVIEW_REQUIRED = "review_required"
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


def log_source_result(logger, result):
    """Log a single source result."""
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
