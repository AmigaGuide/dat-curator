"""Ownership-aware No-Intro deployment from Love Packs and supplemental archives."""

import json
import zipfile
from pathlib import Path
from yaml import YAMLError

from .yaml_utils import load_yaml, load_main_config, remove_metadata_keys
from .nointro_archive import (
    NointroArchiveError, acquire_supplemental, love_pack_archive_date,
    validate_archived_supplemental, require_archive_path, supplemental_archive_folder,
)
from .nointro_review import approved_retirements, validate_inventory_membership
from .archive_inspection import (
    ArchiveInspectionError, inspect_zip, hash_zip_member, zip_deployment_members,
    validate_deployment_paths,
)
from .path_safety import validate_windows_parts
from .deployment_execute import DeploymentExecutionError, validate_deployment_root
from .deployment_manifest import DeploymentManifestError, manifest_path, load_manifest, new_manifest
from .deployment_plan import build_deployment_plan, file_location, file_sha256, flatten_collections
from .deployment_preflight import DeploymentPreflightError
from .deployment_transaction import TransactionPreparationError, deployment_lock
from .deployment_journal import DeploymentJournalError, require_no_unfinished_transactions
from .deployment_recovery import DeploymentRecoveryError, deploy_zip_transaction


class NointroDeploymentError(Exception):
    pass


def load_nointro_config(path):
    raw = load_main_config(path)
    source = raw["sources"]["nointro"]
    keep = raw["archive"]["keep_versions"]
    cleanup = raw["safety"]["allow_datroot_cleanup"]
    supplemental = source.get("check_supplemental_dats", False)
    if type(keep) is not int or keep == 0 or keep < -1:
        raise NointroDeploymentError("archive.keep_versions must be -1 or a positive integer.")
    if type(cleanup) is not bool or type(supplemental) is not bool:
        raise NointroDeploymentError("No-Intro cleanup and supplemental preferences must be boolean.")
    return {
        "datroot_parent": raw["romvault"]["datroot_parent"],
        "nointro_folder": source["romset_folder"],
        "allow_datroot_cleanup": cleanup,
        "keep_versions": keep,
        "check_supplemental_dats": supplemental,
    }


