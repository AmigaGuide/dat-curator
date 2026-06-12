from pathlib import Path


PROJECT_ROOT = Path.cwd()
PACKAGE_DIR = Path(__file__).resolve().parent

CONFIG_DIR = PROJECT_ROOT / "config"
SOURCES_DIR = CONFIG_DIR / "sources"

DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
STATE_DIR = DATA_DIR / "state"
LOGS_DIR = PROJECT_ROOT / "logs"

TEMPLATES_DIR = PACKAGE_DIR / "templates"

CONFIG_FILE = CONFIG_DIR / "config.yaml"
CONFIG_EXAMPLE_FILE = TEMPLATES_DIR / "config.example.yaml"
GUI_NOTES_FILE = TEMPLATES_DIR / "gui_notes.yaml"


def ensure_folders():
    for folder in (CONFIG_DIR, SOURCES_DIR, DATA_DIR, CACHE_DIR, STATE_DIR, LOGS_DIR):
        folder.mkdir(parents=True, exist_ok=True)
