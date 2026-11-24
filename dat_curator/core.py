import shutil
import urllib.error
import json
import zipfile
import yaml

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
from .paths import (
    CACHE_DIR,
    CONFIG_EXAMPLE_FILE,
    CONFIG_FILE,
    PROJECT_ROOT,
    SOURCES_DIR,
    STATE_DIR,
)
from .redump import initialise_redump_first_run
from .teknoparrot import run_teknoparrot
from .teknoparrot_deploy import TeknoParrotDeploymentError
from .utils import source_is_enabled
from .status import log_status_report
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
    log_source_result,
    save_source_result,
    nointro_terms_acceptance_pending,
    resolve_nointro_terms_acceptance,
)
from .gui import run_gui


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


def create_main_config_if_missing(logger):
    if CONFIG_FILE.exists():
        return

    if CONFIG_EXAMPLE_FILE.exists():
        shutil.copyfile(CONFIG_EXAMPLE_FILE, CONFIG_FILE)
        logger.log(f"Created local config from template: {CONFIG_FILE}")
        return

    raise FileNotFoundError(
        f"Missing configuration template: {CONFIG_EXAMPLE_FILE}"
    )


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


def run_source_command(command, logger):
    """Run one source and persist its resulting runtime state."""
    result = _run_source_command(command, logger)

    if isinstance(result, SourceResult):
        save_source_result(STATE_DIR, result)

    return result


def run_all_sources(logger):
    logger.log("Running all enabled sources.")
    logger.log(
        "This command is intended for already-configured sources."
    )
    logger.log(
        "For first-time setup, run each source individually."
    )

    results = []

    for source_name, source_label in SOURCE_LABELS.items():
        logger.log("")
        logger.log(f"========== {source_label} ==========")

        result = run_source_command(source_name, logger)
        results.append(result)

    log_run_summary(logger, results)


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
        run_gui(logger)
        return

    if command == "nointro-terms":
        run_nointro_terms_command(logger)
        return

    if command in SOURCE_LABELS:
        result = run_source_command(command, logger)
        log_source_result(logger, result)
        return

    if command == "deploy":
        logger.log("Local-only deployment is not implemented yet.")
        return

    if command == "status":
        log_status_report(logger)
        return

    if command == "all":
        run_all_sources(logger)
