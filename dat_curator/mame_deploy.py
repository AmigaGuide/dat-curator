import json
import shutil
import urllib.request
import zipfile
import re
from pathlib import Path
from urllib.parse import quote, urlparse, unquote

from . import __version__
from .utils import safe_folder_name, unquote_yaml_value
from .mame_options import read_mame_options
from .yaml_utils import (
    METADATA_KEYS,
    load_yaml,
    remove_metadata_keys,
    yaml_quote,
)
from .result import (
    RESULT_COMPLETED,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)


class MameDeploymentError(Exception):
    pass


def current_mame_release_version(inventory):
    for entry in inventory.get("entries", []):
        if entry["name"].startswith("MAME ") and " ROMs (merged)" in entry["name"]:
            version = extract_mame_version(entry["name"])

            if version != "unknown":
                return version

    return "unknown"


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


def find_added_update_entries(inventory, selected):
    selected_names = set(selected)

    added = []

    for entry in inventory.get("entries", []):
        if entry["category"] != "MAME Update sets":
            continue

        if entry["name"] not in selected_names:
            added.append(entry)

    return added


def select_current_mame_update_sets(selected, inventory, mame_yaml, logger):
    """Use the current inventory for Update sets, not version-specific YAML names.

    Existing manually selected Update sets are deliberately ignored here.
    Unrelated MAME download selections remain unchanged. No files are altered.
    """
    enabled = read_mame_options(mame_yaml)["download_update_sets"]
    effective = {
        name: details
        for name, details in selected.items()
        if details["category"] != "MAME Update sets"
    }

    old_count = len(selected) - len(effective)
    if old_count:
        logger.log(
            f"MAME: ignoring {old_count} legacy version-specific Update set "
            "selection(s); using the Update sets preference instead."
        )

    if not enabled:
        logger.log("MAME Update sets disabled: no Update sets selected.")
        return effective

    count = 0
    selected_update_names = set()
    for entry in inventory.get("entries", []):
        if entry.get("category") != "MAME Update sets":
            continue

        name = entry.get("name")
        url = entry.get("url")
        if not isinstance(name, str) or not name.strip() or not isinstance(url, str) or not url.strip():
            raise MameDeploymentError(
                "MAME Update set inventory contains an entry without a valid name or URL."
            )
        if name in effective:
            raise MameDeploymentError(
                f"MAME Update set conflicts with another selected entry: {name}"
            )
        if name in selected_update_names:
            raise MameDeploymentError(
                f"Duplicate MAME Update set in current inventory: {name}"
            )

        effective[name] = {
            "category": "MAME Update sets",
            "subsection": entry.get("subsection"),
            "destination": entry.get("destination_name") or name,
        }
        selected_update_names.add(name)
        count += 1

    logger.log(f"MAME Update sets enabled: {count} current set(s) selected.")
    return effective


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
    with config_path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            stripped = raw_line.strip()

            if stripped.startswith("keep_versions:"):
                _, value = stripped.split(":", 1)
                return int(value.strip())

    return 1


def prune_mame_archives(archive_root, keep_versions, logger):
    version_folders = [
        folder for folder in archive_root.iterdir()
        if folder.is_dir() and re.fullmatch(r"0\.\d+", folder.name)
    ]

    version_folders.sort(
        key=lambda folder: tuple(int(part) for part in folder.name.split(".")),
        reverse=True,
    )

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
    datroot_parent = None
    mame_folder = None
    allow_datroot_cleanup = None

    current_section = []

    with config_path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.rstrip("\n")

            if not line.strip() or line.lstrip().startswith("#"):
                continue

            indent = len(line) - len(line.lstrip(" "))
            stripped = line.strip()

            if stripped.endswith(":"):
                level = indent // 2
                current_section = current_section[:level]
                current_section.append(stripped[:-1])
                continue

            if ":" not in stripped:
                continue

            key, value = stripped.split(":", 1)
            path_key = tuple(current_section + [key.strip()])
            value = unquote_yaml_value(value)

            if path_key == ("romvault", "datroot_parent"):
                datroot_parent = value

            elif path_key == ("sources", "mame", "romset_folder"):
                mame_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

    if datroot_parent is None:
        raise MameDeploymentError(
            "Unable to determine romvault.datroot_parent from config.yaml"
        )

    if mame_folder is None:
        raise MameDeploymentError(
            "Unable to determine sources.mame.romset_folder from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise MameDeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "mame_folder": mame_folder,
        "allow_datroot_cleanup": allow_datroot_cleanup,
    }


