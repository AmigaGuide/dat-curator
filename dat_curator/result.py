"""Runtime result reporting for dat-curator source execution."""

from dataclasses import dataclass, field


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
