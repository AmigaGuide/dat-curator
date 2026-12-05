"""
redump_deploy.py

Redump deployment and archive management logic for dat-curator.

Responsibilities:
- DAT deployment
- BIOS DAT deployment
- Cuesheet/GDI deployment
- Archive pruning
- RomVault DAT root updates
"""

import json
import re
import shutil
import zipfile
from pathlib import Path
from .utils import redump_archive_folder_name
from .redump_options import read_redump_options
from .yaml_utils import load_yaml, load_main_config
from .archive_inspection import ArchiveInspectionError, inspect_zip
from .deployment_execute import (
    DeploymentExecutionError, validate_deployment_root, require_directory,
    validate_handoff_root, create_tosort, copy_handoff,
    handoff_receipt_key, load_handoff_receipts, record_handoff,
)
from .deployment_manifest import (
    DeploymentManifestError, manifest_path, load_manifest, new_manifest,
)
from .deployment_plan import build_deployment_plan, file_location, file_sha256, flatten_collections
from .deployment_preflight import DeploymentPreflightError
from .deployment_transaction import TransactionPreparationError, deployment_lock
from .deployment_journal import DeploymentJournalError, require_no_unfinished_transactions
from .deployment_recovery import DeploymentRecoveryError, deploy_zip_transaction
from .path_safety import validate_windows_parts
from yaml import YAMLError



VALID_DAT_SUFFIXES = {".dat", ".xml"}


class DeploymentError(Exception):
    """Raised when deployment cannot continue safely."""


def load_deployment_config(project_root):
    config = load_main_config(project_root / "config/config.yaml")
    redump = config["sources"]["redump"]
    keep = config["archive"]["keep_versions"]
    cleanup = config["safety"]["allow_datroot_cleanup"]
    if type(keep) is not int or keep == 0 or keep < -1:
        raise DeploymentError("archive.keep_versions must be -1 or a positive integer.")
    if type(cleanup) is not bool:
        raise DeploymentError("safety.allow_datroot_cleanup must be boolean.")
    return {
        "datroot_parent": Path(config["romvault"]["datroot_parent"]),
        "tosort": Path(config["romvault"]["tosort"]),
        "redump_romset_folder": redump["romset_folder"],
        "redump_bios_folder": redump["bios_folder"],
        "keep_versions": keep,
        "allow_datroot_cleanup": cleanup,
    }


def classify_redump_file(filename):
    if (
        " BIOS Datfile " in filename
        or " BIOS Images " in filename
    ):
        return "bios_dat"

    if " Datfile " in filename:
        return "dat"

    if " Cuesheets " in filename:
        return "cuesheets"

    if " SBI " in filename:
        return "sbi"

    return "unknown"


GROUPS = {"systems": "datfile", "bios": "bios_datfile"}
VERSION_FOLDER = re.compile(r"\d{4}-\d{2}-\d{2}(?:_\d{2}-\d{2}-\d{2})?")


def collection_id(group, name):
    return json.dumps([group, name], ensure_ascii=False)


def selection_keys(selection, inventory):
    """Validate disjoint, recognised selections before authorising any changes."""
    result = {}
    for section in ("download", "skip", "unavailable"):
        mapping = selection.get(section, {})
        if not isinstance(mapping, dict):
            raise DeploymentError(f"Invalid Redump {section} selection.")
        keys = set()
        for group, kind in GROUPS.items():
            entries = mapping.get(group, [])
            if not isinstance(entries, list):
                raise DeploymentError(f"Invalid Redump {section}/{group} selection.")
            for name in entries:
                if not isinstance(name, str) or (group, name) in keys:
                    raise DeploymentError(f"Duplicate or invalid Redump selection: {name}")
                info = inventory[group].get(name)
                if info is None:
                    raise DeploymentError(f"Unknown Redump selection: {group}/{name}")
                if section != "unavailable" and not info.get("available", {}).get(kind, {}).get("url"):
                    raise DeploymentError(f"No current DAT offering: {group}/{name}")
                keys.add((group, name))
        if any(keys & previous for previous in result.values()):
            raise DeploymentError("Contradictory Redump selections.")
        result[section] = keys
    return result


def prune_archive_versions(platform_archive_folder, keep_versions, logger, *, protected_version):
    """Retain the acquired release; never prune unrecognised directories."""
    if keep_versions == -1:
        return []
    require_directory(platform_archive_folder)
    folders = []
    for path in platform_archive_folder.iterdir():
        if VERSION_FOLDER.fullmatch(path.name):
            require_directory(path)
            folders.append(path)
    folders.sort(key=lambda path: path.name, reverse=True)
    if protected_version not in folders:
        raise DeploymentError("Acquired archive version disappeared.")
    folders.remove(protected_version)
    folders.insert(0, protected_version)
    removed = []
    for folder in folders[keep_versions:]:
        require_directory(folder)
        shutil.rmtree(folder)
        removed.append(folder)
        logger.log(f"    Pruned old archive version: {folder}")
    return removed


