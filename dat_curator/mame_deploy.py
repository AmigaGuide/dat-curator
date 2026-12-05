import json
import os
import tempfile
from copy import deepcopy
import shutil
import urllib.request
import re
from pathlib import Path
from urllib.parse import quote, urlparse, unquote

from . import __version__
from .utils import safe_folder_name
from .mame_options import UPDATE_KEY
from .yaml_utils import (
    METADATA_KEYS,
    load_yaml,
    load_main_config,
    parse_main_config,
    save_yaml_atomic,
    remove_metadata_keys,
    yaml_quote,
)
from .result import (
    RESULT_COMPLETED,
    RESULT_REVIEW_REQUIRED,
    RESULT_DEPLOYMENT_FAILURE,
    RESULT_ARCHIVE_FAILURE,
    SourceResult,
)


from .archive_inspection import (
    ArchiveInspectionError, inspect_zip, validate_destination, validate_deployment_paths,
)
from .deployment_manifest import (
    DeploymentManifestError, load_manifest, manifest_path, new_manifest, validate_manifest,
)
from .deployment_plan import build_deployment_plan, file_location
from .deployment_transaction import TransactionPreparationError, deployment_lock
from .deployment_journal import DeploymentJournalError, require_no_unfinished_transactions
from .deployment_preflight import DeploymentPreflightError
from .deployment_execute import DeploymentExecutionError, validate_deployment_root
from .deployment_recovery import DeploymentRecoveryError, deploy_zip_transaction
from .path_safety import validate_windows_parts
import yaml
from yaml import YAMLError


class MameDeploymentError(Exception):
    pass


def current_mame_release_version(inventory):
    versions = {
        extract_mame_version(entry["name"])
        for entry in inventory.get("entries", [])
        if entry["category"] == "MAME full sets"
        and entry["name"].startswith("MAME ")
        and " ROMs (merged)" in entry["name"]
    }
    versions.discard("unknown")
    if len(versions) != 1:
        return "unknown"
    return versions.pop()


def stable_mame_archive_identity(entry):
    name = entry.get("parent_name") or entry.get("name")

    if entry.get("destination_name"):
        return entry["destination_name"]

    return versionless_mame_name(
        name,
        entry["category"],
    )


def grouped_change_mapping(entries):
    grouped = {}

    for entry in entries:
        category = entry["category"]
        name = entry["name"]
        destination = entry.get("destination_name") or name

        grouped.setdefault(category, {})[name] = destination

    return grouped


def grouped_unresolved_mapping(unresolved):
    grouped = {}

    for item in unresolved:
        category = item["category"]
        name = item["name"]
        destination = item["destination"]

        grouped.setdefault(category, {})[name] = destination

    return grouped


UPDATE_CATEGORY = "MAME Update sets"


def update_range(name):
    """Return a version-independent family and numeric start/end releases."""
    match = re.fullmatch(
        r"(MAME - Update .+?) \(v0\.(\d+) to v0\.(\d+)\)( \(dir2dat\))?", name
    )
    if not match or int(match[2]) >= int(match[3]):
        raise MameDeploymentError(f"Invalid MAME Update set range: {name}")
    return match[1] + (match[4] or ""), int(match[2]), int(match[3])


