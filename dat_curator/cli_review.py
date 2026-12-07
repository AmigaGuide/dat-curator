"""Interactive reconciliation of later inventory reviews (no acquisition or deployment)."""

import json
from pathlib import Path

import yaml

from . import nointro_review, redump
from .configuration import has_interactive_stdin
from .nointro_archive import NointroArchiveError, require_archive_path
from .nointro_deploy import NointroDeploymentError, flatten_selections
from .path_safety import validate_windows_parts
from .redump_deploy import selection_keys
from .status import get_recovery_blockers, RECOVERY_NEXT_ACTION
from .yaml_utils import parse_main_config


def _snapshot(paths):
    """Read only ordinary files; retain the exact reviewed bytes."""
    result = {}
    for path in paths:
        require_archive_path(path)
        result[path] = path.read_bytes()
    return result


def _yaml_mapping(data):
    text = data.decode("utf-8")
    if any(isinstance(token, (yaml.AliasToken, yaml.AnchorToken))
           for token in yaml.scan(text)):
        raise ValueError("YAML anchors and aliases are not supported during review.")
    return parse_main_config(text)


def _normalise(key):
    return tuple(" ".join(part.casefold().split()) for part in key)


def _nointro_changes(gate, config, current, pending):
    before = nointro_review.validate_inventory_membership(current)
    after = nointro_review.validate_inventory_membership(pending)
    nointro_review.approved_retirements(current)
    nointro_review.approved_retirements(pending)
    added, removed = after - before, before - after
    if (not (added or removed)
            or added != nointro_review._grouped_entries(gate.get("added_platforms"))
            or removed != nointro_review._grouped_entries(gate.get("removed_platforms"))
            or gate.get("previous_love_pack") != current["summary"]["love_pack"]
            or gate.get("current_love_pack") != pending["summary"]["love_pack"]
            or gate.get("previous_dat_count") != current["summary"]["dat_count"]
            or gate.get("current_dat_count") != pending["summary"]["dat_count"]):
        raise ValueError("Review does not match the accepted and pending inventories.")

    selected = flatten_selections(config, "download")
    skipped = flatten_selections(config, "skip")
    unavailable = flatten_selections(config, "unavailable")
    old_keys = {_normalise(key) for key in before}
    if (selected & skipped or selected & unavailable or skipped & unavailable
            or (selected | skipped) - old_keys):
        raise ValueError("Source selections do not match the accepted inventory.")
    if any(_normalise(key) not in selected | skipped for key in removed):
        raise ValueError("A retired entry is missing from Download and Skip. "
                         "Restore its previous selection before reviewing.")
    if {_normalise(key) for key in added} & unavailable:
        raise ValueError("Review contains a previously unavailable selection "
                         "that requires manual investigation.")
    if any(
        (entry["section"], entry.get("subcategory") or "", entry["system_name"]) in added
        and not (entry.get("dat_url") or entry.get("zip_member"))
        for entry in pending["entries"]
    ):
        raise ValueError("New No-Intro entries without downloadable DATs require "
                         "manual investigation.")
    approved = nointro_review.nointro_download_removals(gate, config)
    return added, removed, approved, set()


def _redump_changes(gate, config, current, pending):
    old = current["inventory"]
    new = pending["inventory"]
    redump.validate_redump_inventory(old)
    redump.validate_redump_inventory(new)
    redump.validate_redump_inventory_changes(old, new)
    redump.approved_retirements(old)
    changes = redump.compare_redump_inventories(old, new)
    if (gate.get("status") != "redump_inventory_changes_detected"
            or gate.get("changes") != changes
            or not redump.redump_inventory_has_changes(changes)):
        raise ValueError("Review does not match the accepted and pending inventories.")
    if any(group["availability_changed"] or group["download_types_changed"]
           for group in changes.values()):
        raise ValueError("Redump availability or download-type changes require "
                         "manual investigation and cannot yet be reconciled automatically.")

    choices = selection_keys(config, old)
    added, removed, unavailable = set(), set(), set()
    for group, kind in (("systems", "datfile"), ("bios", "bios_datfile")):
        added.update((group, name) for name in changes[group]["added"])
        removed.update((group, name) for name in changes[group]["removed"])
        unavailable.update(
            (group, name) for name in changes[group]["added"]
            if not new[group][name].get("available", {}).get(kind, {}).get("url")
        )
    return added, removed, removed & choices["download"], unavailable


def _check_redump_archives(project, current, removed):
    """Refuse unsafe or ambiguous archive moves before approval."""
    archive = project / "data/archive/redump"
    graveyard = project / "data/archive/dat_graveyard/redump"
    require_archive_path(archive, directory=True, missing_ok=True)
    require_archive_path(graveyard, directory=True, missing_ok=True)

    names = {}
    for group, kind in (("systems", "datfile"), ("bios", "bios_datfile")):
        for name in current["inventory"][group]:
            identity = (group, name)
            folder = redump.redump_archive_folder_name(name, kind)
            key = folder.casefold()
            names.setdefault(key, set()).add(identity)
            if identity in removed:
                if len(validate_windows_parts(folder)) != 1:
                    raise ValueError(f"Unsafe retired archive folder: {folder}")
                require_archive_path(archive / folder, directory=True, missing_ok=True)
    for identities in names.values():
        if len(identities) > 1 and identities & removed:
            raise ValueError("Retired Redump archive folder has an ambiguous identity.")


def _label(key):
    return " / ".join(
        ({"systems": "Systems", "bios": "BIOS"}.get(part, part))
        if index == 0 else part
        for index, part in enumerate(key) if part
    )


