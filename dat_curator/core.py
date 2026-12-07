import urllib.error
import json
import zipfile
import yaml

from .dat_statistics import refresh_source_statistics
from .hbmame import run_hbmame
from .mame import run_mame
from .mameref import run_mameref
from .nointro import run_nointro
from .nointro_session import (
    DATOMATIC_TERMS_URL,
    NointroSession,
    NointroTermsRequired,
)
from .nointro_archive import NointroArchiveError
from .nointro_terms import (
    TermsDocumentError,
    TermsReviewRequired,
    accept_current_terms,
    check_terms_review_required,
)
from .nointro_deploy import NointroDeploymentError
from .nointro_session import NointroDownloadError
from .nonmame import run_nonmame
from .nonmame_deploy import (
    NonMameDownloadError,
    NonMameArchiveError,
    NonMameDeploymentError,
)
from .paths import (
    CACHE_DIR,
    CONFIG_FILE,
    PROJECT_ROOT,
    SOURCES_DIR,
    STATE_DIR,
)
from .redump import initialise_redump_first_run
from .teknoparrot import run_teknoparrot
from .teknoparrot_deploy import TeknoParrotDeploymentError
from .utils import source_is_enabled
from .status import (
    get_all_source_statuses, log_status_report, get_recovery_blockers,
    RECOVERY_REQUIRED, RECOVERY_NEXT_ACTION, cli_next_action, cli_review_action,
)
from .result import (
    RESULT_ARCHIVE_FAILURE,
    RESULT_COMPLETED,
    RESULT_CONFIG_FAILURE,
    RESULT_DEPLOYMENT_FAILURE,
    RESULT_METADATA_FAILURE,
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    RESULT_SKIPPED_DISABLED,
    RESULT_UNEXPECTED_FAILURE,
    SourceResult,
    log_run_summary,
    log_action_required,
    REVIEW_REASON_TERMS_ACCEPTANCE,
    log_source_result,
    save_source_result,
    nointro_terms_acceptance_pending,
    resolve_nointro_terms_acceptance,
    BatchResult,
    BATCH_COMPLETED,
    BATCH_STOPPED,
    BATCH_FAILED,
    BATCH_BLOCKED,
)
from .configuration import inspect_configuration, SETUP_COMMAND


SOURCE_LABELS = {
    "redump": "Redump",
    "nointro": "No-Intro",
    "mame": "MAME",
    "mameref": "MAME Reference Sets",
    "hbmame": "HBMAME",
    "nonmame": "NonMAME",
    "teknoparrot": "TeknoParrot",
}


def source_disabled_message(logger, source_label, source_name):
    logger.log(f"{source_label} is disabled in config/config.yaml.")
    logger.log(f"Set sources.{source_name}.enabled to true to use this source.")


def run_redump(logger):
    redump_yaml = SOURCES_DIR / "redump.yaml"

    if not redump_yaml.exists():
        logger.log("dat-curator: Redump first run detected.")
        logger.log("Initialising Redump source...")

    return initialise_redump_first_run(
        sources_dir=SOURCES_DIR,
        cache_dir=CACHE_DIR,
        state_dir=STATE_DIR,
        logger=logger,
    )


