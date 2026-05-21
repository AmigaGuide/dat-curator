import argparse
import shutil
from pathlib import Path
import urllib.error

from .logger import Logger
from .redump import initialise_redump_first_run
from .nointro import run_nointro


PROJECT_ROOT = Path.cwd()

CONFIG_DIR = PROJECT_ROOT / "config"
SOURCES_DIR = CONFIG_DIR / "sources"
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
STATE_DIR = DATA_DIR / "state"
LOGS_DIR = PROJECT_ROOT / "logs"

CONFIG_FILE = CONFIG_DIR / "config.yaml"
CONFIG_EXAMPLE_FILE = CONFIG_DIR / "config.example.yaml"


def ensure_folders():
    for folder in (CONFIG_DIR, SOURCES_DIR, DATA_DIR, CACHE_DIR, STATE_DIR, LOGS_DIR):
        folder.mkdir(parents=True, exist_ok=True)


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


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dat-curator",
        description="Curated DAT acquisition and deployment helper for ROM managers.",
    )

    subparsers = parser.add_subparsers(
        dest="command",
        metavar="command",
    )

    subparsers.add_parser(
        "redump",
        help="Check/download Redump content and deploy it to RomVault.",
    )

    subparsers.add_parser(
        "nointro",
        help="Check/import No-Intro content and deploy it to RomVault.",
    )

    subparsers.add_parser(
        "deploy",
        help="Deploy local archive content only, without online checks. Not implemented yet.",
    )

    subparsers.add_parser(
        "all",
        help="Run all supported sources.",
    )

    return parser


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


def main():
    ensure_folders()

    logger = Logger(LOGS_DIR)
    logger.log("dat-curator started.")

    try:
        create_main_config_if_missing(logger)
    except FileNotFoundError as error:
        logger.log("dat-curator stopped.")
        logger.log(str(error))
        return

    parser = build_parser()
    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        return

    try:
        if args.command == "redump":
            run_redump(logger)

        elif args.command == "nointro":
            run_nointro(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

        elif args.command == "deploy":
            logger.log("Local-only deployment is not implemented yet.")

        elif args.command == "all":
            logger.log("Running all supported sources.")
            
            logger.log("")
            logger.log("========== Redump ==========")
            run_redump(logger)
            
            logger.log("")
            logger.log("========== No-Intro ==========")
            run_nointro(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

    except KeyboardInterrupt:
        print()
        logger.log("User aborted (Ctrl+C). dat-curator stopped.")

    except urllib.error.URLError as error:
        print()
        logger.log("dat-curator stopped.")
        logger.log(f"Network error: {error}")

    except RuntimeError as error:
        print()
        logger.log("dat-curator stopped.")
        logger.log(str(error))
