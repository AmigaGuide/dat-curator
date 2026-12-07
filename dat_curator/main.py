import urllib.error

from . import __version__
from .cli import build_parser
from .deployment_recovery import report_recovery_status, run_recovery_action
from .deployment_journal import run_terminal_prune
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
        if args.recovery_action is None:
            success = report_recovery_status(PROJECT_ROOT)
        elif args.recovery_action == "prune":
            success = run_terminal_prune(PROJECT_ROOT, apply=args.apply)
        else:
            success = run_recovery_action(
                PROJECT_ROOT, args.recovery_action,
                args.source, args.transaction,
            )
        if not success:
            raise SystemExit(1)

        return

    if args.command == "statistics":
        from .dat_statistics import run_statistics_export, run_statistics_refresh

        if args.source == "export":
            success = run_statistics_export(PROJECT_ROOT)
        else:
            success = run_statistics_refresh(PROJECT_ROOT, args.source)
        if not success:
            raise SystemExit(1)
        return

    from .configuration import configuration_required, inspect_configuration, run_setup

    if args.command == "setup":
        if not run_setup():
            raise SystemExit(1)
        return

    # The GUI manages configuration readiness through its Settings panel.
    # Never initialise sources via an invalid CLI.
    if args.command != "gui":
        state = inspect_configuration()
        if not state.ready:
            configuration_required(state.issues)
            if args.command != "status":
                raise SystemExit(1)
            return

    from .core import run_command
    from .logger import Logger

    if args.command not in ("gui", "review"):
        ensure_folders()

    logger = Logger(LOGS_DIR)
    logger.log(f"dat-curator v{__version__} started.")

    try:
        if args.command == "review":
            from .cli_review import run_inventory_review

            if not run_inventory_review(PROJECT_ROOT, args.source, emit=logger.log):
                raise SystemExit(1)
            return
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