def clear_folder_contents(folder, logger):
    if not folder.exists():
        folder.mkdir(parents=True, exist_ok=True)
        return

    logger.log(f"Cleaning existing deployment folder: {folder}")

    for item in folder.iterdir():
        if item.is_dir():
            shutil.rmtree(item)
            logger.log(f"  Removed folder: {item}")
        else:
            item.unlink()
            logger.log(f"  Removed file: {item}")


def normalise_mame_download_section(download_section):
    """Normalise MAME download YAML into category/subsection mappings."""
    normalised = {}

    for category, value in download_section.items():
        if category in METADATA_KEYS:
            continue

        if not isinstance(value, dict):
            continue

        normalised.setdefault(category, {})

        for key, item in value.items():
            if key in METADATA_KEYS:
                continue

            if isinstance(item, dict):
                normalised[category][key] = remove_metadata_keys(item)
            else:
                normalised[category].setdefault(None, {})[key] = item

    return normalised


def parse_mame_download_mappings(mame_yaml):
    """Parse selected MAME download mappings from mame.yaml."""
    config = load_yaml(mame_yaml)

    download_section = config.get("download", {})

    if not isinstance(download_section, dict):
        return {}

    return normalise_mame_download_section(download_section)


def flatten_download_mappings(grouped):
    selected = {}

    for category, subsections in grouped.items():
        for subsection, entries in subsections.items():
            for name, destination in entries.items():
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
    # This is a temporary hardcoded bridge.
    # Better later: store the expanded EXTRAs entries in mame_inventory.json too,
    # so deployment doesn’t need to know the filenames.

    entries = {}

    for entry in inventory.get("entries", []):
        entries[entry["name"]] = entry

        if (
            entry["category"] == "MAME EXTRAs full sets"
            and entry["name"].endswith("EXTRAs")
        ):
            # These are derived from the already-inspected EXTRAs ZIP in mame.yaml.
            # They all use the parent EXTRAs ZIP URL, but extract only one inner file.
            for inner_file in ("artwork.dat", "samples.dat", "all_non-zipped_content.dat"):
                inner_entry = dict(entry)
                inner_entry["name"] = inner_file
                inner_entry["parent_name"] = entry["name"]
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


def find_entry_by_destination(inventory, destination):
    for entry in inventory.get("entries", []):
        candidate_destination = entry.get("destination_name")

        if candidate_destination is None:
            candidate_destination = versionless_mame_name(
                entry["name"],
                entry["category"],
            )

        if candidate_destination == destination:
            return entry

    return None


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
            )

        if entry is None:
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


def write_mame_deployment_changes_yaml(path, unresolved, added):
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

    removed_grouped = grouped_unresolved_mapping(unresolved)
    added_grouped = grouped_change_mapping(added)

    write_grouped_yaml_mapping(lines, "removed", removed_grouped)

    lines.append("")

    write_grouped_yaml_mapping(lines, "added", added_grouped)

    lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")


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

        archive_folder = (
            archive_root
            / current_version
            / safe_folder_name(archive_identity)
        )

        archive_folder.mkdir(parents=True, exist_ok=True)

        filename = Path(unquote(urlparse(url).path)).name
        if not filename.lower().endswith(".zip"):
            filename = f"{safe_folder_name(name)}.zip"

        destination = archive_folder / filename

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


def extract_zip_to_destination(zip_path, destination_folder, inner_file=None):
    destination_folder.mkdir(parents=True, exist_ok=True)

    extracted_count = 0

    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue

            member_name = Path(member.filename).name

            if inner_file and member_name != inner_file:
                continue

            archive.extract(member, destination_folder)
            extracted_count += 1

    return extracted_count


