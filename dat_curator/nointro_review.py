"""Reconcile No-Intro inventory review changes."""

import json
import os
import tempfile
from pathlib import Path

import yaml


def _membership(summary):
    """Return category-aware membership keys."""
    return {
        (
            item["section"],
            item.get("subcategory") or "",
            item["system_name"],
        )
        for item in summary["membership"]
    }


def _grouped_entries(grouped):
    """Flatten category-grouped review entries into membership keys."""
    result = set()

    if grouped is None:
        return result

    if not isinstance(grouped, dict):
        raise ValueError("Invalid grouped review entries.")

    for section, value in grouped.items():
        if isinstance(value, dict):
            for subcategory, names in value.items():
                if not isinstance(names, list):
                    raise ValueError("Invalid review subcategory.")

                for name in names:
                    result.add((section, subcategory, name))

        elif isinstance(value, list):
            for name in value:
                result.add((section, "", name))

        else:
            raise ValueError("Invalid review category.")

    return result


def nointro_download_removals(gate, config):
    """Identify removed platforms currently selected for Download."""
    if not isinstance(gate, dict) or not isinstance(config, dict):
        raise ValueError("Invalid No-Intro review or configuration.")

    download = config.get("download")

    if not isinstance(download, dict):
        raise ValueError("Invalid No-Intro Download configuration.")

    removed = _grouped_entries(gate.get("removed_platforms"))
    selected = set()

    for section, subcategory, name in removed:
        group = download.get(section, [])

        if subcategory:
            if not isinstance(group, dict):
                raise ValueError(
                    f"Invalid No-Intro category: {section}"
                )
            group = group.get(subcategory, [])

        if not isinstance(group, list):
            raise ValueError(
                f"Invalid No-Intro Download selection: {section}"
            )

        if name in group:
            selected.add((section, subcategory, name))

    return selected


def complete_nointro_review(
    project_root: Path,
    nointro_yaml: Path,
    nointro_changes: Path,
    selected_additions=None,
    approved_removals=None,
) -> bool:
    """Apply reviewed additions and clear a verified review gate.

    Removed platforms require manual reconciliation.
    The pending inventory remains untouched for the next source run.
    """
    selected_additions = set(selected_additions or [])
    approved_removals = set(approved_removals or [])

    state_dir = project_root / "data" / "state"
    current_path = state_dir / "nointro_inventory.json"
    pending_path = state_dir / "nointro_pending_inventory.json"

    if not all(
        path.is_file()
        for path in (
            nointro_yaml,
            nointro_changes,
            current_path,
            pending_path,
        )
    ):
        return False

    try:
        with nointro_changes.open(encoding="utf-8") as source:
            gate = yaml.safe_load(source)

        with nointro_yaml.open(encoding="utf-8") as source:
            config = yaml.safe_load(source)

        with current_path.open(encoding="utf-8") as source:
            current = json.load(source)

        with pending_path.open(encoding="utf-8") as source:
            pending = json.load(source)

        if not isinstance(gate, dict) or not isinstance(config, dict):
            return False

        old_summary = current["summary"]
        new_summary = pending["summary"]

        old_members = _membership(old_summary)
        new_members = _membership(new_summary)

        added = new_members - old_members
        removed = old_members - new_members

        gate_added = _grouped_entries(
            gate.get("added_platforms")
        )
        gate_removed = _grouped_entries(
            gate.get("removed_platforms")
        )

        # Reject stale, inconsistent or incomplete review files.
        if added != gate_added or removed != gate_removed:
            return False

        if gate.get("previous_love_pack") != old_summary["love_pack"]:
            return False

        if gate.get("current_love_pack") != new_summary["love_pack"]:
            return False

        if gate.get("previous_dat_count") != old_summary["dat_count"]:
            return False

        if gate.get("current_dat_count") != new_summary["dat_count"]:
            return False

        if not selected_additions.issubset(added):
            return False

        download = config["download"]
        skip = config["skip"]

        if not isinstance(download, dict) or not isinstance(skip, dict):
            return False

        # Work out where each retired platform is currently selected.
        # Every removed platform must have exactly one valid selection.
        download_removals = set()
        removal_targets = []

        for section, subcategory, name in sorted(removed):
            groups = []

            for mapping in (download, skip):
                group = mapping.get(section)

                if subcategory:
                    if not isinstance(group, dict):
                        return False
                    group = group.get(subcategory)

                if not isinstance(group, list):
                    return False

                if name in group:
                    groups.append(group)

            if len(groups) != 1:
                return False

            if name in (
                download.get(section, {}).get(subcategory, [])
                if subcategory
                and isinstance(download.get(section), dict)
                else download.get(section, [])
                if not subcategory
                else []
            ):
                download_removals.add(
                    (section, subcategory, name)
                )

            removal_targets.append((groups[0], name))

        # All retired Download selections must be explicitly approved.
        # Skip selections can be removed as part of normal reconciliation.
        if approved_removals != download_removals:
            return False

        for target, name in removal_targets:
            target.remove(name)

        for section, subcategory, name in sorted(added):
            if subcategory:
                download_group = download.setdefault(section, {})
                skip_group = skip.setdefault(section, {})

                if not isinstance(download_group, dict):
                    return False
                if not isinstance(skip_group, dict):
                    return False

                download_list = download_group.setdefault(subcategory, [])
                skip_list = skip_group.setdefault(subcategory, [])

            else:
                download_list = download.setdefault(section, [])
                skip_list = skip.setdefault(section, [])

            if not isinstance(download_list, list):
                return False
            if not isinstance(skip_list, list):
                return False

            # Never silently change an existing selection.
            if name in download_list or name in skip_list:
                return False

            target = (
                download_list
                if (section, subcategory, name) in selected_additions
                else skip_list
            )

            target.append(name)
            target.sort(key=str.casefold)

        # Write YAML to a temporary file before replacing the original.
        temporary = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                prefix=".nointro-review-",
                suffix=".yaml",
                dir=nointro_yaml.parent,
                delete=False,
            ) as target:
                temporary = Path(target.name)

                yaml.safe_dump(
                    config,
                    target,
                    sort_keys=False,
                    allow_unicode=True,
                )

            os.replace(temporary, nointro_yaml)
            temporary = None

        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

        # Only clear the gate after the configuration was saved.
        nointro_changes.unlink()

        return True

    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        yaml.YAMLError,
    ):
        return False