def _run_source_command(command, logger):
    source_label = SOURCE_LABELS[command]

    if not source_is_enabled(CONFIG_FILE, command):
        source_disabled_message(logger, source_label, command)
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_SKIPPED_DISABLED,
            message="Source is disabled in config/config.yaml.",
        )

    try:
        if command == "redump":
            result = run_redump(logger)
            if isinstance(result, SourceResult):
                return result
        else:
            source_functions = {
                "nointro": run_nointro,
                "mame": run_mame,
                "mameref": run_mameref,
                "hbmame": run_hbmame,
                "nonmame": run_nonmame,
                "teknoparrot": run_teknoparrot,
            }

            result = source_functions[command](
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

            if isinstance(result, SourceResult):
                return result

        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_COMPLETED,
            message="Source completed successfully.",
        )

    except KeyboardInterrupt:
        raise

    except urllib.error.URLError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_NETWORK_FAILURE,
            message="Source failed due to a network error.",
            details=[str(error)],
        )

    except (
        yaml.YAMLError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_CONFIG_FAILURE,
            message="Source failed while reading configuration or state data.",
            details=[str(error)],
        )

    except zipfile.BadZipFile as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_ARCHIVE_FAILURE,
            message="Source failed while reading or extracting an archive.",
            details=[str(error)],
        )

    except FileNotFoundError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_DEPLOYMENT_FAILURE,
            message="Source failed because an expected file or path was missing.",
            details=[str(error)],
        )

    except TeknoParrotDeploymentError as error:
        message = str(error)

        if "not found in inventory" in message:
            outcome = RESULT_REVIEW_REQUIRED
        else:
            outcome = RESULT_DEPLOYMENT_FAILURE

        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=outcome,
            message=message,
        )


    except NointroDownloadError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_METADATA_FAILURE,
            message="No-Intro supplemental download was rejected.",
            details=[str(error)],
        )

    except NointroArchiveError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_ARCHIVE_FAILURE,
            message="No-Intro archive validation or acquisition failed.",
            details=[str(error)],
        )

    except NointroDeploymentError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_DEPLOYMENT_FAILURE,
            message="No-Intro deployment could not be completed.",
            details=[str(error)],
        )

    except NonMameDownloadError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_NETWORK_FAILURE,
            message="NonMAME archive download failed.",
            details=[str(error)],
        )

    except NonMameArchiveError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_ARCHIVE_FAILURE,
            message="NonMAME archive validation failed.",
            details=[str(error)],
        )

    except NonMameDeploymentError as error:
        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_DEPLOYMENT_FAILURE,
            message="NonMAME deployment could not be completed.",
            details=[str(error)],
        )

    except RuntimeError as error:
        message = str(error)

        if "review" in message.lower() or "_changes.yaml" in message:
            outcome = RESULT_REVIEW_REQUIRED
        elif "metadata" in message.lower() or "version" in message.lower():
            outcome = RESULT_METADATA_FAILURE
        else:
            outcome = RESULT_UNEXPECTED_FAILURE

        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=outcome,
            message=message,
        )

    except Exception as error:
        logger.log(
            f"{source_label}: unexpected source failure: "
            f"{type(error).__name__}: {error}"
        )

        return SourceResult(
            source_name=command,
            source_label=source_label,
            outcome=RESULT_UNEXPECTED_FAILURE,
            message="Source failed due to an unexpected error.",
            details=[
                f"{type(error).__name__}: {error}"
            ],
        )


