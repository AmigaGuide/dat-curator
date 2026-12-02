import re

from .paths import CONFIG_EXAMPLE_FILE
from .yaml_utils import load_yaml, save_yaml


USER_EDITABLE_PATHS = {
    ("archive", "keep_versions"),
    ("display", "size_units"),

    ("romvault", "datroot_parent"),
    ("romvault", "tosort"),

    ("safety", "allow_datroot_cleanup"),

    ("sources", "redump", "enabled"),
    ("sources", "redump", "romset_folder"),
    ("sources", "redump", "bios_folder"),

    ("sources", "nointro", "enabled"),
    ("sources", "nointro", "check_supplemental_dats"),
    ("sources", "nointro", "romset_folder"),

    ("sources", "mame", "enabled"),
    ("sources", "mame", "romset_folder"),

    ("sources", "mameref", "enabled"),
    ("sources", "mameref", "romset_folder"),

    ("sources", "hbmame", "enabled"),
    ("sources", "hbmame", "romset_folder"),

    ("sources", "nonmame", "enabled"),
    ("sources", "nonmame", "romset_folder"),

    ("sources", "teknoparrot", "enabled"),
    ("sources", "teknoparrot", "romset_folder"),
}


def get_nested_value(data, path):
    current = data

    for key in path:
        if not isinstance(current, dict):
            return None

        if key not in current:
            return None

        current = current[key]

    return current


def set_nested_value(data, path, value):
    current = data

    for key in path[:-1]:
        current = current.setdefault(key, {})

    current[path[-1]] = value


def merge_user_values_into_template(user_config, template_config):
    merged = template_config.copy()

    for path in USER_EDITABLE_PATHS:
        value = get_nested_value(user_config, path)

        if value is not None:
            set_nested_value(merged, path, value)

    return merged


def rewrite_config_from_template(config_path):
    user_config = load_yaml(config_path)
    template_config = load_yaml(CONFIG_EXAMPLE_FILE)

    merged_config = merge_user_values_into_template(
        user_config=user_config,
        template_config=template_config,
    )

    save_yaml(config_path, merged_config)


def set_source_enabled(config_path, source_name, enabled):
    user_config = load_yaml(config_path)
    template_config = load_yaml(CONFIG_EXAMPLE_FILE)

    config = merge_user_values_into_template(
        user_config=user_config,
        template_config=template_config,
    )

    sources = config.get("sources")

    if not isinstance(sources, dict):
        raise ValueError("config.yaml does not contain a valid sources section.")

    source_config = sources.get(source_name)

    if not isinstance(source_config, dict):
        raise ValueError(
            f"config.yaml does not contain a valid sources.{source_name} section."
        )

    source_config["enabled"] = bool(enabled)

    save_yaml(config_path, config)


def set_nointro_supplemental_checking(config_path, enabled):
    """Enable or disable No-Intro supplemental DAT checking."""
    if not isinstance(enabled, bool):
        raise ValueError(
            "No-Intro supplemental checking must be true or false."
        )

    user_config = load_yaml(config_path)
    template_config = load_yaml(CONFIG_EXAMPLE_FILE)

    config = merge_user_values_into_template(
        user_config=user_config,
        template_config=template_config,
    )

    sources = config.get("sources", {})
    nointro = sources.get("nointro")

    if not isinstance(nointro, dict):
        raise ValueError(
            "config.yaml has no valid sources.nointro section."
        )

    nointro["check_supplemental_dats"] = enabled

    save_yaml(config_path, config)


def save_global_settings(
    config_path,
    datroot_parent,
    tosort,
    keep_versions,
    allow_datroot_cleanup,
    size_units=None,
):
    """Save global GUI settings into config.yaml."""
    user_config = load_yaml(config_path)
    template_config = load_yaml(CONFIG_EXAMPLE_FILE)

    config = merge_user_values_into_template(
        user_config=user_config,
        template_config=template_config,
    )

    set_nested_value(config, ("romvault", "datroot_parent"), datroot_parent)
    set_nested_value(config, ("romvault", "tosort"), tosort)
    set_nested_value(config, ("archive", "keep_versions"), keep_versions)
    set_nested_value(
        config,
        ("safety", "allow_datroot_cleanup"),
        bool(allow_datroot_cleanup),
    )

    if size_units is not None:
        if size_units not in {"binary", "decimal"}:
            raise ValueError("Unknown DAT size display units.")
        set_nested_value(config, ("display", "size_units"), size_units)

    save_yaml(config_path, config)


def safe_folder_name(name):
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip()


def redump_archive_folder_name(platform, artefact_type):
    # Windows strips trailing dots/spaces from directory components.
    if artefact_type == "bios_datfile":
        return safe_folder_name(f"{platform} BIOS").rstrip(" .")

    return safe_folder_name(platform).rstrip(" .")


def unquote_yaml_value(value):
    value = value.strip()

    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
        value = value.replace('\\"', '"').replace("\\\\", "\\")

    return value


def source_is_enabled(config_path, source_name):
    current_section = []

    with config_path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.rstrip("\n")

            if not line.strip() or line.lstrip().startswith("#"):
                continue

            indent = len(line) - len(line.lstrip(" "))
            stripped = line.strip()

            if stripped.endswith(":"):
                level = indent // 2
                current_section = current_section[:level]
                current_section.append(stripped[:-1])
                continue

            if ":" not in stripped:
                continue

            key, value = stripped.split(":", 1)
            path_key = tuple(current_section + [key.strip()])

            if path_key == ("sources", source_name, "enabled"):
                return unquote_yaml_value(value).casefold() == "true"

    return False
