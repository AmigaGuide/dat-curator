import argparse

from . import __version__
from .deployment_manifest import SOURCES


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dat-curator",
        description="Curated DAT acquisition and deployment helper for ROM managers. "
        "The GUI is recommended; command-line workflows are experimental.",
    )

    subparsers = parser.add_subparsers(
        dest="command",
        metavar="command",
    )

    subparsers.add_parser(
        "setup",
        help="Interactively configure global deployment settings.",
    )

    subparsers.add_parser(
        "redump",
        help="Check/download Redump content and deploy it to configured folders.",
    )

    subparsers.add_parser(
        "nointro",
        help="Check/import No-Intro content and deploy it to configured folders.",
    )

    subparsers.add_parser(
        "nointro-terms",
        help="Explicitly accept DAT-o-MATIC Terms for No-Intro access.",
    )

    review = subparsers.add_parser(
        "review", help="Interactively reconcile a later No-Intro or Redump inventory review.",
    )
    review.add_argument("source", choices=("nointro", "redump"))

    subparsers.add_parser(
        "mame",
        help="Check/download MAME DAT content and deploy to configured folders.",
    )

    subparsers.add_parser(
        "mameref",
        help="Check/download MAME Reference Sets and deploy them to configured folders.",
    )

    subparsers.add_parser(
        "hbmame",
        help="Check/download HBMAME content and deploy it to configured folders.",
    )

    subparsers.add_parser(
        "nonmame",
        help="Check/download NonMAME content and deploy it to configured folders.",
    )

    subparsers.add_parser(
        "teknoparrot",
        help="Check/download TeknoParrot content and deploy it to configured folders.",
    )

    subparsers.add_parser(
        "deploy",
        help="Deploy local archive content only, without online checks. Not implemented yet.",
    )

    subparsers.add_parser(
        "status",
        help="Show derived workflow status for all supported sources.",
    )

    statistics = subparsers.add_parser(
        "statistics", help="Refresh offline DAT statistics or export a distributable baseline.",
    )
    statistics.add_argument(
        "source", nargs="?", choices=sorted(SOURCES) + ["export"],
        help="Refresh one source, or export bundled reference statistics; omit to refresh all.",
    )

    recovery = subparsers.add_parser(
        "recovery",
        help="Inspect or explicitly recover an unfinished deployment transaction.",
    )
    recovery_actions = recovery.add_subparsers(dest="recovery_action")
    for action, help_text in (
        ("resume", "Resume and finalise the recorded deployment."),
        ("rollback", "Restore the original recorded deployment."),
    ):
        command = recovery_actions.add_parser(action, help=help_text)
        command.add_argument("source", choices=sorted(SOURCES))
        command.add_argument("transaction", help="Exact transaction directory name")

    prune = recovery_actions.add_parser(
        "prune", help="Preview or reclaim verified completed transaction payloads.",
    )
    prune.add_argument(
        "--apply", action="store_true", help="Request explicit confirmation to reclaim payloads.",
    )

    subparsers.add_parser(
        "all",
        help="Run all supported sources.",
    )

    subparsers.add_parser(
        "gui",
        help="Launch the recommended graphical interface.",
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s v{__version__}",
    )

    return parser
