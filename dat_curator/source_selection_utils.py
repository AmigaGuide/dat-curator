"""Helpers for normalising source YAML download/skip selections."""

from .paths import SOURCES_DIR
from .yaml_utils import load_yaml, save_yaml


METADATA_KEYS = {
    "guidance_notes",
    "warning",
    "notes",
    "metadata",
    "supported_content",
    "ignored_content",
}


def load_source_selection_tree(source_name):
    """Load a source YAML file and return a normalised selection tree."""
    source_yaml = SOURCES_DIR / f"{source_name}.yaml"

    if not source_yaml.exists():
        return {
            "source": source_name,
            "tree": [],
        }

    config = load_yaml(source_yaml)

    download_tree = config.get("download", {})
    skip_tree = config.get("skip", {})

    merged_tree = {}

    merge_selection_tree(
        target=merged_tree,
        value=download_tree,
        selected=True,
    )

    merge_selection_tree(
        target=merged_tree,
        value=skip_tree,
        selected=False,
    )

    return {
        "source": source_name,
        "tree": mapping_to_nodes(merged_tree),
    }


def merge_selection_tree(target, value, selected):
    """Merge YAML selection data into a normalised nested mapping."""
    if not isinstance(value, dict):
        return

    for key, item in value.items():
        if key in METADATA_KEYS:
            continue

        if isinstance(item, dict):
            branch = target.setdefault(
                key,
                {
                    "type": "category",
                    "children": {},
                },
            )

            merge_selection_tree(
                target=branch["children"],
                value=item,
                selected=selected,
            )

        elif isinstance(item, list):
            branch = target.setdefault(
                key,
                {
                    "type": "category",
                    "children": {},
                },
            )

            for entry in item:
                label = str(entry)

                branch["children"][label] = {
                    "type": "item",
                    "selected": selected,
                    "yaml_container": "list",
                    "yaml_value": entry,
                }

        else:
            target[key] = {
                "type": "item",
                "selected": selected,
                "yaml_container": "mapping",
                "yaml_value": item,
            }


def mapping_to_nodes(mapping, sort_entries=False):
    """Convert nested mapping data into GUI-friendly node dictionaries."""
    nodes = []

    entries = mapping.items()

    if sort_entries:
        entries = sorted(
            entries,
            key=lambda item: str(item[0]).casefold(),
        )

    for label, data in entries:
        if data["type"] == "category":
            children = mapping_to_nodes(
                data["children"],
                sort_entries=True,
            )

            nodes.append(
                {
                    "label": label,
                    "type": "category",
                    "state": calculate_category_state(children),
                    "children": children,
                }
            )

        else:
            nodes.append(
                {
                    "label": label,
                    "type": "item",
                    "selected": data["selected"],
                    "yaml_container": data.get("yaml_container", "list"),
                    "yaml_value": data.get("yaml_value", label),
                }
            )

    return nodes


def calculate_category_state(children):
    """Return checked, unchecked, or partial for a category."""
    leaf_states = collect_leaf_states(children)

    if not leaf_states:
        return "unchecked"

    if all(leaf_states):
        return "checked"

    if not any(leaf_states):
        return "unchecked"

    return "partial"


def collect_leaf_states(nodes):
    """Collect selected states from all leaf items."""
    states = []

    for node in nodes:
        if node["type"] == "item":
            states.append(node["selected"])
        else:
            states.extend(collect_leaf_states(node["children"]))

    return states


def save_source_selection_tree(source_name, tree):
    """Save a normalised selection tree back into a source YAML file."""
    source_yaml = SOURCES_DIR / f"{source_name}.yaml"

    if not source_yaml.exists():
        return False

    config = load_yaml(source_yaml)

    original_download = config.get("download", {})
    original_skip = config.get("skip", {})

    new_download = extract_metadata(original_download)
    new_skip = extract_metadata(original_skip)

    for node in tree:
        download_branch = build_selection_branch(node, selected=True)
        skip_branch = build_selection_branch(node, selected=False)

        if download_branch is not None:
            new_download[node["label"]] = download_branch

        if skip_branch is not None:
            new_skip[node["label"]] = skip_branch

    config["download"] = new_download
    config["skip"] = new_skip

    save_yaml(source_yaml, config)

    return True


def extract_metadata(section):
    """Return metadata fields from a YAML selection section."""
    if not isinstance(section, dict):
        return {}

    return {
        key: value
        for key, value in section.items()
        if key in METADATA_KEYS
    }


def build_selection_branch(node, selected):
    """Build a YAML branch for selected or skipped items."""
    if node["type"] == "item":
        if bool(node.get("selected")) != selected:
            return None

        return build_item_payload(node)

    list_items = []
    mapping_items = {}
    category_items = {}

    for child in node.get("children", []):
        child_branch = build_selection_branch(child, selected)

        if child_branch is None:
            continue

        if child["type"] == "item":
            if child.get("yaml_container") == "mapping":
                mapping_items[child["label"]] = child.get(
                    "yaml_value",
                    child["label"],
                )
            else:
                list_items.append(child.get("yaml_value", child["label"]))

        else:
            category_items[child["label"]] = child_branch

    if not list_items and not mapping_items and not category_items:
        return None

    if list_items and not mapping_items and not category_items:
        return list_items

    branch = {}

    for label, value in mapping_items.items():
        branch[label] = value

    for item in list_items:
        branch[str(item)] = item

    for label, value in category_items.items():
        branch[label] = value

    return branch


def build_item_payload(node):
    """Return the original YAML payload for a leaf item."""
    return node.get("yaml_value", node["label"])
