import argparse
import shutil
from pathlib import Path
import urllib.error

from .logger import Logger
from .redump import initialise_redump_first_run
from .nointro import run_nointro
from .utils import source_is_enabled
from .mame import run_mame
from .mameref import run_mameref
from .hbmame import run_hbmame
from .nonmame import run_nonmame
from .teknoparrot import run_teknoparrot


PROJECT_ROOT = Path.cwd()

CONFIG_DIR = PROJECT_ROOT / "config"
SOURCES_DIR = CONFIG_DIR / "sources"
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
STATE_DIR = DATA_DIR / "state"
LOGS_DIR = PROJECT_ROOT / "logs"

CONFIG_FILE = CONFIG_DIR / "config.yaml"
CONFIG_EXAMPLE_FILE = CONFIG_DIR / "config.example.yaml"


def source_disabled_message(logger, source_label, source_name):
    logger.log(f"{source_label} is disabled in config/config.yaml.")
    logger.log(f"Set sources.{source_name}.enabled to true to use this source.")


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
        "mame",
        help="Check/import MAME DAT content. Deployment is not implemented yet.",
    )

    subparsers.add_parser(
        "mameref",
        help="Check/download MAME Reference Sets and deploy them to RomVault.",
    )

    subparsers.add_parser(
        "hbmame",
        help="Check/download HBMAME content and deploy it to RomVault.",
    )

    subparsers.add_parser(
        "nonmame",
        help="Check/download NonMAME content and deploy it to RomVault.",
    )

    subparsers.add_parser(
        "teknoparrot",
        help="Check/download TeknoParrot content and deploy it to RomVault.",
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
            if not source_is_enabled(CONFIG_FILE, "redump"):
                source_disabled_message(logger, "Redump", "redump")
                return

            run_redump(logger)

        elif args.command == "nointro":

            if not source_is_enabled(CONFIG_FILE, "nointro"):
                source_disabled_message(logger, "No-Intro", "nointro")
                return

            run_nointro(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

        elif args.command == "mame":
            if not source_is_enabled(CONFIG_FILE, "mame"):
                source_disabled_message(logger, "MAME", "mame")
                return

            run_mame(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

        elif args.command == "mameref":
            if not source_is_enabled(CONFIG_FILE, "mameref"):
                source_disabled_message(logger, "MAME Reference Sets", "mameref")
                return

            run_mameref(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

        elif args.command == "hbmame":
            if not source_is_enabled(CONFIG_FILE, "hbmame"):
                source_disabled_message(logger, "HBMAME", "hbmame")
                return

            run_hbmame(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

        elif args.command == "nonmame":
            if not source_is_enabled(CONFIG_FILE, "nonmame"):
                source_disabled_message(logger, "NonMAME", "nonmame")
                return
            run_nonmame(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

        elif args.command == "teknoparrot":
            if not source_is_enabled(CONFIG_FILE, "teknoparrot"):
                source_disabled_message(logger, "TeknoParrot", "teknoparrot")
                return

            run_teknoparrot(
                logger=logger,
                sources_dir=SOURCES_DIR,
                state_dir=STATE_DIR,
                project_root=PROJECT_ROOT,
            )

        elif args.command == "deploy":
            logger.log("Local-only deployment is not implemented yet.")

        elif args.command == "all":
            logger.log("Running all enabled sources.")
            logger.log(
                "This command is intended for already-configured sources."
            )
            logger.log(
                "For first-time setup, run each source individually."
            )

            if source_is_enabled(CONFIG_FILE, "redump"):
                logger.log("")
                logger.log("========== Redump ==========")

                run_redump(logger)

            else:
                logger.log("")
                logger.log("========== Redump ==========")
                logger.log("Redump is disabled. Skipping.")

            if source_is_enabled(CONFIG_FILE, "nointro"):
                logger.log("")
                logger.log("========== No-Intro ==========")

                run_nointro(
                    logger=logger,
                    sources_dir=SOURCES_DIR,
                    state_dir=STATE_DIR,
                    project_root=PROJECT_ROOT,
                )

            else:
                logger.log("")
                logger.log("========== No-Intro ==========")
                logger.log("No-Intro is disabled. Skipping.")

            if source_is_enabled(CONFIG_FILE, "mame"):
                logger.log("")
                logger.log("========== MAME ==========")

                run_mame(
                    logger=logger,
                    sources_dir=SOURCES_DIR,
                    state_dir=STATE_DIR,
                    project_root=PROJECT_ROOT,
                )
            else:
                logger.log("")
                logger.log("========== MAME ==========")
                logger.log("MAME is disabled. Skipping.")

            if source_is_enabled(CONFIG_FILE, "mameref"):
                logger.log("")
                logger.log("========== MAME Reference Sets ==========")

                run_mameref(
                    logger=logger,
                    sources_dir=SOURCES_DIR,
                    state_dir=STATE_DIR,
                    project_root=PROJECT_ROOT,
                )
            else:
                logger.log("")
                logger.log("========== MAME Reference Sets ==========")
                logger.log("MAME Reference Sets is disabled. Skipping.")

            if source_is_enabled(CONFIG_FILE, "hbmame"):
                logger.log("")
                logger.log("========== HBMAME ==========")

                run_hbmame(
                    logger=logger,
                    sources_dir=SOURCES_DIR,
                    state_dir=STATE_DIR,
                    project_root=PROJECT_ROOT,
                )
            else:
                logger.log("")
                logger.log("========== HBMAME ==========")
                logger.log("HBMAME is disabled. Skipping.")

            if source_is_enabled(CONFIG_FILE, "nonmame"):
                logger.log("")
                logger.log("========== NonMAME ==========")

                run_nonmame(
                    logger=logger,
                    sources_dir=SOURCES_DIR,
                    state_dir=STATE_DIR,
                    project_root=PROJECT_ROOT,
                )
            else:
                logger.log("")
                logger.log("========== NonMAME ==========")
                logger.log("NonMAME is disabled. Skipping.")

            if source_is_enabled(CONFIG_FILE, "teknoparrot"):
                logger.log("")
                logger.log("========== TeknoParrot ==========")

                run_teknoparrot(
                    logger=logger,
                    sources_dir=SOURCES_DIR,
                    state_dir=STATE_DIR,
                    project_root=PROJECT_ROOT,
                )
            else:
                logger.log("")
                logger.log("========== TeknoParrot ==========")
                logger.log("TeknoParrot is disabled. Skipping.")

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


if __name__ == "__main__":
    main()
