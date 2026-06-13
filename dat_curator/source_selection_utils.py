"""Helpers for normalising source YAML download/skip selections."""

from .paths import SOURCES_DIR
from .yaml_utils import load_yaml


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
                branch["children"][entry] = {
                    "type": "item",
                    "selected": selected,
                }

        elif item is not None:
            target[key] = {
                "type": "item",
                "selected": selected,
            }


def mapping_to_nodes(mapping):
    """Convert nested mapping data into GUI-friendly node dictionaries."""
    nodes = []

    for label, data in mapping.items():
        if data["type"] == "category":
            children = mapping_to_nodes(data["children"])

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