def reconcile_mame_updates(raw, inventory):
    """Refresh known families in both Download and Skip without changing choices.

    Never guess between two ranges, roll backwards, or silently select a new
    family. An absent selected family is left in place for the normal review
    gate; an absent skipped family stays skipped.
    """
    current = {}
    for entry in inventory["entries"]:
        if entry["category"] != UPDATE_CATEGORY:
            continue
        name = entry["name"]
        family, _, _ = update_range(name)
        if family in current:
            raise MameDeploymentError(f"Ambiguous MAME Update set family: {family}")
        if not isinstance(entry.get("url"), str) or not entry["url"].strip():
            raise MameDeploymentError(f"Missing MAME Update set URL: {name}")
        current[family] = entry

    updated = deepcopy(raw)
    known = set()
    for section in ("download", "skip"):
        configured = flatten_download_mappings(
            normalise_mame_download_section(raw.get(section, {}))
        )
        for name, selection in configured.items():
            if selection["category"] != UPDATE_CATEGORY:
                continue
            family, start, end = update_range(name)
            if family in known:
                raise MameDeploymentError(f"Duplicate or contradictory MAME Update set family: {family}")
            known.add(family)
            entry = current.get(family)
            if entry is None or entry["name"] == name:
                continue
            _, new_start, new_end = update_range(entry["name"])
            if new_start < start or new_end <= end:
                raise MameDeploymentError(f"Non-forward MAME Update set range: {name} -> {entry['name']}")
            branch = updated[section][UPDATE_CATEGORY]
            subsection = selection["subsection"]
            if subsection is not None:
                branch = branch[subsection]
            destination = branch.pop(name)
            # Generated mappings keep the new range; custom paths stay intact.
            branch[entry["name"]] = entry["name"] if destination == name else destination

    added = [entry for family, entry in current.items() if family not in known]
    if added:
        skip = updated.get("skip")
        if skip in (None, []):
            updated["skip"] = skip = {}
        category = skip.get(UPDATE_CATEGORY)
        if category in (None, []):
            skip[UPDATE_CATEGORY] = category = {}
        for entry in added:
            branch = category
            if entry.get("subsection") is not None:
                branch = branch.setdefault(entry["subsection"], {})
            branch[entry["name"]] = entry["name"]

    settings = updated.get("settings", {})
    if not isinstance(settings, dict):
        raise MameDeploymentError("Invalid MAME settings.")
    legacy = settings.pop(UPDATE_KEY, None)
    if legacy is not None and type(legacy) is not bool:
        raise MameDeploymentError("Invalid legacy MAME Update sets preference.")
    # A former bulk=true choice or a false flag masking checked entries needs
    # explicit confirmation under the new tree-authoritative policy.
    legacy_review = legacy is True or (legacy is False and any(
        selection["category"] == UPDATE_CATEGORY
        for selection in flatten_download_mappings(
            normalise_mame_download_section(raw.get("download", {}))
        ).values()
    ))
    return updated, added, legacy_review


def write_grouped_yaml_mapping(lines, heading, grouped):
    lines.append(f"{heading}:")

    if not grouped:
        lines.append("  []")
        return

    for category, items in grouped.items():
        lines.append(f"  {yaml_quote(category)}:")

        for name, destination in items.items():
            lines.append(
                f"    {yaml_quote(name)}: {yaml_quote(destination)}"
            )


def load_keep_versions(config_path):
    config = load_main_config(config_path)
    try:
        keep = config["archive"]["keep_versions"]
    except (KeyError, TypeError) as error:
        raise MameDeploymentError("Missing archive.keep_versions setting.") from error
    if type(keep) is not int or (keep != -1 and keep < 1):
        raise MameDeploymentError("archive.keep_versions must be -1 or a positive integer.")
    return keep


def prune_mame_archives(archive_root, keep_versions, logger, *, protected_version=None):
    if keep_versions == -1:
        logger.log("MAME archive pruning: retaining all versions")
        return
    if keep_versions < 1:
        raise MameDeploymentError("Invalid MAME archive retention setting.")

    version_folders = [
        folder for folder in archive_root.iterdir()
        if folder.is_dir() and re.fullmatch(r"0\.\d+", folder.name)
    ]

    version_folders.sort(
        key=lambda folder: tuple(int(part) for part in folder.name.split(".")),
        reverse=True,
    )

    if protected_version is not None:
        protected = archive_root / protected_version
        if protected not in version_folders:
            raise MameDeploymentError(f"Current MAME archive version is missing: {protected_version}")
        version_folders.remove(protected)
        version_folders.insert(0, protected)

    removed_any = False

    for folder in version_folders[keep_versions:]:
        shutil.rmtree(folder)
        logger.log(f"MAME archive pruning: removed {folder}")
        removed_any = True

    if not removed_any:
        logger.log("MAME archive pruning: nothing to remove")


