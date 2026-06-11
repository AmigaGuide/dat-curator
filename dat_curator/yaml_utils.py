import yaml


METADATA_KEYS = {
    "guidance_notes",
    "warning",
    "notes",
    "metadata",
}


def load_yaml(path):
    with path.open("r", encoding="utf-8") as file:
        return yaml.safe_load(file) or {}


def save_yaml(path, data):
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(
            data,
            file,
            sort_keys=False,
            allow_unicode=True,
        )


def remove_metadata_keys(value):
    """Return YAML data with metadata-only keys removed."""
    if isinstance(value, dict):
        cleaned = {}

        for key, item in value.items():
            if key in METADATA_KEYS:
                continue

            cleaned[key] = remove_metadata_keys(item)

        return cleaned

    if isinstance(value, list):
        return [remove_metadata_keys(item) for item in value]

    return value


def yaml_quote(value):
    """Return a double-quoted YAML-safe scalar string."""
    text = str(value)
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'
