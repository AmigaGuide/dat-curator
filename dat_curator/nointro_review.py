"""Reconcile No-Intro inventory review changes."""

import json
import os
import tempfile
from pathlib import Path

import yaml

from .nointro_archive import NointroArchiveError, require_archive_path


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


def validate_inventory_membership(inventory):
    """Require a complete, unique category-qualified entry/summary mapping."""
    entries = inventory["entries"]
    summary = inventory["summary"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("No-Intro inventory has no entries.")
    keys = set()
    normalised = set()
    for entry in entries:
        key = (entry["section"], entry.get("subcategory") or "", entry["system_name"])
        if any(not isinstance(part, str) for part in key) or not key[0] or not key[2]:
            raise ValueError("Invalid No-Intro inventory identity.")
        folded = tuple(" ".join(part.casefold().split()) for part in key)
        if folded in normalised:
            raise ValueError(f"Duplicate No-Intro inventory identity: {key}")
        keys.add(key)
        normalised.add(folded)
    if (summary["dat_count"] != len(entries) or len(summary["membership"]) != len(entries)
            or _membership(summary) != keys):
        raise ValueError("No-Intro inventory summary differs from its entries.")
    return keys


def approved_retirements(inventory):
    """Read validated category-aware retirement approvals; never current members."""
    raw = inventory.get("approved_retirements", [])
    if not isinstance(raw, list):
        raise ValueError("Invalid No-Intro retirement approvals.")
    result = set()
    for item in raw:
        if (not isinstance(item, list) or len(item) != 3
                or any(not isinstance(part, str) for part in item)
                or not item[0] or not item[2] or tuple(item) in result):
            raise ValueError("Invalid No-Intro retirement approval.")
        result.add(tuple(item))
    def normalised(key):
        return tuple(" ".join(part.casefold().split()) for part in key)
    normalised_result = {normalised(k) for k in result}
    if len(normalised_result) != len(result):
        raise ValueError("Duplicate No-Intro retirement approval.")
    if normalised_result & {normalised(k) for k in _membership(inventory["summary"])}:
        raise ValueError("A current No-Intro collection cannot be retired.")
    return result


def carry_nointro_retirements(previous, current, reviewed=()):
    """Carry approval while absent, and add only explicitly reconciled retirements."""
    old = approved_retirements(previous) if previous else set()
    current_members = {
        tuple(" ".join(part.casefold().split()) for part in key)
        for key in _membership(current["summary"])
    }
    current["approved_retirements"] = [
        list(key) for key in sorted(old | set(reviewed))
        if tuple(" ".join(part.casefold().split()) for part in key) not in current_members
    ]


def write_inventory_atomically(path, data):
    """Publish inventory metadata without truncating the previous state."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=path.parent, prefix=".nointro-inventory-",
                                         delete=False) as target:
            temporary = Path(target.name)
            json.dump(data, target, indent=2, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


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
        group = download.get(section, {} if subcategory else [])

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

    Removed platforms require explicit reconciliation.
    Persist retirement approvals in the pending inventory for the next source run.
    """
    selected_additions = set(selected_additions or [])
    approved_removals = set(approved_removals or [])

    state_dir = project_root / "data" / "state"
    current_path = state_dir / "nointro_inventory.json"
    pending_path = state_dir / "nointro_pending_inventory.json"

    try:
        for path in (nointro_yaml, nointro_changes, current_path, pending_path):
            if not require_archive_path(path, missing_ok=True):
                return False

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

        old_members = validate_inventory_membership(current)
        new_members = validate_inventory_membership(pending)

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
                group = mapping.get(section, {} if subcategory else [])

                if subcategory:
                    if not isinstance(group, dict):
                        return False
                    group = group.get(subcategory, [])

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

        # Record the verified review before changing YAML or clearing the gate.
        # A failure leaves the review gate in place and DatRoot untouched.
        carry_nointro_retirements(current, pending, removed)
        write_inventory_atomically(pending_path, pending)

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
        NointroArchiveError,
        ValueError,
        KeyError,
        TypeError,
        yaml.YAMLError,
    ):
        return False