def run_source_command(command, logger):
    """Run one source and persist its resulting runtime state."""
    recovery_blockers = get_recovery_blockers(PROJECT_ROOT)
    if recovery_blockers:
        # A blocked launch is not a source run. In particular, do not
        # overwrite a stored Terms requirement or other last-run result.
        return SourceResult(
            source_name=command,
            source_label=SOURCE_LABELS[command],
            outcome=RESULT_REVIEW_REQUIRED,
            message="Deployment recovery is required before any source can run.",
            details=[*recovery_blockers, RECOVERY_NEXT_ACTION],
            review_reason=RECOVERY_REQUIRED,
        )

    configuration = inspect_configuration(CONFIG_FILE, PROJECT_ROOT)
    if not configuration.ready:
        return SourceResult(
            source_name=command,
            source_label=SOURCE_LABELS[command],
            outcome=RESULT_CONFIG_FAILURE,
            message="Global configuration is required before sources can run.",
            details=[*configuration.issues, f"Run {SETUP_COMMAND}."],
        )

    result = _run_source_command(command, logger)

    if not isinstance(result, SourceResult):
        return SourceResult(
            source_name=command,
            source_label=SOURCE_LABELS[command],
            outcome=RESULT_UNEXPECTED_FAILURE,
            message="Source returned an invalid execution result.",
        )

    try:
        save_source_result(STATE_DIR, result)

    except OSError as error:
        logger.log(
            f"{result.source_label}: failed to save source result: {error}"
        )

        return SourceResult(
            source_name=command,
            source_label=SOURCE_LABELS[command],
            outcome=RESULT_UNEXPECTED_FAILURE,
            message="Source finished, but its result could not be saved.",
            details=[str(error)],
        )

    # Statistics are informational. Persist the actual source outcome
    # first, so a failed or interrupted refresh cannot turn a completed
    # deployment into a failed source result.
    if result.outcome == RESULT_COMPLETED:
        logger.log(f"{result.source_label}: refreshing DAT statistics...")
        try:
            report = refresh_source_statistics(
                PROJECT_ROOT, command, emit=logger.log,
            )
            if report["failed"]:
                logger.log(
                    f"{result.source_label}: DAT statistics incomplete; "
                    "source result unchanged."
                )
        except KeyboardInterrupt:
            logger.log(
                f"{result.source_label}: DAT statistics refresh interrupted; "
                "completed source result retained."
            )
            raise
        except Exception as error:
            logger.log(
                f"{result.source_label}: DAT statistics refresh unavailable: "
                f"{error}. Source result unchanged."
            )

    return result


def get_batch_readiness():
    """Identify enabled sources and any conditions blocking a batch run."""
    enabled_sources = []
    blockers = []

    for status in get_all_source_statuses():
        if not status.enabled:
            continue

        enabled_sources.append(status)

        if status.status != "Ready":
            blockers.append(status)

    return enabled_sources, blockers


def log_cli_action_notice(logger, result):
    """Show an actionable stop without changing persisted result metadata."""
    if (
        result.outcome == RESULT_DEPLOYMENT_FAILURE
        and "Owned DAT removal requires safety.allow_datroot_cleanup." in result.details
    ):
        log_action_required(logger, f"{result.source_label} - DatRoot cleanup permission required", [
            f"{result.source_label}: {result.outcome}",
            result.message, *result.details,
            "No DATs were deployed or removed by this blocked source. Acquired archives are retained.",
            "Next action: If you want to permit removal of verified obsolete owned DATs,",
            "set safety.allow_datroot_cleanup to true in config/config.yaml",
            "or change the setting using python -m dat_curator setup.",
            "Then run this source again (or rerun the batch).",
            "If you do not want these removals, leave cleanup disabled.",
            "This permission is independent of archive retention.",
        ])
        return True

    gate = SOURCES_DIR / f"{result.source_name}_changes.yaml"
    has_gate = gate.exists() or gate.is_symlink()
    if result.outcome != RESULT_REVIEW_REQUIRED and not (
        result.outcome == RESULT_CONFIG_FAILURE and has_gate
    ):
        return False

    if result.review_reason == REVIEW_REASON_TERMS_ACCEPTANCE:
        title = "No-Intro - DAT-o-MATIC Terms acceptance required"
        action = "Run python -m dat_curator nointro-terms."
    elif result.review_reason == RECOVERY_REQUIRED:
        title = "Deployment recovery required"
        action = RECOVERY_NEXT_ACTION
    elif has_gate:
        title = f"{result.source_label} - Review required"
        action = cli_review_action(
            result.source_name, gate_path=gate, state_dir=STATE_DIR,
        )
    else:
        title = f"{result.source_label} - Review required"
        action = "Resolve the reported issue before running this source again."

    log_action_required(logger, title, [
        f"{result.source_label}: {result.outcome}",
        result.message, *result.details, f"Next action: {action}",
    ])
    return True