def _choose_additions(available, input_fn, emit):
    entries = sorted(available, key=lambda key: _label(key).casefold())
    if not entries:
        return set()
    emit("New downloadable platforms (unselected entries will be added to Skip):")
    for index, key in enumerate(entries, 1):
        emit(f"  {index}. {_label(key)}")
    answer = input_fn("Download numbers (comma-separated), ALL, or Enter for none: ").strip()
    if not answer:
        return set()
    if answer.upper() == "ALL":
        return set(entries)
    numbers = {int(value.strip()) for value in answer.split(",")}
    if not numbers or min(numbers) < 1 or max(numbers) > len(entries):
        raise ValueError("Invalid Download selection.")
    return {entries[index - 1] for index in numbers}


def run_inventory_review(project_root, source, *, input_fn=None, emit=print):
    """Confirm the exact pending add/remove review, then reuse GUI reconciliation."""
    if source not in ("nointro", "redump"):
        emit("Inventory review is supported for No-Intro and Redump.")
        return False
    if input_fn is None:
        if not has_interactive_stdin():
            emit("Inventory review requires an interactive terminal.")
            return False
        input_fn = input

    project = Path(project_root).absolute()
    config_path = project / "config/config.yaml"
    source_path = project / f"config/sources/{source}.yaml"
    gate_path = project / f"config/sources/{source}_changes.yaml"
    state = project / "data/state"
    current_path = state / f"{source}_inventory.json"
    pending_path = state / (
        "nointro_pending_inventory.json" if source == "nointro"
        else redump.REDUMP_PENDING_STATE_JSON
    )
    label = "No-Intro" if source == "nointro" else "Redump"
    paths = (config_path, source_path, gate_path, current_path, pending_path)

    try:
        if get_recovery_blockers(project):
            emit(RECOVERY_NEXT_ACTION)
            return False
        if not require_archive_path(pending_path, missing_ok=True):
            emit(f"No later {label} inventory review is pending.")
            emit("For initial setup or YAML validation, follow the instructions in its review file.")
            if source == "nointro":
                emit("For DAT-o-MATIC Terms, use python -m dat_curator nointro-terms.")
            return False
        if not require_archive_path(gate_path, missing_ok=True):
            emit(f"Pending inventory exists but its review file is missing: {gate_path}")
            emit(f"Run python -m dat_curator {source} to obtain review guidance.")
            return False

        snapshot = _snapshot(paths)
        global_config = _yaml_mapping(snapshot[config_path])
        if global_config.get("sources", {}).get(source, {}).get("enabled") is not True:
            emit(f"{label} is disabled in config/config.yaml.")
            return False
        config = _yaml_mapping(snapshot[source_path])
        gate = _yaml_mapping(snapshot[gate_path])
        current = json.loads(snapshot[current_path])
        pending = json.loads(snapshot[pending_path])
        if source == "nointro":
            added, removed, approved, unavailable = _nointro_changes(
                gate, config, current, pending,
            )
        else:
            added, removed, approved, unavailable = _redump_changes(
                gate, config, current, pending,
            )
            _check_redump_archives(project, current, removed)

        emit("")
        emit("=" * 60)
        emit(f"ACTION REQUIRED - {label} inventory review")
        emit("=" * 60)
        emit(f"Review file: {gate_path}")
        emit(f"Added platforms: {len(added)}; removed platforms: {len(removed)}")
        emit("Close other dat-curator sessions before completing this review.")
        if removed:
            emit("Retired platforms:")
            for key in sorted(removed, key=_label):
                status = "selected for Download" if key in approved else "not selected for Download"
                emit(f"  - {_label(key)} ({status})")
            if source == "redump":
                emit("Existing retired Redump archives will be moved to the archive graveyard.")
            emit("Retirements remove entries from the source selections; "
                 "future reappearances will require review.")
        if unavailable:
            emit("New entries without downloadable DATs (added to Unavailable):")
            for key in sorted(unavailable, key=_label):
                emit(f"  - {_label(key)}")

        selected = _choose_additions(added - unavailable, input_fn, emit)
        emit(f"New Download selections: {len(selected)}")
        for key in sorted(selected, key=_label):
            emit(f"  - {_label(key)}")
        emit(f"New Skip selections: {len(added - unavailable - selected)}")
        emit("Completing review does not acquire or deploy DATs. "
             "DatRoot cleanup permission still applies on the next run.")
        if input_fn("Type REVIEW to confirm these choices and all listed retirements, "
                    "or press Enter to cancel: ").strip() != "REVIEW":
            emit("Review cancelled. No selections or inventory were changed.")
            return False

        if _snapshot(paths) != snapshot or get_recovery_blockers(project):
            emit("Review files or recovery state changed during confirmation. Review not completed.")
            return False
        if source == "nointro":
            success = nointro_review.complete_nointro_review(
                project, source_path, gate_path, selected_additions=selected,
                approved_removals=approved,
            )
        else:
            _check_redump_archives(project, current, removed)
            success = redump.complete_redump_review(
                project, source_path, gate_path,
                selected_additions={
                    group: {name for item_group, name in selected if item_group == group}
                    for group in ("systems", "bios")
                },
            )
        if not success:
            emit("Review could not be safely reconciled. Inspect the outstanding review; "
                 "do not delete its gate manually.")
            return False

    except (EOFError, KeyboardInterrupt):
        emit("Review interrupted. No deployment was started.")
        return False
    except (OSError, ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError,
            NointroArchiveError, NointroDeploymentError, redump.DeploymentError) as error:
        emit(f"Review not completed: {error}")
        emit("No deployment was started. Do not delete the review gate manually.")
        return False

    emit(f"{label} inventory review completed.")
    emit(f"Run python -m dat_curator {source} when ready. No deployment was started.")
    return True
