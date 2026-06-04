import shutil
import urllib.error

from .hbmame import run_hbmame
from .mame import run_mame
from .mameref import run_mameref
from .nointro import run_nointro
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
from .utils import source_is_enabled
from .status import log_status_report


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

    initialise_redump_first_run(
        sources_dir=SOURCES_DIR,
        cache_dir=CACHE_DIR,
        state_dir=STATE_DIR,
        logger=logger,
    )


def run_source_command(command, logger):
    if not source_is_enabled(CONFIG_FILE, command):
        source_disabled_message(logger, SOURCE_LABELS[command], command)
        return

    if command == "redump":
        run_redump(logger)
        return

    source_functions = {
        "nointro": run_nointro,
        "mame": run_mame,
        "mameref": run_mameref,
        "hbmame": run_hbmame,
        "nonmame": run_nonmame,
        "teknoparrot": run_teknoparrot,
    }

    source_functions[command](
        logger=logger,
        sources_dir=SOURCES_DIR,
        state_dir=STATE_DIR,
        project_root=PROJECT_ROOT,
    )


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

        if not source_is_enabled(CONFIG_FILE, source_name):
            logger.log(f"{source_label} is disabled. Skipping.")
            results.append((source_label, "skipped"))
            continue

        try:
            run_source_command(source_name, logger)
            results.append((source_label, "completed"))

        except KeyboardInterrupt:
            raise

        except urllib.error.URLError as error:
            logger.log(f"{source_label} failed due to a network error.")
            logger.log(str(error))
            results.append((source_label, "failed"))

        except RuntimeError as error:
            logger.log(f"{source_label} failed.")
            logger.log(str(error))
            results.append((source_label, "failed"))

    logger.log("")
    logger.log("========== Run summary ==========")

    for source_label, status in results:
        logger.log(f"{source_label}: {status}")


def run_command(command, logger):
    if command in SOURCE_LABELS:
        run_source_command(command, logger)
        return

    if command == "deploy":
        logger.log("Local-only deployment is not implemented yet.")
        return

    if command == "status":
        log_status_report(logger)
        return

    if command == "all":
        run_all_sources(logger)