def run_all_sources(logger, stop_event=None, progress_callback=None, *, cli=False):
    """Run ready, enabled sources sequentially and return a BatchResult."""
    configuration = inspect_configuration(CONFIG_FILE, PROJECT_ROOT)
    if not configuration.ready:
        reasons = [*configuration.issues, f"Run {SETUP_COMMAND}."]
        for reason in reasons:
            logger.log(reason)
        logger.log("Batch processing blocked. No sources were started.")
        return BatchResult(outcome=BATCH_BLOCKED, total_sources=0, blockers=reasons)

    enabled_sources, blockers = get_batch_readiness()
    total_sources = len(enabled_sources)

    logger.log("Checking readiness for batch processing...")
    logger.log("")

    if not enabled_sources:
        logger.log("Batch processing cannot begin.")
        logger.log("No sources are enabled.")

        return BatchResult(
            outcome=BATCH_BLOCKED,
            total_sources=0,
            blockers=["No sources are enabled."],
        )

    for status in get_all_source_statuses():
        if not status.enabled:
            logger.log(f"{status.label}: Disabled (excluded)")
        else:
            logger.log(f"{status.label}: {status.status}")

    if blockers:
        logger.log("")
        logger.log("Batch processing cannot begin.")
        logger.log("Resolve the following requirements first:")

        reasons = []

        for status in blockers:
            if not cli:
                logger.log("")
                logger.log(f"  {status.label}: {status.status}")
                logger.log(f"  {status.next_action}")

            reasons.append(
                f"{status.label}: {status.status}"
            )

        if cli:
            log_action_required(logger, "Batch processing blocked", [
                *(f"{status.label}: {status.status} - {cli_next_action(status)}"
                  for status in blockers),
                "No sources were started.",
            ])
        else:
            logger.log("")
            logger.log("No sources were started.")

        return BatchResult(
            outcome=BATCH_BLOCKED,
            total_sources=total_sources,
            blockers=reasons,
        )

    logger.log("")
    logger.log(f"All {total_sources} enabled sources are ready.")
    logger.log("Starting sequential batch processing...")

    results = []
    batch_outcome = BATCH_COMPLETED

    for index, status in enumerate(enabled_sources, start=1):
        # Stop requests take effect only between sources.
        if stop_event is not None and stop_event.is_set():
            batch_outcome = BATCH_STOPPED
            break

        logger.log("")
        logger.log(
            f"========== {index}/{total_sources}: "
            f"{status.label} =========="
        )

        if progress_callback is not None:
            progress_callback(
                "source_started",
                {
                    "source_name": status.name,
                    "source_label": status.label,
                    "current": index,
                    "total": total_sources,
                },
            )

        result = run_source_command(status.name, logger)
        results.append(result)

        log_source_result(logger, result)

        if progress_callback is not None:
            progress_callback(
                "source_finished",
                {
                    "source_name": status.name,
                    "source_label": status.label,
                    "current": index,
                    "total": total_sources,
                    "outcome": result.outcome,
                    "message": result.message,
                    "review_reason": result.review_reason,
                },
            )

        if result.outcome != RESULT_COMPLETED:
            batch_outcome = BATCH_FAILED

            logger.log("")
            logger.log(
                "Batch processing stopped because "
                f"{status.label} did not complete successfully."
            )
            break

    batch_result = BatchResult(
        outcome=batch_outcome,
        total_sources=total_sources,
        results=results,
    )

    log_run_summary(logger, results)

    logger.log("")
    logger.log("========== Batch summary ==========")
    logger.log(
        f"Sources completed: "
        f"{batch_result.completed_count}/{total_sources}"
    )
    logger.log(f"Sources attempted: {len(results)}")
    logger.log(
        f"Sources not started: {batch_result.not_started_count}"
    )

    if batch_outcome == BATCH_FAILED:
        logger.log(
            "Batch outcome: Stopped due to source failure "
            "or review requirement."
        )

    elif batch_outcome == BATCH_STOPPED:
        logger.log("Batch outcome: Stopped at user's request.")

    else:
        logger.log("Batch outcome: Completed.")

    if cli and batch_outcome == BATCH_FAILED:
        log_cli_action_notice(logger, results[-1])

    return batch_result