def load_json(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def normalise_name(value):
    return " ".join(value.casefold().split())


def inventory_key(entry):
    return tuple(normalise_name(value) for value in
                 (entry.get("section") or "", entry.get("subcategory") or "", entry.get("system_name") or ""))


def collection_id(key):
    return json.dumps(list(key), ensure_ascii=False)


def flatten_selections(raw, section):
    mapping = remove_metadata_keys(raw.get(section, {}) or {})
    if not isinstance(mapping, dict):
        raise NointroDeploymentError(f"Invalid No-Intro {section} mapping.")
    result = set()
    for category, value in mapping.items():
        if not isinstance(category, str) or not category:
            raise NointroDeploymentError("Invalid No-Intro category.")
        groups = value.items() if isinstance(value, dict) else [("", value)]
        for subcategory, names in groups:
            if not isinstance(subcategory, str) or not isinstance(names, list):
                raise NointroDeploymentError(f"Invalid No-Intro selection: {category}/{subcategory}")
            for name in names:
                if not isinstance(name, str) or not name.strip():
                    raise NointroDeploymentError("Invalid No-Intro selection name.")
                key = tuple(normalise_name(v) for v in (category, subcategory, name))
                if key in result:
                    raise NointroDeploymentError(f"Duplicate No-Intro selection: {key}")
                result.add(key)
    return result


def destination_for_entry(entry, destinations):
    section = entry["section"]
    subcategory = entry.get("subcategory")
    value = destinations.get(section)
    if isinstance(value, dict):
        value = value.get(subcategory)
    if value is None or value == "":
        value = subcategory or section
    if value == ".":
        return ""
    if not isinstance(value, str) or not value:
        raise NointroDeploymentError(f"Invalid No-Intro destination: {section}/{subcategory}")
    # Configured relative Windows folder separators remain supported.
    return "/".join(validate_windows_parts(value.replace("\\", "/")))


def latest_love_pack_from_inventory(entries, project_root, *, expected_name):
    """Locate the exact approved pack, never an unrelated newer archive."""
    names = {entry.get("love_pack") for entry in entries if entry.get("source") == "love_pack"}
    if names != {expected_name} or not isinstance(expected_name, str):
        raise NointroDeploymentError("Inconsistent No-Intro Love Pack identity.")
    if len(validate_windows_parts(expected_name)) != 1:
        raise NointroDeploymentError("Unsafe No-Intro Love Pack filename.")
    version = love_pack_archive_date(Path(expected_name))
    archived = project_root / "data/archive/nointro/love-packs" / version / expected_name
    incoming = project_root / "data/incoming/nointro" / expected_name
    archive_exists = require_archive_path(archived, missing_ok=True)
    incoming_exists = require_archive_path(incoming, missing_ok=True)
    if archive_exists and incoming_exists and file_sha256(archived) != file_sha256(incoming):
        raise NointroDeploymentError("Different Love Packs share the approved filename.")
    if archive_exists:
        return archived
    if incoming_exists:
        return incoming
    raise NointroDeploymentError("The approved Love Pack could not be found.")


def prepare_supplemental_archives(
    selected_entries,
    archive_root,
    download,
    logger,
):
    """Acquire and validate selected supplemental DATs.

    Returns a mapping from inventory keys to archive paths.
    Does not modify the DAT destination or deploy any DAT files.
    """
    prepared = {}

    supplemental_entries = [
        entry
        for entry in selected_entries
        if entry.get("source") != "love_pack"
    ]

    total_entries = len(supplemental_entries)

    if total_entries:
        logger.report_progress(
            source="nointro",
            phase="preparing_supplemental_archives",
            current=0,
            total=total_entries,
            message=(
                f"Preparing {total_entries} selected "
                "No-Intro supplemental archives..."
            ),
        )

    for index, entry in enumerate(supplemental_entries, start=1):
        system_name = entry.get("system_name", "Unknown")

        logger.report_progress(
            source="nointro",
            phase="preparing_supplemental_archives",
            current=index - 1,
            total=total_entries,
            item=system_name,
            message=(
                f"Checking supplemental archive "
                f"{index}/{total_entries}: {system_name}"
            ),
        )
        version = entry.get("version") or "unknown"

        logger.log(
            f"Preparing supplemental DAT: {system_name} ({version})"
        )

        try:
            archive_path, downloaded = acquire_supplemental(
                archive_root=archive_root,
                entry=entry,
                download=download,
            )
        except NointroArchiveError as error:
            raise NointroDeploymentError(
                f"Unable to prepare supplemental DAT "
                f"{system_name}: {error}"
            ) from error

        prepared[inventory_key(entry)] = archive_path

        if downloaded:
            logger.log(f"  Downloaded and archived: {archive_path}")
        else:
            logger.log(f"  Reusing existing archive: {archive_path}")

        logger.report_progress(
            source="nointro",
            phase="preparing_supplemental_archives",
            current=index,
            total=total_entries,
            item=system_name,
            message=f"Supplemental archive ready: {system_name}",
        )

    return prepared


def deploy_selected_nointro_platforms(project_root, sources_dir, state_dir, logger,
                                      supplemental_download=None):
    """Preserve the runner's bool contract and Terms-required exception."""
    try:
        return _deploy_selected_nointro_platforms(
            Path(project_root), Path(sources_dir), Path(state_dir), logger, supplemental_download,
        )
    except (NointroArchiveError, ArchiveInspectionError,
            DeploymentManifestError, DeploymentExecutionError, DeploymentPreflightError,
            TransactionPreparationError, DeploymentJournalError, DeploymentRecoveryError,
            OSError, ValueError, KeyError, TypeError, YAMLError, RuntimeError, zipfile.BadZipFile,
            EOFError) as error:
        raise NointroDeploymentError(str(error)) from error


def _deploy_selected_nointro_platforms(project, sources, state, logger, supplemental_download):
    from .nointro import parse_love_pack_zip, SPECIAL_DATABASE_SECTION

    yaml_path = sources / "nointro.yaml"
    inventory_path = state / "nointro_inventory.json"
    gate = sources / "nointro_changes.yaml"
    pending = state / "nointro_pending_inventory.json"
    config_path = project / "config/config.yaml"
    for path in (yaml_path, inventory_path, config_path):
        if file_location(project, path.relative_to(project).as_posix())[0] != "file":
            raise NointroDeploymentError(f"Missing or unsafe No-Intro input: {path}")

    config = load_nointro_config(config_path)
    parent = Path(config["datroot_parent"])
    root = validate_deployment_root(project, parent, config["nointro_folder"])

    def check_no_review():
        for path in (gate, pending):
            if file_location(project, path.relative_to(project).as_posix())[0] != "missing":
                raise NointroDeploymentError("No-Intro inventory review is outstanding.")

    with deployment_lock(project, root) as transactions:
        require_no_unfinished_transactions(transactions)
        check_no_review()
        raw = load_yaml(yaml_path)
        selected = flatten_selections(raw, "download")
        skipped = flatten_selections(raw, "skip")
        unavailable = flatten_selections(raw, "unavailable")
        if selected & skipped or selected & unavailable or skipped & unavailable:
            raise NointroDeploymentError("Contradictory No-Intro selections.")
        if not selected:
            logger.log("No No-Intro platforms selected; retaining existing DATs.")
            return False

        inventory = load_json(inventory_path)
        validate_inventory_membership(inventory)
        retired = {tuple(normalise_name(p) for p in key) for key in approved_retirements(inventory)}
        entries = inventory["entries"]
        entries_by_key = {inventory_key(entry): entry for entry in entries}
        for key in selected | skipped:
            entry = entries_by_key.get(key)
            if entry is None or not (entry.get("dat_url") or entry.get("zip_member")):
                raise NointroDeploymentError(f"No current downloadable No-Intro entry: {key}")

        destinations = remove_metadata_keys(raw.get("destinations", {}))
        if not isinstance(destinations, dict):
            raise NointroDeploymentError("Invalid No-Intro destination mapping.")

        relative = manifest_path(project, "nointro").relative_to(project).as_posix()
        status, path = file_location(project, relative)
        if status not in ("missing", "file"):
            raise NointroDeploymentError(f"Unsafe ownership manifest: {path}")
        existing = load_manifest(project, "nointro", root)
        for identity, collection in existing["collections"].items():
            parts = [collection.get("section"), collection.get("subcategory"), collection.get("name")]
            if (any(not isinstance(p, str) for p in parts)
                    or not parts[0] or not parts[2]
                    or identity != collection_id(tuple(normalise_name(p) for p in parts))
                    or len(collection["files"]) != 1
                    or Path(collection["files"][0]["path"]).suffix.casefold() not in (".dat", ".xml")):
                raise NointroDeploymentError(f"Invalid owned No-Intro collection: {identity}")

        chosen = [entries_by_key[key] for key in sorted(selected)]
        supplemental = [entry for entry in chosen if entry.get("source") != "love_pack"]
        if supplemental and not config["check_supplemental_dats"]:
            raise NointroDeploymentError("Supplemental DAT deployment is disabled but supplemental DATs are selected.")
        if supplemental and supplemental_download is None:
            raise NointroDeploymentError("Supplemental archive acquisition is not configured.")
        for entry in supplemental:
            if entry["section"] != SPECIAL_DATABASE_SECTION or not entry.get("dat_url"):
                raise NointroDeploymentError("Invalid No-Intro supplemental inventory entry.")

        # Validate the whole approved Love Pack, even if only supplementals
        # are selected. An incomplete pack is never removal approval.
        love_entries = [entry for entry in entries if entry.get("source") == "love_pack"]
        love_pack = latest_love_pack_from_inventory(
            love_entries, project, expected_name=inventory["summary"]["love_pack"],
        )
        actual_entries = parse_love_pack_zip(love_pack)
        if (not actual_entries or len(actual_entries) != len(love_entries)
                or {e["zip_member"]: e for e in actual_entries}
                != {e["zip_member"]: e for e in love_entries}):
            raise NointroDeploymentError("Love Pack contents differ from the approved inventory.")

        proposed = new_manifest("nointro", root)
        archives = {}
        flat_members = {}
        flat_dats = set()
        logger.report_progress(source="nointro", phase="preparing_deployment",
                               message=f"Preparing {len(chosen)} selected No-Intro DATs...")

        def add_record(entry, record, archive, prefix):
            key = inventory_key(entry)
            identity = collection_id(key)
            proposed["collections"][identity] = {
                "section": entry["section"], "subcategory": entry.get("subcategory") or "",
                "name": entry["system_name"],
                "version": entry.get("version") or love_pack_archive_date(love_pack),
                "files": [record],
            }
            archives[identity] = (archive, prefix)
            return identity

        # Inspect the shared ZIP once; selected full-member paths retain
        # category identity even where two categories share a basename.
        with zipfile.ZipFile(love_pack) as archive:
            members = {member.filename: member for _, member in zip_deployment_members(archive)}
            damaged = archive.testzip()
            if damaged is not None:
                raise NointroDeploymentError(f"Love Pack integrity check failed: {damaged}")
            for entry in chosen:
                if entry.get("source") != "love_pack":
                    continue
                member = members[entry["zip_member"]]
                if not member.file_size:
                    raise NointroDeploymentError(f"Empty Love Pack DAT: {member.filename}")
                prefix = destination_for_entry(entry, destinations)
                basename = member.filename.rsplit("/", 1)[-1]
                record = {"path": "/".join(filter(None, (prefix, basename))), **hash_zip_member(archive, member)}
                identity = add_record(entry, record, love_pack, prefix)
                flat_members[identity] = member.filename

        archive_root = project / "data/archive/nointro/supplemental"
        folders = [supplemental_archive_folder(archive_root, entry) for entry in supplemental]
        if len({str(p).casefold() for p in folders}) != len(folders):
            raise NointroDeploymentError("Selected supplemental archive folders collide.")
        prepared = prepare_supplemental_archives(chosen, archive_root, supplemental_download, logger)
        for entry in supplemental:
            path = prepared[inventory_key(entry)]
            if path.parent != supplemental_archive_folder(archive_root, entry):
                raise NointroDeploymentError("Supplemental archive version or location changed.")
            validate_archived_supplemental(path)
            prefix = destination_for_entry(entry, destinations)
            if path.suffix.casefold() == ".zip":
                record = inspect_zip(path, prefix, flat_dat=True)[0]
            else:
                record = {"path": "/".join(filter(None, (prefix, path.name))),
                          "size": path.stat().st_size, "sha256": file_sha256(path)}
            identity = add_record(entry, record, path, prefix)
            flat_dats.add(identity)

        validate_deployment_paths(record["path"] for c in proposed["collections"].values() for record in c["files"])
        old_paths = flatten_collections(existing)
        for path, entry in flatten_collections(proposed).items():
            if path in old_paths and old_paths[path]["collection"] != entry["collection"]:
                raise NointroDeploymentError(f"Destination belongs to another No-Intro collection: {path}")
        actions = build_deployment_plan(existing, proposed, "nointro", root)
        for action in actions:
            logger.log(f"  {action['action']}: {action['path']}")
            if action["action"] == "conflict":
                raise NointroDeploymentError(f"{action['path']}: {action['reason']}")
        removals = [a for a in actions if a["action"] in ("remove", "missing")]
        if removals:
            if not config["allow_datroot_cleanup"]:
                raise NointroDeploymentError("Owned DAT removal requires safety.allow_datroot_cleanup.")
            for identity in {a["collection"] for a in removals} - set(proposed["collections"]):
                old = existing["collections"][identity]
                key = tuple(normalise_name(p) for p in (old["section"], old["subcategory"], old["name"]))
                if key not in skipped and key not in retired:
                    raise NointroDeploymentError(f"No explicit deselection or approved retirement: {key}")

        check_no_review()
        for path in (yaml_path, inventory_path, config_path):
            if file_location(project, path.relative_to(project).as_posix())[0] != "file":
                raise NointroDeploymentError(f"No-Intro input changed: {path}")
        if (load_yaml(yaml_path) != raw or load_json(inventory_path) != inventory
                or load_nointro_config(config_path) != config):
            raise NointroDeploymentError("No-Intro configuration or inventory changed during acquisition.")
        validate_deployment_root(project, parent, config["nointro_folder"])
        for path in {path for path, _ in archives.values()}:
            require_archive_path(path)
        deploy_zip_transaction(
            project, "nointro", root, parent, transactions,
            existing, proposed, actions, archives, logger, removals_approved=bool(removals),
            flat_dats=flat_dats, flat_members=flat_members,
        )
        logger.log("No-Intro deployment completed successfully.")
        return True
