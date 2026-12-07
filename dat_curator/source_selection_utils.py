"""Helpers for normalising source YAML download/skip selections."""

import json
from pathlib import Path

from yaml import YAMLError

from .deployment_plan import file_location
from .paths import SOURCES_DIR
from .yaml_utils import load_yaml, load_main_config, parse_main_config, save_yaml_atomic


METADATA_KEYS = {
    "guidance_notes",
    "warning",
    "notes",
    "metadata",
    "supported_content",
    "ignored_content",
}


INITIAL_REVIEW_LABELS = {
    "redump": "Redump",
    "nointro": "No-Intro",
    "mame": "MAME",
    "mameref": "MAME Reference Sets",
    "hbmame": "HBMAME",
    "nonmame": "NonMAME",
    "teknoparrot": "TeknoParrot",
}


def initial_selection_review_snapshot(sources_dir, source_name, action_target):
    """Identify an ordinary first-run collection gate, including existing installs.

    Require the writer's specific header and payload, the generated source
    configuration, and the accepted inventory. Never infer an initial review
    merely from the presence of a changes file or an empty Download section.
    """
    label = INITIAL_REVIEW_LABELS.get(source_name)
    if label is None or not action_target:
        return None
    sources_dir = Path(sources_dir)
    root = sources_dir.parents[1]
    if Path(action_target) != sources_dir / f"{source_name}_changes.yaml":
        return None

    def ordinary_file(relative):
        kind, path = file_location(root, relative)
        if kind != "file":
            raise ValueError(f"Missing or unsafe initial review file: {relative}")
        return path

    try:
        gate_path = ordinary_file(f"config/sources/{source_name}_changes.yaml")
        snapshot = gate_path.read_bytes()
        text = snapshot.decode("utf-8")
        if not text.splitlines() or text.splitlines()[0] != f"# dat-curator {label} first-run review gate":
            return None
        gate = parse_main_config(text)
        config = load_main_config(ordinary_file(f"config/sources/{source_name}.yaml"))
        expected_name = f"{label} Sets & Datfiles" if source_name in ("mame", "hbmame") else label
        if config.get("source", {}).get("name") != expected_name:
            return None
        if not all(isinstance(config.get(key), dict) for key in ("download", "skip")):
            return None
        inventory = json.loads(ordinary_file(f"data/state/{source_name}_inventory.json").read_text(encoding="utf-8"))

        if source_name == "redump":
            if file_location(root, "data/state/redump_inventory_pending.json")[0] != "missing":
                return None
            valid = (
                set(gate) == {"status", "message", "required_action"}
                and gate["status"] == "first_run_setup_required"
                and isinstance(gate["message"], str)
                and isinstance(gate["required_action"], list)
                and isinstance(inventory.get("inventory"), dict)
            )
        elif source_name == "nointro":
            if file_location(root, "data/state/nointro_pending_inventory.json")[0] != "missing":
                return None
            valid = (
                set(gate) == {"love_pack", "dat_count", "available_platforms"}
                and isinstance(gate["available_platforms"], dict)
                and isinstance(inventory["entries"], list)
                and type(gate["dat_count"]) is int
                and gate["dat_count"] == len(inventory["entries"])
                and gate["love_pack"] == (inventory["summary"]["love_pack"] or "none")
            )
        elif source_name == "teknoparrot":
            assets = inventory["assets"]
            valid = (
                set(gate) == {"status", "dat_assets", "known_extras", "unknown_assets"}
                and gate["status"] == "review_required"
                and gate["unknown_assets"] == []
                and config["unknown_assets"]["assets"] == []
                and isinstance(assets, list)
                and all(asset["type"] in ("dat", "pcsx2x6_extras") for asset in assets)
                and gate["dat_assets"] == [asset["name"] for asset in assets if asset["type"] == "dat"]
                and bool(gate["dat_assets"])
                and gate["known_extras"] == [asset["name"] for asset in assets if asset["type"] == "pcsx2x6_extras"]
            )
        else:
            unsupported_key = (
                "unsupported_entries" if source_name in ("mame", "hbmame")
                else "unsupported_links"
            )
            keys = {"source", "supported_entries", unsupported_key}
            if source_name in ("mame", "hbmame"):
                keys.add("important")
                if config.get("setup", {}).get("status") != "inventory_generated":
                    return None
            if source_name == "nonmame":
                keys.add("categories")
                if type(gate.get("categories")) is not int or gate["categories"] != len(inventory["categories"]):
                    return None
            valid = (
                set(gate) == keys
                and gate["source"] == config["source"]["index_url"]
                and isinstance(inventory["entries"], list)
                and isinstance(inventory["unsupported_links"], list)
                and type(gate["supported_entries"]) is int
                and gate["supported_entries"] == len(inventory["entries"])
                and type(gate[unsupported_key]) is int
                and gate[unsupported_key] == len(inventory["unsupported_links"])
            )
        return snapshot if valid else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, YAMLError):
        # Unrecognised, damaged or incomplete reviews remain outstanding.
        return None


def complete_initial_selection_review(sources_dir, source_name, action_target, snapshot):
    """Remove only the same verified initial gate after successful saving/approval."""
    if snapshot is None or initial_selection_review_snapshot(
        sources_dir, source_name, action_target
    ) != snapshot:
        return False
    Path(action_target).unlink()
    return True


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

    if source_name == "nointro":
        from .nointro import SPECIAL_DATABASE_SECTION

        # Empty YAML placeholders are useful to CLI users, but must not
        # appear as selectable collections or inflate GUI group counts.
        supplemental = merged_tree.get(SPECIAL_DATABASE_SECTION)
        if supplemental and supplemental["type"] == "category":
            children = supplemental["children"]
            for label, node in list(children.items()):
                if node["type"] == "category" and not node["children"]:
                    del children[label]
            if not children:
                del merged_tree[SPECIAL_DATABASE_SECTION]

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

    kind, _ = file_location(SOURCES_DIR.parents[1], f"config/sources/{source_name}.yaml")
    if kind != "file":
        return False

    config = load_main_config(source_yaml)

    original_download = config.get("download", {})
    original_skip = config.get("skip", {})

    new_download = extract_metadata(original_download)
    new_skip = extract_metadata(original_skip)

    for node in tree:
        download_branch = build_selection_branch(node, selected=True)
        skip_branch = build_selection_branch(node, selected=False)

        # Keep mapping category headings usable for manual CLI selection,
        # even when all DATs in a category have the same selection state.
        if source_name in ("mame", "hbmame", "mameref", "nonmame"):
            download_branch = keep_mapping_categories(node, download_branch)
            skip_branch = keep_mapping_categories(node, skip_branch)

        if download_branch is not None:
            new_download[node["label"]] = download_branch

        if skip_branch is not None:
            new_skip[node["label"]] = skip_branch

    if source_name == "nointro":
        from .nointro import ensure_supplemental_placeholders

        ensure_supplemental_placeholders(
            new_download, new_skip, config.setdefault("destinations", {}),
        )

    config["download"] = new_download
    config["skip"] = new_skip

    save_yaml_atomic(source_yaml, config)

    return True


def keep_mapping_categories(node, branch):
    """Retain empty mapping categories and subcategories, never empty DAT entries."""
    if node["type"] != "category":
        return branch
    if branch is None:
        branch = {}
    if not isinstance(branch, dict):
        return branch

    for child in node.get("children", []):
        if child["type"] == "category":
            label = child["label"]
            branch[label] = keep_mapping_categories(child, branch.get(label))
    return branch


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
