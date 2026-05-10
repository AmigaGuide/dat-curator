from pathlib import Path
import shutil

from .redump import initialise_redump_first_run
from .logger import Logger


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


def create_main_config_if_missing():
    if CONFIG_FILE.exists():
        return

    if CONFIG_EXAMPLE_FILE.exists():
        shutil.copyfile(CONFIG_EXAMPLE_FILE, CONFIG_FILE)
        print(f"Created local config from template: {CONFIG_FILE}")
        return

    raise FileNotFoundError(
        f"Missing configuration template: {CONFIG_EXAMPLE_FILE}"
    )


def main():
    ensure_folders()
    create_main_config_if_missing()

    logger = Logger(LOGS_DIR)   # ← create first

    logger.log("dat-curator started.")  # ← now safe

    redump_yaml = SOURCES_DIR / "redump.yaml"

    if not redump_yaml.exists():
        logger.log("dat-curator: first run detected.")
        logger.log("Initialising Redump source...")

    try:
        initialise_redump_first_run(
            sources_dir=SOURCES_DIR,
            cache_dir=CACHE_DIR,
            state_dir=STATE_DIR,
            logger=logger,
        )
    except KeyboardInterrupt:
        print()
        logger.log("User aborted (Ctrl+C). dat-curator stopped.")
    except RuntimeError as error:
        print()
        logger.log("dat-curator stopped.")
        logger.log(str(error))