def deploy_selected_redump_entries(project_root, selected_systems, selected_bios, logger,
                                   *, acquired_files, inventory, selection):
    """Deploy only the exact files returned by a complete acquisition."""
    try:
        _deploy_selected_redump_entries(
            Path(project_root), selected_systems, selected_bios, logger,
            acquired_files, inventory, selection,
        )
    except (ArchiveInspectionError, DeploymentManifestError, DeploymentExecutionError,
            DeploymentPreflightError, TransactionPreparationError, DeploymentJournalError,
            DeploymentRecoveryError, OSError, ValueError, KeyError, TypeError,
            YAMLError, RuntimeError, zipfile.BadZipFile, EOFError) as error:
        raise DeploymentError(str(error)) from error


def _deploy_selected_redump_entries(project, selected_systems, selected_bios, logger,
                                    acquired_files, inventory, selection):
    # Acquisition and deployment use precisely the same archive/version checks.
    from .redump import (
        validate_redump_inventory, load_inventory_state, valid_archive_file,
        extract_version_from_filename, version_matches, version_folder_name,
        require_safe_archive_path, approved_retirements, redump_dat_variant_matches,
    )
    validate_redump_inventory(inventory)
    choices = selection_keys(selection, inventory)
    selected = choices["download"]
    expected = {("systems", n) for n in selected_systems} | {("bios", n) for n in selected_bios}
    if selected != expected or set(acquired_files) != selected:
        raise DeploymentError("Incomplete acquired Redump version selection.")
    if not selected:
        return
    config = load_deployment_config(project)
    parent = config["datroot_parent"]
    root = validate_deployment_root(project, parent, config["redump_romset_folder"])
    bios_prefix = "/".join(validate_windows_parts(config["redump_bios_folder"]))
    tosort = validate_handoff_root(project, parent, config["tosort"], config["redump_romset_folder"])
    yaml_path = project / "config/sources/redump.yaml"
    gate = project / "config/sources/redump_changes.yaml"
    pending = project / "data/state/redump_inventory_pending.json"
    state = project / "data/state/redump_inventory.json"
    archive_root = project / "data/archive/redump"

    def check_inputs():
        if (gate.exists() or gate.is_symlink() or pending.exists() or pending.is_symlink()
                or load_yaml(yaml_path) != selection
                or file_location(project, state.relative_to(project).as_posix())[0] != "file"
                or load_inventory_state(state) != inventory
                or load_deployment_config(project) != config):
            raise DeploymentError("Redump configuration, inventory or review changed during acquisition.")

    with deployment_lock(project, root) as transactions:
        require_no_unfinished_transactions(transactions)
        check_inputs()
        preferences = read_redump_options(yaml_path)
        retired = approved_retirements(inventory)
        status, path = file_location(project, manifest_path(project, "redump").relative_to(project).as_posix())
        if status not in ("file", "missing"):
            raise DeploymentError(f"Unsafe ownership manifest: {path}")
        existing = load_manifest(project, "redump", root)
        for identity, collection in existing["collections"].items():
            group, name = collection.get("group"), collection.get("name")
            if group not in GROUPS or not isinstance(name, str) or identity != collection_id(group, name):
                raise DeploymentError(f"Invalid owned Redump collection: {identity}")
            records = collection["files"]
            if len(records) != 1:
                raise DeploymentError(f"Invalid owned DAT count: {identity}")
            record_path = records[0]["path"]
            folder = record_path.rpartition("/")[0]
            if folder != (bios_prefix if group == "bios" else "") or Path(record_path).suffix.casefold() not in VALID_DAT_SUFFIXES:
                raise DeploymentError(f"Invalid owned Redump destination: {record_path}")

        proposed = new_manifest("redump", root)
        archives = {}
        handoffs = []
        version_folders = {}
        for group, name in sorted(selected):
            kind = GROUPS[group]
            files = [Path(p) for p in acquired_files[(group, name)]]
            if not files or len(files) != len(set(files)):
                raise DeploymentError(f"Missing or duplicate acquired files: {name}")
            dat = files[0]
            platform = archive_root / redump_archive_folder_name(name, kind)
            version = extract_version_from_filename(dat.name)
            published = inventory[group][name].get("published_version")
            if (not version or dat.parent.parent != platform or dat.parent.name != version_folder_name(version)
                    or (published and not version_matches(published, version, kind))):
                raise DeploymentError(f"Wrong acquired archive version/location: {dat}")
            if any(str(p).casefold() == str(platform).casefold() for p in version_folders):
                raise DeploymentError(f"Colliding archive folder: {platform}")
            version_folders[platform] = dat.parent
            for source in files:
                if len(validate_windows_parts(source.name)) != 1:
                    raise DeploymentError(f"Unsafe archive filename: {source}")
                if source.parent != dat.parent or not require_safe_archive_path(source):
                    raise DeploymentError(f"Missing or unsafe archive: {source}")
            if not redump_dat_variant_matches(inventory[group][name], dat.name):
                raise DeploymentError(f"Unexpected acquired DAT variant: {dat}")
            if not valid_archive_file(dat, kind):
                raise DeploymentError(f"Invalid acquired DAT: {dat}")
            prefix = bios_prefix if group == "bios" else ""
            if dat.suffix.casefold() == ".zip":
                records = inspect_zip(dat, prefix, flat_dat=True)
            else:
                records = [{"path": "/".join(([prefix] if prefix else []) + [dat.name]),
                            "size": dat.stat().st_size, "sha256": file_sha256(dat)}]
            identity = collection_id(group, name)
            proposed["collections"][identity] = {
                "group": group, "name": name, "version": version, "files": records,
            }
            archives[identity] = (dat, prefix)

            available = inventory[group][name]["available"]
            for companion, option in (("cuesheets", "download_cuesheets"), ("sbi", "download_sbi")):
                matches = [p for p in files[1:] if classify_redump_file(p.name) == companion]
                count = len(available.get(companion, [])) if group == "systems" and preferences[option] else 0
                if len(matches) != count:
                    raise DeploymentError(f"Incomplete or unexpected {companion} acquisition: {name}")
                for path in matches:
                    if not valid_archive_file(path, companion):
                        raise DeploymentError(f"Invalid acquired companion: {path}")
                    handoffs.append((path, {"size": path.stat().st_size, "sha256": file_sha256(path)}))
            if any(classify_redump_file(p.name) not in ("cuesheets", "sbi") for p in files[1:]):
                raise DeploymentError(f"Unexpected acquired companion: {name}")

        old_paths = flatten_collections(existing)
        for path, entry in flatten_collections(proposed).items():
            if path in old_paths and old_paths[path]["collection"] != entry["collection"]:
                raise DeploymentError(f"Destination belongs to another Redump collection: {path}")
        actions = build_deployment_plan(existing, proposed, "redump", root)
        for action in actions:
            logger.log(f"  {action['action']}: {action['path']}")
            if action["action"] == "conflict":
                raise DeploymentError(f"{action['path']}: {action['reason']}")
        removals = [a for a in actions if a["action"] in ("remove", "missing")]
        if removals:
            if not config["allow_datroot_cleanup"]:
                raise DeploymentError("Owned DAT removal requires safety.allow_datroot_cleanup.")
            for identity in {a["collection"] for a in removals} - set(proposed["collections"]):
                old = existing["collections"][identity]
                group, name = old["group"], old["name"]
                if (group, name) not in choices["skip"] and name not in retired[group]:
                    raise DeploymentError(f"No explicit deselection or approved retirement: {group}/{name}")

        check_inputs()
        validate_handoff_root(project, parent, config["tosort"], config["redump_romset_folder"])
        receipts = load_handoff_receipts(project, "redump")
        pending_handoffs = []
        for path, record in handoffs:
            key = handoff_receipt_key(project, tosort, path, None, path.name, record)
            if key not in receipts:
                pending_handoffs.append((path, record, key))
        logger.log(f"Redump handoffs: {len(pending_handoffs)} pending; "
                   f"{len(handoffs) - len(pending_handoffs)} previously delivered.")
        deploy_zip_transaction(
            project, "redump", root, parent, transactions, existing, proposed,
            actions, archives, logger, removals_approved=bool(removals), flat_dats=set(archives),
        )
        if pending_handoffs:
            create_tosort(validate_handoff_root(project, parent, config["tosort"], config["redump_romset_folder"]))
            for path, record, key in pending_handoffs:
                if not require_safe_archive_path(path):
                    raise DeploymentError(f"Companion disappeared: {path}")
                copy_handoff(tosort, path.name, record, lambda: path.open("rb"), logger)
                record_handoff(project, "redump", receipts, key)
        for platform, version in version_folders.items():
            prune_archive_versions(platform, config["keep_versions"], logger, protected_version=version)
