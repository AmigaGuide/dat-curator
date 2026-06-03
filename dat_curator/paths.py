from pathlib import Path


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
