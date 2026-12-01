import urllib.error

from . import __version__
from .cli import build_parser
from .core import create_main_config_if_missing, run_command
from .deployment_recovery import report_recovery_status
from .logger import Logger
from .paths import PROJECT_ROOT, LOGS_DIR, ensure_folders


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        return

    # Recovery inspection must not initialise directories,
    # create configuration, write logs or change deployment state.
    if args.command == "recovery":
        if not report_recovery_status(PROJECT_ROOT):
            raise SystemExit(1)

        return

    ensure_folders()

    logger = Logger(LOGS_DIR)
    logger.log(f"dat-curator v{__version__} started.")

    try:
        create_main_config_if_missing(logger)
    except FileNotFoundError as error:
        logger.log("dat-curator stopped.")
        logger.log(str(error))
        return

    try:
        run_command(args.command, logger)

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