def extract_mame_version(name):
    update_match = re.search(r"\bv0\.\d+\s+to\s+v(0\.\d+)\b", name)

    if update_match:
        return update_match.group(1)

    match = re.search(r"\b0\.\d+\b", name)

    if match:
        return match.group(0)

    return "unknown"


def encode_url_path(url):
    parsed = urlparse(url)
    safe_path = quote(parsed.path)
    return parsed._replace(path=safe_path).geturl()


def load_mame_config(config_path):
    config = load_main_config(config_path)
    try:
        parent = config["romvault"]["datroot_parent"]
        folder = config["sources"]["mame"]["romset_folder"]
        cleanup = config["safety"]["allow_datroot_cleanup"]
    except (KeyError, TypeError) as error:
        raise MameDeploymentError(f"Missing or invalid global configuration: {error}") from error
    if type(cleanup) is not bool:
        raise MameDeploymentError("safety.allow_datroot_cleanup must be boolean.")
    return {
        "datroot_parent": parent,
        "mame_folder": folder,
        "allow_datroot_cleanup": cleanup,
    }


def normalise_mame_download_section(download_section):
    """Normalise MAME download YAML into category/subsection mappings."""
    if download_section is None or download_section == []:
        return {}
    if not isinstance(download_section, dict):
        raise MameDeploymentError("Invalid MAME selection mapping.")
    normalised = {}

    for category, value in download_section.items():
        if category in METADATA_KEYS:
            continue

        if value is None or value == []:
            continue
        if not isinstance(category, str) or not category or not isinstance(value, dict):
            raise MameDeploymentError(f"Invalid MAME category: {category}")

        normalised.setdefault(category, {})

        for key, item in value.items():
            if key in METADATA_KEYS or item is None or item == []:
                continue

            if isinstance(item, dict):
                normalised[category][key] = remove_metadata_keys(item)
            else:
                normalised[category].setdefault(None, {})[key] = item

    return normalised


def parse_mame_download_mappings(mame_yaml, *, config=None):
    """Parse selected MAME download mappings from mame.yaml."""
    if config is None:
        config = load_yaml(mame_yaml)
    if not isinstance(config, dict) or "download" not in config:
        raise MameDeploymentError("Invalid or missing MAME download mapping.")
    return normalise_mame_download_section(config["download"])


def flatten_download_mappings(grouped):
    selected = {}

    for category, subsections in grouped.items():
        for subsection, entries in subsections.items():
            for name, destination in entries.items():
                if (
                    not isinstance(name, str) or not name
                    or not isinstance(destination, str)
                    or name in selected
                    or (subsection is not None and not isinstance(subsection, str))
                ):
                    raise MameDeploymentError(f"Invalid or duplicate MAME selection: {name}")
                selected[name] = {
                    "category": category,
                    "subsection": subsection,
                    "destination": destination,
                }

    return selected


def load_mame_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def inventory_entries_by_name(inventory):
    """Index the inventory and retain the existing three EXTRAs selections."""
    items = inventory.get("entries") if isinstance(inventory, dict) else None
    if not isinstance(items, list):
        raise MameDeploymentError("Invalid MAME inventory.")

    entries = {}
    for entry in items:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str) or not entry["name"]
            or not isinstance(entry.get("category"), str) or not entry["category"]
        ):
            raise MameDeploymentError("Invalid MAME inventory entry.")
        name = entry["name"]
        if name in entries:
            raise MameDeploymentError(f"Duplicate MAME inventory entry: {name}")
        entries[name] = entry

        if entry["category"] == "MAME EXTRAs full sets" and name.endswith("EXTRAs"):
            # Preserve the existing bridge for the independently selected
            # EXTRAs DATs. The ZIP itself is checked before any deployment.
            for inner_file in ("artwork.dat", "samples.dat", "all_non-zipped_content.dat"):
                if inner_file in entries:
                    raise MameDeploymentError(f"Ambiguous MAME EXTRAs entry: {inner_file}")
                inner_entry = dict(entry)
                inner_entry["name"] = inner_file
                inner_entry["parent_name"] = name
                inner_entry["inner_file"] = inner_file
                entries[inner_file] = inner_entry

    return entries


