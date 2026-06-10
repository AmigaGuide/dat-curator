import re
import yaml


def set_source_enabled(config_path, source_name, enabled):
    """Set a source enabled flag in config.yaml while preserving other fields."""
    with config_path.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    sources = config.get("sources")

    if not isinstance(sources, dict):
        raise ValueError("config.yaml does not contain a valid sources section.")

    source_config = sources.get(source_name)

    if not isinstance(source_config, dict):
        raise ValueError(
            f"config.yaml does not contain a valid sources.{source_name} section."
        )

    source_config["enabled"] = bool(enabled)

    with config_path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(
            config,
            file,
            sort_keys=False,
            allow_unicode=True,
        )


def safe_folder_name(name):
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip()


def redump_archive_folder_name(platform, artefact_type):
    if artefact_type == "bios_datfile":
        return safe_folder_name(f"{platform} BIOS")

    return safe_folder_name(platform)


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
