"""Read and persist Redump companion download preferences."""

import os
import re
import tempfile
from pathlib import Path

from .yaml_utils import load_yaml

DEFAULTS = {"download_cuesheets": True, "download_sbi": False}


def read_redump_options(path):
    """Absent settings preserve historic CUE=yes, SBI=no behaviour."""
    path = Path(path)
    config = load_yaml(path)
    if not isinstance(config, dict):
        raise ValueError("Invalid Redump YAML document.")
    settings = config.get("settings", {})
    if not isinstance(settings, dict):
        raise ValueError("Redump settings must be a mapping.")
    result = {}
    for key, default in DEFAULTS.items():
        value = settings.get(key, default)
        if not isinstance(value, bool):
            raise ValueError(f"Redump setting {key} must be true or false.")
        result[key] = value
    return result


def save_redump_option(path, option, enabled):
    """Change one boolean without reformatting selections or other YAML."""
    if option not in DEFAULTS:
        raise ValueError("Unknown Redump option.")
    if not isinstance(enabled, bool):
        raise ValueError("Redump option must be true or false.")
    path = Path(path)
    before = path.read_bytes()
    newline = "\r\n" if b"\r\n" in before else "\n"
    content = before.decode("utf-8")
    config = load_yaml(path)
    if not isinstance(config, dict):
        raise ValueError("Invalid Redump YAML document.")
    settings = config.get("settings", {})
    if not isinstance(settings, dict):
        raise ValueError("Redump settings must be a mapping.")
    for key in DEFAULTS:
        if key in settings and not isinstance(settings[key], bool):
            raise ValueError(f"Redump setting {key} must be true or false.")

    positions = list(re.finditer(r"(?m)^settings:[ \t]*(?:\r?\n)", content))
    if len(positions) > 1:
        raise ValueError("Multiple settings sections detected.")
    if positions:
        start = positions[0].end()
        following = re.search(r"(?m)^[^#\s][^\r\n]*:[ \t]*(?:\r?\n|$)", content[start:])
        end = start + following.start() if following else len(content)
        block = content[start:end]
        pattern = re.compile(r"(?m)^(  " + re.escape(option) + r":[ \t]*)(true|false)([ \t]*(?:#.*?)?)(\r?\n|$)", re.IGNORECASE)
        found = list(pattern.finditer(block))
        if len(found) > 1:
            raise ValueError("Duplicate Redump preference detected.")
        value = 'true' if enabled else 'false'
        if found:
            match = found[0]
            block = block[:match.start()] + match.group(1) + value + match.group(3) + match.group(4) + block[match.end():]
        else:
            block = f"  {option}: {value}{newline}" + block
        changed = content[:start] + block + content[end:]
    else:
        # Insert before the Download selection tree; retain original YAML text.
        position = re.search(r"(?m)^download:[ \t]*(?:\r?\n)", content)
        if not position:
            raise ValueError("Cannot locate Download section in Redump YAML.")
        changed = (content[:position.start()] + f"settings:{newline}  {option}: {'true' if enabled else 'false'}{newline}{newline}" + content[position.start():])
    if changed == content:
        return False

    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', prefix='.redump-options-', suffix='.yaml', dir=path.parent, delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(changed.encode('utf-8'))
        checked = load_yaml(tmp)
        if checked.get('settings', {}).get(option) is not enabled:
            raise ValueError("Redump preference save verification failed.")
        os.replace(tmp, path)
        tmp = None
        return True
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