def filename_from_url(url):
    return Path(urllib.request.urlparse(url).path).name


def download_zip(url, destination):
    encoded_url = encode_url_path(url)

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        destination.write_bytes(response.read())


def archive_folder_for_entry(archive_root, entry_name, entry):
    folder_name = entry.get("parent_name") or entry_name
    return archive_root / safe_folder_name(folder_name)


def latest_archive_zip(folder):
    if not folder.exists():
        return None

    zip_files = sorted(
        [path for path in folder.iterdir() if path.is_file() and path.suffix.lower() == ".zip"],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    if not zip_files:
        return None

    return zip_files[0]


def versionless_mame_name(name, category):
    if category == "MAME Update sets":
        return name

    return re.sub(r"\b0\.\d+\s+", "", name).strip()


def find_entry_by_destination(inventory, destination, *, category=None):
    matches = []
    for entry in inventory.get("entries", []):
        if category is not None and entry["category"] != category:
            continue
        candidate = entry.get("destination_name") or versionless_mame_name(
            entry["name"], entry["category"]
        )
        if candidate == destination:
            matches.append(entry)
    if len(matches) > 1:
        raise MameDeploymentError(f"Ambiguous MAME destination match: {destination}")
    return matches[0] if matches else None


def mame_collection_id(category, name):
    """Keep normal sets stable across releases; update ranges stay distinct."""
    return json.dumps([category, versionless_mame_name(name, category)], ensure_ascii=False)


def is_mame_update_entry_name(name):
    return name.startswith("MAME - Update ")


def resolve_selected_mame_entries(selected, inventory, entries_by_name):
    resolved = {}
    unresolved = []

    for name, selection in selected.items():
        entry = entries_by_name.get(name)

        if entry is None and not is_mame_update_entry_name(name):
            entry = find_entry_by_destination(
                inventory=inventory,
                destination=selection["destination"],
                category=selection["category"],
            )

        if (
            entry is None
            or entry["category"] != selection["category"]
            or versionless_mame_name(entry["name"], entry["category"])
            != versionless_mame_name(name, selection["category"])
        ):
            unresolved.append(
                {
                    "name": name,
                    "category": selection["category"],
                    "destination": selection["destination"],
                }
            )
            continue

        resolved[name] = entry

    return resolved, unresolved


def write_mame_deployment_changes_yaml(path, unresolved, added, *, update_review=False):
    lines = [
        "# dat-curator MAME deployment review gate",
        "#",
        "# Some selected MAME entries no longer exist in the current inventory.",
        "# This usually means update sets have changed, or an upstream DAT was removed.",
        "#",
        "# Review config/sources/mame.yaml, update your selections,",
        "# then delete this file and run dat-curator again.",
        "",
    ]

    if update_review:
        lines = [
            "# dat-curator MAME Update set review gate",
            "# Review the Update sets in mame.yaml. The selection tree now controls",
            "# individual update families, including dir2dat variants.",
            "# New families are initially skipped. Save choices before completing review.",
            "",
        ]

    removed_grouped = grouped_unresolved_mapping(unresolved)
    added_grouped = grouped_change_mapping(added)

    write_grouped_yaml_mapping(lines, "removed", removed_grouped)

    lines.append("")

    write_grouped_yaml_mapping(lines, "added", added_grouped)

    lines.append("")

    # An externally introduced gate must not be overwritten.
    with path.open("x", encoding="utf-8") as file:
        file.write("\n".join(lines))


def mame_archive_location(archive_root, current_version, name, entry):
    url = entry.get("url")
    if not isinstance(url, str) or not url:
        raise MameDeploymentError(f"Selected MAME entry has no download URL: {name}")
    archive_identity = stable_mame_archive_identity(entry)
    folder = safe_folder_name(archive_identity)
    validate_windows_parts(folder)
    filename = Path(unquote(urlparse(url).path)).name
    if not filename.lower().endswith(".zip"):
        filename = f"{safe_folder_name(name)}.zip"
    validate_windows_parts(filename)
    return archive_root / current_version / folder / filename


def obtain_mame_extras_archive(archive_root, current_version, entry, logger):
    """Share the versioned EXTRAs ZIP between discovery and deployment.

    A valid legacy inspection ZIP can seed the new location without network IO.
    Leave the old copy untouched; never follow a reparse point or publish a
    partial/corrupt ZIP.
    """
    name = entry.get("parent_name") or entry["name"]
    destination = mame_archive_location(archive_root, current_version, name, entry)
    # file_location must start above archive_root to inspect its ancestors too.
    project = archive_root.parents[2]
    relative = destination.relative_to(project).as_posix()
    status, _ = file_location(project, relative)
    if status == "file":
        logger.log(f"MAME EXTRAs ZIP already archived: {destination}")
        inspect_zip(destination)
        return destination
    if status != "missing":
        raise MameDeploymentError(f"Unsafe MAME EXTRAs archive: {destination}")
    legacy_name = Path(entry["url"]).name
    if not legacy_name.lower().endswith(".zip"):
        legacy_name = safe_folder_name(name) + ".zip"
    validate_windows_parts(legacy_name)
    legacy = archive_root / safe_folder_name(name) / legacy_name
    legacy_status, _ = file_location(project, legacy.relative_to(project).as_posix())
    if legacy_status not in ("file", "missing"):
        raise MameDeploymentError(f"Unsafe legacy MAME EXTRAs archive: {legacy}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".part",
                                         prefix=".mame-extras-", delete=False) as output:
            temporary = Path(output.name)
        if legacy_status == "file":
            logger.progress(f"Reusing previously archived MAME EXTRAs ZIP: {legacy.name}")
            shutil.copyfile(legacy, temporary)
        else:
            logger.progress(f"Downloading MAME EXTRAs DAT ZIP for inspection: {name}")
            download_zip(entry["url"], temporary)
        if not inspect_zip(temporary):
            raise MameDeploymentError("MAME EXTRAs ZIP contains no files.")
        if file_location(project, relative)[0] != "missing":
            raise MameDeploymentError(f"MAME EXTRAs archive changed during acquisition: {destination}")
        os.replace(temporary, destination)
        temporary = None
        logger.progress(f"MAME EXTRAs DAT ZIP archived: {destination}")
        return destination
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def obtain_selected_mame_archives(
    selected,
    resolved_entries,
    archive_root,
    current_version,
    logger,
):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected MAME DAT ZIP archives...")

    total_entries = len(selected)

    if total_entries:
        logger.report_progress(
            source="mame",
            phase="obtaining_archives",
            current=0,
            total=total_entries,
            message=f"Preparing {total_entries} selected MAME archives...",
        )

    for index, name in enumerate(selected, start=1):
        logger.report_progress(
            source="mame",
            phase="obtaining_archives",
            current=index - 1,
            total=total_entries,
            item=name,
            message=f"Checking archive {index}/{total_entries}: {name}",
        )
        entry = resolved_entries.get(name)

        logger.log("")
        logger.log(f"Checking MAME DAT entry: {name}")

        if entry is None:
            raise MameDeploymentError(
                "Selected MAME entry not found in current inventory: "
                f"{name}\n"
                "This may indicate that MAME update sets have changed. "
                "Review config/sources/mame.yaml and regenerate selections if needed."
            )

        url = entry.get("url")
        if not url:
            raise MameDeploymentError(f"Selected MAME entry has no download URL: {name}")

        archive_identity = stable_mame_archive_identity(entry)
        logger.log(f"  Archive identity: {archive_identity}")
        logger.log(f"  Archive version: {current_version}")

        destination = mame_archive_location(archive_root, current_version, name, entry)
        if (
            entry.get("parent_name") and entry["category"] == "MAME EXTRAs full sets"
            and destination not in archive_paths.values()
        ):
            destination = obtain_mame_extras_archive(archive_root, current_version, entry, logger)
        destination.parent.mkdir(parents=True, exist_ok=True)

        if destination.exists():
            logger.log(f"  Status: skipped - already archived: {destination.name}")
        else:
            logger.log(f"  Status: downloading: {url}")
            try:
                download_zip(url, destination)
            except OSError as error:
                logger.log(f"  Status: failed - {error}")
                raise MameDeploymentError(
                    "MAME ZIP download failed. Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[name] = destination

        logger.report_progress(
            source="mame",
            phase="obtaining_archives",
            current=index,
            total=total_entries,
            item=name,
            message=f"Archive ready: {name}",
        )

    return archive_paths


def prepare_mame_manifest(selected, resolved_entries, archive_paths, root):
    """Build actual file ownership, including individual selected EXTRAs."""
    manifest = new_manifest("mame", root)
    all_paths = []
    archives = {}
    inner_files = {}
    for name, selection in selected.items():
        entry = resolved_entries[name]
        category = selection["category"]
        stable_name = versionless_mame_name(name, category)
        identity = mame_collection_id(category, name)
        if identity in manifest["collections"]:
            raise MameDeploymentError(f"Duplicate stable MAME selection: {name}")
        prefix = selection["destination"]
        inner = entry.get("inner_file")
        files = inspect_zip(archive_paths[name], destination=prefix, inner_file=inner)
        if not files:
            raise MameDeploymentError(f"Archive contains no deployable files: {name}")
        manifest["collections"][identity] = {
            "version": entry.get("parent_name") or entry["name"],
            "category": category,
            "name": stable_name,
            "files": files,
        }
        all_paths.extend(item["path"] for item in files)
        archives[identity] = (archive_paths[name], prefix)
        if inner is not None:
            inner_files[identity] = inner

    validate_deployment_paths(all_paths)
    validate_manifest(manifest, "mame", root)
    return manifest, archives, inner_files


def deploy_selected_mame_entries(project_root, sources_dir, state_dir, logger):
    """Acquire archives and deploy a verified ownership transaction."""
    try:
        return _deploy_selected_mame_entries(
            Path(project_root), sources_dir, state_dir, logger
        )
    except ArchiveInspectionError as error:
        outcome = RESULT_ARCHIVE_FAILURE
        details = str(error)
    except (
        MameDeploymentError, DeploymentManifestError, TransactionPreparationError,
        DeploymentJournalError, DeploymentPreflightError, DeploymentExecutionError,
        DeploymentRecoveryError, OSError, ValueError, YAMLError,
    ) as error:
        outcome = RESULT_DEPLOYMENT_FAILURE
        details = str(error)

    logger.log(f"MAME deployment stopped: {details}")
    return SourceResult(
        source_name="mame", source_label="MAME", outcome=outcome,
        message="MAME deployment could not be completed safely.", details=[details],
    )


def _deploy_selected_mame_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    mame_yaml = sources_dir / "mame.yaml"
    changes_yaml = sources_dir / "mame_changes.yaml"
    inventory_json = state_dir / "mame_inventory.json"
    archive_root = project_root / "data" / "archive" / "mame"

    config = load_mame_config(config_path)
    keep_versions = load_keep_versions(config_path)
    if keep_versions != -1 and keep_versions < 1:
        raise MameDeploymentError("Invalid MAME archive retention setting.")
    parent = Path(config["datroot_parent"])
    root = validate_deployment_root(project_root, parent, config["mame_folder"])

    with deployment_lock(project_root, root) as transaction_root:
        require_no_unfinished_transactions(transaction_root)
        if changes_yaml.exists():
            return SourceResult(
                source_name="mame", source_label="MAME", outcome=RESULT_REVIEW_REQUIRED,
                message="MAME review is pending.", details=[str(changes_yaml)],
            )

        if file_location(project_root, mame_yaml.relative_to(project_root).as_posix())[0] != "file":
            raise MameDeploymentError("Missing or unsafe MAME source configuration.")
        if file_location(project_root, changes_yaml.relative_to(project_root).as_posix())[0] != "missing":
            raise MameDeploymentError("Unsafe MAME review gate.")
        source_snapshot = mame_yaml.read_bytes()
        raw = parse_main_config(source_snapshot.decode("utf-8"))
        inventory = load_mame_inventory(inventory_json)
        entries_by_name = inventory_entries_by_name(inventory)
        refreshed, added_updates, legacy_review = reconcile_mame_updates(raw, inventory)
        if refreshed != raw and any(
            isinstance(event, yaml.AliasEvent)
            for event in yaml.parse(source_snapshot.decode("utf-8"), Loader=yaml.SafeLoader)
        ):
            raise MameDeploymentError("Cannot safely refresh aliased MAME configuration.")
        if added_updates or legacy_review:
            # Gate first: failure to save selections must never unlock a run.
            write_mame_deployment_changes_yaml(changes_yaml, [], added_updates,
                                               update_review=True)
        if refreshed != raw:
            if (file_location(project_root, mame_yaml.relative_to(project_root).as_posix())[0] != "file"
                    or mame_yaml.read_bytes() != source_snapshot):
                raise MameDeploymentError("MAME configuration changed during inventory refresh.")
            save_yaml_atomic(mame_yaml, refreshed)
            raw = refreshed
            logger.log("MAME Update set selections refreshed; saved family choices retained.")
        if added_updates or legacy_review:
            return SourceResult(
                source_name="mame", source_label="MAME", outcome=RESULT_REVIEW_REQUIRED,
                message="Review new MAME Update set choices before deployment.",
                details=[str(changes_yaml)],
            )
        selected = flatten_download_mappings(parse_mame_download_mappings(mame_yaml, config=raw))
        if not selected:
            logger.log("No MAME DAT entries selected; retaining existing DATs.")
            return SourceResult(
                source_name="mame", source_label="MAME", outcome=RESULT_COMPLETED,
                message="No MAME DAT entries selected for processing.",
            )

        relative = manifest_path(project_root, "mame").relative_to(project_root)
        status, path = file_location(project_root, relative.as_posix())
        if status not in ("file", "missing"):
            raise MameDeploymentError(f"Unsafe ownership manifest: {path}")
        existing = load_manifest(project_root, "mame", root)
        for identity, collection in existing["collections"].items():
            category, name = collection.get("category"), collection.get("name")
            if (
                not isinstance(category, str) or not category
                or not isinstance(name, str) or not name
                or name != versionless_mame_name(name, category)
                or identity != mame_collection_id(category, name)
            ):
                raise MameDeploymentError(f"Invalid MAME ownership identity: {identity}")

        logger.progress("MAME: checking selected entries...")
        resolved_entries, unresolved = resolve_selected_mame_entries(
            selected, inventory, entries_by_name
        )
        if unresolved:
            logger.progress("MAME: review required before deployment.")
            write_mame_deployment_changes_yaml(changes_yaml, unresolved, [])
            logger.log(f"Created review gate: {changes_yaml}")
            return SourceResult(
                source_name="mame", source_label="MAME", outcome=RESULT_REVIEW_REQUIRED,
                message="Selected MAME DAT entries require review.",
                details=[f"Unresolved entries: {len(unresolved)}", str(changes_yaml)],
            )

        current_version = current_mame_release_version(inventory)
        if current_version == "unknown":
            raise MameDeploymentError("Cannot determine current MAME release version.")
        logger.log(f"Current MAME archive version: {current_version}")

        update_category = UPDATE_CATEGORY
        update_names = {name for name, item in selected.items() if item["category"] == update_category}

        selected_ids = set()
        destinations = {}
        for name, selection in selected.items():
            identity = mame_collection_id(selection["category"], name)
            if identity in selected_ids:
                raise MameDeploymentError(f"Duplicate stable MAME selection: {name}")
            selected_ids.add(identity)
            validate_destination(selection["destination"])
            entry = resolved_entries[name]
            path = mame_archive_location(archive_root, current_version, name, entry)
            key = str(path).casefold()
            if key in destinations and destinations[key] != entry["url"]:
                raise MameDeploymentError(f"MAME archive path collision: {path}")
            destinations[key] = entry["url"]

        skipped = flatten_download_mappings(normalise_mame_download_section(raw.get("skip", {})))
        skipped_ids = {}
        for name, item in skipped.items():
            key = mame_collection_id(item["category"], name)
            if key in skipped_ids or key in selected_ids:
                raise MameDeploymentError(f"Duplicate or contradictory MAME selection: {name}")
            skipped_ids[key] = name

        logger.report_progress(
            source="mame", phase="preparing_archives",
            message="Preparing selected MAME archive acquisition...",
        )
        archive_paths = obtain_selected_mame_archives(
            selected, resolved_entries, archive_root, current_version, logger
        )
        proposed, archives, inner_files = prepare_mame_manifest(
            selected, resolved_entries, archive_paths, root
        )
        actions = build_deployment_plan(existing, proposed, "mame", root)

        for action in actions:
            logger.log(f"  {action['action']}: {action['path']}")
            if action["action"] == "conflict":
                raise MameDeploymentError(f"{action['path']}: {action['reason']}")

        removals = [action for action in actions if action["action"] in ("remove", "missing")]
        if removals:
            if not config["allow_datroot_cleanup"]:
                raise MameDeploymentError(
                    "Owned DAT removal requires safety.allow_datroot_cleanup."
                )
            # A removed Update range needs a fully acquired forward replacement
            # in its own family, or an explicit, currently published Skip choice.
            selected_families = {update_range(name)[0]: name for name in update_names}
            skipped_families = {
                update_range(name)[0]: name for name, item in skipped.items()
                if item["category"] == update_category
            }
            for identity in {action["collection"] for action in removals} - selected_ids:
                collection = existing["collections"][identity]
                name, category = collection["name"], collection["category"]
                if category == update_category:
                    family, start, end = update_range(name)
                    replacement = selected_families.get(family)
                    skip_name = skipped_families.get(family)
                    candidate = replacement or skip_name
                    if candidate is None or candidate not in entries_by_name:
                        raise MameDeploymentError(f"No current replacement or explicit deselection for owned Update set: {name}")
                    _, new_start, new_end = update_range(candidate)
                    if candidate != name and (new_start < start or new_end <= end):
                        raise MameDeploymentError(f"No forward replacement for owned Update set: {name}")
                else:
                    skip_name = skipped_ids.get(identity)
                    if skip_name is None:
                        raise MameDeploymentError(f"No explicit deselection: {category} / {name}")
                    resolved, unresolved_skip = resolve_selected_mame_entries(
                        {skip_name: skipped[skip_name]}, inventory, entries_by_name
                    )
                    if unresolved_skip or not resolved[skip_name].get("url"):
                        raise MameDeploymentError(
                            f"No explicit deselection in current inventory: {category} / {name}"
                        )

        if (
            changes_yaml.exists()
            or load_main_config(mame_yaml) != raw
            or load_mame_config(config_path) != config
            or load_keep_versions(config_path) != keep_versions
        ):
            raise MameDeploymentError("Configuration or review state changed during acquisition.")

        deploy_zip_transaction(
            project_root, "mame", root, parent, transaction_root,
            existing, proposed, actions, archives, logger,
            removals_approved=bool(removals), inner_files=inner_files,
        )

        logger.report_progress(
            source="mame", phase="pruning_archives",
            message="Applying MAME archive retention policy...",
        )
        logger.log(f"Applying MAME archive retention policy (keep_versions={keep_versions})")
        prune_mame_archives(archive_root, keep_versions, logger, protected_version=current_version)

    return SourceResult(
        source_name="mame", source_label="MAME", outcome=RESULT_COMPLETED,
        message="MAME completed successfully.",
    )
