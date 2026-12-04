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


class _MainConfigLoader(yaml.SafeLoader):
    """Reject ambiguous duplicate keys in the global configuration."""


def _unique_mapping(loader, node):
    loader.flatten_mapping(node)
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        try:
            duplicate = key in mapping
        except TypeError as error:
            raise yaml.YAMLError("Invalid configuration mapping key.") from error
        if duplicate:
            raise yaml.YAMLError(f"Duplicate configuration key: {key!r}")
        mapping[key] = loader.construct_object(value_node)
    return mapping


_MainConfigLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping,
)


def parse_main_config(text):
    """Read global YAML without interpreting duplicate keys or non-mappings."""
    data = yaml.load(text, Loader=_MainConfigLoader)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml must contain a YAML mapping.")
    return data


def load_main_config(path):
    return parse_main_config(path.read_text(encoding="utf-8"))


def save_yaml_atomic(path, data):
    """Write validated YAML to a sibling temporary file, then replace it."""
    import os
    import tempfile

    content = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    if parse_main_config(content) != data:
        raise ValueError("Configuration did not survive YAML serialisation.")

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n",
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
            delete=False,
        ) as file:
            temporary = type(path)(file.name)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
