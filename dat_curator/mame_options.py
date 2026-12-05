"""Read and save MAME-family GUI preferences without reformatting YAML."""

from copy import deepcopy
import json
import os
import re
import tempfile
from pathlib import Path

import yaml

from .yaml_utils import load_yaml, parse_main_config, METADATA_KEYS
from .archive_inspection import validate_destination

STRIP_KEY = "strip_versions_from_non_update_folders"
UPDATE_KEY = "download_update_sets"


def read_mame_options(path):
    """Return folder naming and the legacy Update sets preference.

    The Update sets flag is retained here for compatibility with old
    configurations; MAME deployment now uses individual family selections.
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


def versionless_folder_name(name, category, source_label):
    """Use the same naming rules as initial inventory generation."""
    if category == f"{source_label} Update sets":
        return name
    pattern = r"\b0\.\d+(?:\.\d+)?\s+" if source_label == "HBMAME" else r"\b0\.\d+\s+"
    return re.sub(pattern, "", name).strip()


def update_generated_destinations(text, config, enabled, source_label):
    """Rewrite only scalar mappings that exactly match a generated default.

    The two possible default values are recognised independently of the old
    checkbox setting, which may have been changed without updating mappings.
    A manually chosen name identical to a generated default is indistinguishable
    from that default; all other destinations remain untouched.
    """
    if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(text, Loader=yaml.SafeLoader)):
        raise ValueError(f"Cannot safely update aliased {source_label} folder mappings.")
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    replacements = []

    def items(node):
        if not isinstance(node, yaml.MappingNode):
            raise ValueError(f"Invalid {source_label} mapping.")
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.tag != "tag:yaml.org,2002:str":
                raise ValueError(f"Invalid {source_label} mapping key.")
            yield key.value, value

    expected = deepcopy(config)
    for section, section_node in items(root):
        if section not in ("download", "skip"):
            continue
        if config[section] == [] or config[section] is None:
            continue
        for category, category_node in items(section_node):
            if category in METADATA_KEYS or category in (
                f"{source_label} Update sets", "MAME EXTRAs full sets",
            ):
                continue

            def rewrite_entries(node, mapping, allow_subsection):
                for name, value in items(node):
                    if name in METADATA_KEYS:
                        continue
                    if isinstance(value, yaml.MappingNode) and allow_subsection:
                        rewrite_entries(value, mapping[name], False)
                        continue
                    if not isinstance(mapping[name], str) or not isinstance(value, yaml.ScalarNode):
                        raise ValueError(f"Invalid {source_label} destination: {name}")
                    versionless = versionless_folder_name(name, category, source_label)
                    target = versionless if enabled else name
                    if mapping[name] not in (name, versionless) or mapping[name] == target:
                        continue
                    validate_destination(target)
                    replacements.append((value.start_mark.index, value.end_mark.index,
                                         json.dumps(target, ensure_ascii=False)))
                    mapping[name] = target

            rewrite_entries(category_node, expected[section][category], True)

    # Refuse ambiguous aliases rather than modifying their shared definition.
    last_start = len(text)
    for start, end, replacement in sorted(replacements, reverse=True):
        if end > last_start:
            raise ValueError(f"Ambiguous {source_label} destination mapping.")
        text = text[:start] + replacement + text[end:]
        last_start = start
    if parse_main_config(text) != expected:
        raise ValueError(f"{source_label} destination mapping verification failed.")
    return text, expected


def save_mame_option(path, option, enabled, *, source_label="MAME", require_initial=False):
    """Atomically update a preference and its generated folder mappings."""
    if option not in (STRIP_KEY, UPDATE_KEY):
        raise ValueError(f"Unknown {source_label} option.")
    if not isinstance(enabled, bool):
        raise ValueError(f"{source_label} option must be true or false.")
    path = Path(path)
    before = path.read_bytes()
    # Preserve existing Windows or Unix line endings.
    newline = "\r\n" if b"\r\n" in before else "\n"
    text = before.decode("utf-8")
    config = parse_main_config(text)
    if not isinstance(config.get("settings"), dict):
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
    expected = deepcopy(config)
    expected["settings"][option] = enabled
    if parse_main_config(updated) != expected:
        raise ValueError(f"{source_label} setting verification failed.")
    if option == STRIP_KEY and not require_initial:
        updated, expected = update_generated_destinations(
            updated, expected, enabled, source_label,
        )
    if updated == text:
        return False
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', prefix='.mame-option-', suffix='.yaml', dir=path.parent, delete=False) as file:
            tmp = Path(file.name)
            file.write(updated.encode('utf-8'))
            file.flush()
            os.fsync(file.fileno())
        checked = load_yaml(tmp)
        if checked != expected or checked.get('settings', {}).get(option) is not enabled:
            raise ValueError(f'{source_label} setting verification failed.')
        if path.read_bytes() != before:
            raise ValueError(f"{source_label} configuration changed while saving.")
        os.replace(tmp, path)
        tmp = None
        return True
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