def deploy_selected_mame_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    mame_yaml = sources_dir / "mame.yaml"
    inventory_json = state_dir / "mame_inventory.json"
    archive_root = project_root / "data" / "archive" / "mame"

    config = load_mame_config(config_path)

    mame_root = Path(config["datroot_parent"]) / config["mame_folder"]

    grouped_downloads = parse_mame_download_mappings(mame_yaml)
    configured = flatten_download_mappings(grouped_downloads)

    inventory = load_mame_inventory(inventory_json)
    selected = select_current_mame_update_sets(
        selected=configured,
        inventory=inventory,
        mame_yaml=mame_yaml,
        logger=logger,
    )

    if not selected:
        logger.log("No MAME DAT entries selected for download.")
        logger.log("Choose ordinary MAME entries or enable MAME Update sets.")
        return SourceResult(
            source_name="mame",
            source_label="MAME",
            outcome=RESULT_COMPLETED,
            message="No MAME DAT entries selected for processing.",
        )

    entries_by_name = inventory_entries_by_name(inventory)

    changes_yaml = sources_dir / "mame_changes.yaml"

    logger.progress("MAME: checking selected entries...")

    resolved_entries, unresolved = resolve_selected_mame_entries(
        selected=selected,
        inventory=inventory,
        entries_by_name=entries_by_name,
    )

    if unresolved:
        logger.progress("MAME: review required before deployment.")
        logger.log("MAME inventory changes detected before deployment.")
        logger.log(f"Unresolved selected entries: {len(unresolved)}")

        added = find_added_update_entries(inventory, selected)

        write_mame_deployment_changes_yaml(
            path=changes_yaml,
            unresolved=unresolved,
            added=added,
        )

        logger.log(f"Created review gate: {changes_yaml}")
        logger.log("Deployment skipped until changes are reviewed.")
        return SourceResult(
            source_name="mame",
            source_label="MAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Selected MAME DAT entries require review.",
            details=[
                f"Unresolved entries: {len(unresolved)}",
                str(changes_yaml),
            ],
        )

    current_version = current_mame_release_version(inventory)
    logger.log(f"Current MAME archive version: {current_version}")

    logger.report_progress(
        source="mame",
        phase="preparing_archives",
        message="Preparing selected MAME archive acquisition...",
    )

    archive_paths = obtain_selected_mame_archives(
        selected=selected,
        resolved_entries=resolved_entries,
        archive_root=archive_root,
        current_version=current_version,
        logger=logger,
    )

    total_entries = len(selected)

    logger.report_progress(
        source="mame",
        phase="deploying_dats",
        current=0,
        total=total_entries,
        message=f"Preparing to deploy {total_entries} MAME DAT entries...",
    )

    logger.log("")
    logger.log("Deploying MAME DATs to the configured destination...")
    logger.log(f"Destination root: {mame_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for MAME deployment.")
        clear_folder_contents(mame_root, logger)
    else:
        logger.log("Safety cleanup disabled for MAME deployment.")
        logger.log("Existing files in the MAME DatRoot folder will not be removed.")

    for index, (name, selection) in enumerate(selected.items(), start=1):
        zip_path = archive_paths[name]
        destination_folder = mame_root / selection["destination"]

        logger.report_progress(
            source="mame",
            phase="deploying_dats",
            current=index - 1,
            total=total_entries,
            item=name,
            message=f"Extracting DAT entry {index}/{total_entries}: {name}",
        )

        logger.log("")
        entry = resolved_entries[name]
        display_name = entry.get("name") or name

        logger.log(f"Deploying MAME DAT entry: {display_name}")
        logger.log(f"  Destination folder: {destination_folder}")

        entry = resolved_entries[name]

        extracted_count = extract_zip_to_destination(
            zip_path=zip_path,
            destination_folder=destination_folder,
            inner_file=entry.get("inner_file"),
        )

        logger.log(f"  Extracted files: {extracted_count}")
        logger.report_progress(
            source="mame",
            phase="deploying_dats",
            current=index,
            total=total_entries,
            item=name,
            message=f"DAT entry deployed: {name}",
        )

    logger.report_progress(
        source="mame",
        phase="pruning_archives",
        message="Applying MAME archive retention policy...",
    )

    keep_versions = load_keep_versions(config_path)

    logger.log("")
    logger.log(f"Applying MAME archive retention policy (keep_versions={keep_versions})")

    prune_mame_archives(
        archive_root=archive_root,
        keep_versions=keep_versions,
        logger=logger,
    )

    return SourceResult(
        source_name="mame",
        source_label="MAME",
        outcome=RESULT_COMPLETED,
        message="MAME completed successfully.",
    )
