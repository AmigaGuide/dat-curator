from pathlib import Path

from .redump import initialise_redump_first_run


PROJECT_ROOT = Path.cwd()

CONFIG_DIR = PROJECT_ROOT / "config"
SOURCES_DIR = CONFIG_DIR / "sources"
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
STATE_DIR = DATA_DIR / "state"
LOGS_DIR = PROJECT_ROOT / "logs"

CONFIG_FILE = CONFIG_DIR / "config.yaml"


def ensure_folders():
    for folder in (CONFIG_DIR, SOURCES_DIR, DATA_DIR, CACHE_DIR, STATE_DIR, LOGS_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def create_main_config_if_missing():
    if CONFIG_FILE.exists():
        return

    CONFIG_FILE.write_text(
        """# dat-curator main configuration
#
# Edit these paths before downloading DATs or staging content.
# Use forward slashes or escaped backslashes on Windows.

romvault:
  dats_folder: "C:/Path/To/RomVault/DatRoot"
  incoming_folder: "C:/Path/To/RomVault/ToSort"

sources:
  redump:
    enabled: true
    primary_url: "http://redump.org/downloads/"
    mirror_url: "https://old.redump.info/downloads/"
""",
        encoding="utf-8",
    )


def main():
    ensure_folders()
    create_main_config_if_missing()

    # Detect first run (no Redump YAML yet)
    redump_yaml = SOURCES_DIR / "redump.yaml"

    if not redump_yaml.exists():
        print("dat-curator: first run detected.")
        print("Initialising Redump source...\n")

    initialise_redump_first_run(
        sources_dir=SOURCES_DIR,
        cache_dir=CACHE_DIR,
        state_dir=STATE_DIR,
    )
    