def run_nointro_terms_command(logger, input_fn=input):
    """Handle version-aware, explicit DAT-o-MATIC consent."""
    if not nointro_terms_acceptance_pending(STATE_DIR):
        logger.log(
            "No outstanding DAT-o-MATIC Terms acceptance "
            "requirement is recorded."
        )
        logger.log(
            "No acceptance request will be submitted."
        )
        logger.log(
            "Run python -m dat_curator nointro to check "
            "whether DAT-o-MATIC requires acceptance."
        )
        return False

    logger.log("DAT-o-MATIC Terms and Conditions")
    logger.log(f"Terms: {DATOMATIC_TERMS_URL}")
    logger.log("")

    # Offer a cancellation opportunity before network access.
    answer = input_fn(
        "Check the current Terms before acceptance? [y/N]: "
    ).strip().lower()

    if answer != "y":
        logger.log("Terms acceptance cancelled. No request was made.")
        return False

    cookie_path = (
        CACHE_DIR / "nointro" / "datomatic_cookies.txt"
    )
    acceptance_path = (
        CACHE_DIR / "nointro" / "terms_acceptance.json"
    )

    try:
        session = NointroSession(cookie_path)

        fingerprint, review_required = (
            check_terms_review_required(
                session,
                acceptance_path,
            )
        )

        reviewed_fingerprint = None

        if review_required:
            logger.log("")
            logger.log(
                "First-time acceptance or changed Terms detected."
            )
            logger.log(
                "Open the following page in your browser "
                "and review the Terms:"
            )
            logger.log(DATOMATIC_TERMS_URL)
            logger.log("")
            logger.log(
                "After reviewing the document, type REVIEWED "
                "to acknowledge that you have reviewed it."
            )

            answer = input_fn(
                "Review acknowledgement: "
            ).strip()

            if answer != "REVIEWED":
                logger.log(
                    "Terms review not acknowledged. "
                    "Acceptance cancelled."
                )
                return False

            reviewed_fingerprint = fingerprint

        else:
            logger.log(
                "The Terms match the previously accepted version."
            )
            logger.log(
                "Another review is not required."
            )

        logger.log("")
        logger.log(
            "Type ACCEPT to explicitly accept the current "
            "DAT-o-MATIC Terms, or press Enter to cancel."
        )

        answer = input_fn("Your choice: ").strip()

        if answer != "ACCEPT":
            logger.log(
                "Terms acceptance cancelled. "
                "No acceptance was submitted."
            )
            return False

        accepted = accept_current_terms(
            session,
            acceptance_path,
            confirmed=True,
            reviewed_fingerprint=reviewed_fingerprint,
        )

    except (
        TermsDocumentError,
        NointroTermsRequired,
        OSError,
        ValueError,
    ) as error:
        logger.log(f"Terms acceptance failed: {error}")
        return False

    if accepted:
        resolve_nointro_terms_acceptance(STATE_DIR)

        logger.log(
            "DAT-o-MATIC Terms accepted and Downloads "
            "access verified."
        )
        logger.log(
            "The accepted Terms fingerprint has been recorded."
        )
        return True

    logger.log(
        "DAT-o-MATIC Terms acceptance was not completed."
    )
    return False


def run_command(command, logger):
    if command == "gui":
        from .gui import run_gui

        run_gui(logger)
        return

    if command == "nointro-terms":
        run_nointro_terms_command(logger)
        return

    if command in SOURCE_LABELS:
        result = run_source_command(command, logger)
        if not log_cli_action_notice(logger, result):
            log_source_result(logger, result)
        return

    if command == "deploy":
        logger.log("Local-only deployment is not implemented yet.")
        return

    if command == "status":
        log_status_report(logger)
        return

    if command == "all":
        run_all_sources(logger, cli=True)
