import argparse

from . import __version__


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

    subparsers.add_parser(
        "recovery",
        help="Inspect unfinished deployment transactions without modifying them.",
    )

    subparsers.add_parser(
        "all",
        help="Run all supported sources.",
    )

    subparsers.add_parser(
        "gui",
        help="Launch the experimental Tkinter GUI.",
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s v{__version__}",
    )

    return parser
