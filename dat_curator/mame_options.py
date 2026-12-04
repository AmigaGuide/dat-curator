"""Read and save MAME-family GUI preferences without reformatting YAML."""

import os
import re
import tempfile
from pathlib import Path

from .yaml_utils import load_yaml

STRIP_KEY = "strip_versions_from_non_update_folders"
UPDATE_KEY = "download_update_sets"


def read_mame_options(path):
    """Return strip-version and Update sets preferences.

    Until migration, infer the absent Update sets flag from existing download
    selections, avoiding an unexpected change in the displayed preference.
    """
    config = load_yaml(path)
    if not isinstance(config, dict):
        raise ValueError("Invalid MAME YAML document.")
    settings = config.get("settings", {})
    if not isinstance(settings, dict):
        raise ValueError("Invalid MAME settings section.")
    strip = settings.get(STRIP_KEY, True)
    if not isinstance(strip, bool):
        raise ValueError(f"MAME setting {STRIP_KEY} must be true or false.")
    updates = settings.get(UPDATE_KEY)
    if updates is None:
        download = config.get("download", {})
        if not isinstance(download, dict):
            raise ValueError("Invalid MAME download section.")
        update_entries = download.get("MAME Update sets", {})
        updates = isinstance(update_entries, dict) and bool(update_entries)
    if not isinstance(updates, bool):
        raise ValueError(f"MAME setting {UPDATE_KEY} must be true or false.")
    return {STRIP_KEY: strip, UPDATE_KEY: updates}


def save_mame_option(path, option, enabled, *, source_label="MAME", require_initial=False):
    """Update one settings scalar, preserving all unrelated YAML and comments."""
    if option not in (STRIP_KEY, UPDATE_KEY):
        raise ValueError(f"Unknown {source_label} option.")
    if not isinstance(enabled, bool):
        raise ValueError(f"{source_label} option must be true or false.")
    path = Path(path)
    before = path.read_bytes()
    # Preserve existing Windows or Unix line endings.
    newline = "\r\n" if b"\r\n" in before else "\n"
    text = before.decode("utf-8")
    config = load_yaml(path)
    if not isinstance(config, dict) or not isinstance(config.get("settings"), dict):
        raise ValueError(f"{source_label} configuration lacks a settings mapping.")
    if require_initial:
        setup = config.get("setup")
        if not isinstance(setup, dict) or setup.get("status") != "initial":
            raise ValueError(f"{source_label} folder naming is only editable before inventory generation.")
    settings = config["settings"]
    if option in settings and not isinstance(settings[option], bool):
        raise ValueError(f"{source_label} setting {option} must be true or false.")
    # Match only the top-level settings section, never guidance or selections.
    matches = list(re.finditer(r"(?m)^settings:[ \t]*(?:\r?\n)", text))
    if len(matches) != 1:
        raise ValueError(f"Cannot uniquely locate {source_label} settings section.")
    start = matches[0].end()
    next_section = re.search(r"(?m)^[^#\s][^\r\n]*:[ \t]*(?:\r?\n|$)", text[start:])
    end = start + next_section.start() if next_section else len(text)
    block = text[start:end]
    setting_pattern = re.compile(r"(?m)^(  " + re.escape(option) + r":[ \t]*)(true|false)([ \t]*(?:#.*?)?)(\r?\n|$)", re.IGNORECASE)
    found = list(setting_pattern.finditer(block))
    scalar = 'true' if enabled else 'false'
    if len(found) > 1:
        raise ValueError(f"Duplicate {source_label} setting; manual review required.")
    if found:
        m = found[0]
        block = block[:m.start()] + m.group(1) + scalar + m.group(3) + m.group(4) + block[m.end():]
    else:
        # Insert at start of settings; no other keys or comments are rewritten.
        block = f"  {option}: {scalar}{newline}" + block
    updated = text[:start] + block + text[end:]
    if updated == text:
        return False
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', prefix='.mame-option-', suffix='.yaml', dir=path.parent, delete=False) as file:
            tmp = Path(file.name)
            file.write(updated.encode('utf-8'))
        checked = load_yaml(tmp)
        if checked.get('settings', {}).get(option) is not enabled:
            raise ValueError(f'{source_label} setting verification failed.')
        if path.read_bytes() != before:
            raise ValueError(f"{source_label} configuration changed while saving.")
        os.replace(tmp, path)
        tmp = None
        return True
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
