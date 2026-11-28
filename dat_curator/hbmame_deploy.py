import json
import re
import shutil
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .utils import safe_folder_name, unquote_yaml_value
from .yaml_utils import METADATA_KEYS, load_yaml, remove_metadata_keys
from .result import RESULT_COMPLETED, SourceResult


class HBMameDeploymentError(Exception):
    pass


def update_set_family_name(name):
    return re.sub(
        r"\s+\(v0\.\d+(?:\.\d+)?\s+to\s+v0\.\d+(?:\.\d+)?\)",
        "",
        name,
    ).strip()


def is_hbmame_update_category(category):
    return category == "HBMAME Update sets"


def versionless_hbmame_entry_name(name):
    return re.sub(r"\b0\.\d+(?:\.\d+)?\s+", "", name).strip()


def inventory_entries_by_matching_key(inventory):
    entries = {}

    for entry in inventory.get("entries", []):
        name = entry["name"]
        category = entry.get("category")

        entries[name] = entry

        if is_hbmame_update_category(category):
            entries.setdefault(update_set_family_name(name), entry)
        else:
            entries.setdefault(versionless_hbmame_entry_name(name), entry)

    return entries


def encode_url_path(url):
    parsed = urlparse(url)
    safe_path = quote(parsed.path)
    return parsed._replace(path=safe_path).geturl()


def extract_hbmame_version(name):
    update_match = re.search(
        r"\bv(0\.\d+(?:\.\d+)?)\s+to\s+v(0\.\d+(?:\.\d+)?)\b",
        name,
    )

    if update_match:
        return update_match.group(2)

    match = re.search(r"\b0\.\d+(?:\.\d+)?\b", name)

    if match:
        return match.group(0)

    return "unknown"


def load_keep_versions(config_path):
    with config_path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            stripped = raw_line.strip()

            if stripped.startswith("keep_versions:"):
                _, value = stripped.split(":", 1)
                return int(value.strip())

    return 1


def load_hbmame_config(config_path):
    datroot_parent = None
    hbmame_folder = None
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

            elif path_key == ("sources", "hbmame", "romset_folder"):
                hbmame_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

    if datroot_parent is None:
        raise HBMameDeploymentError(
            "Unable to determine romvault.datroot_parent from config.yaml"
        )

    if hbmame_folder is None:
        raise HBMameDeploymentError(
            "Unable to determine sources.hbmame.romset_folder from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise HBMameDeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "hbmame_folder": hbmame_folder,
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


def normalise_hbmame_download_section(download_section):
    """Normalise HBMAME download YAML into category/subsection mappings."""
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


def parse_hbmame_download_mappings(hbmame_yaml):
    """Parse selected HBMAME download mappings from hbmame.yaml."""
    config = load_yaml(hbmame_yaml)

    download_section = config.get("download", {})

    if not isinstance(download_section, dict):
        return {}

    return normalise_hbmame_download_section(download_section)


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


def load_hbmame_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def inventory_entries_by_name(inventory):
    return {
        entry["name"]: entry
        for entry in inventory.get("entries", [])
    }


def download_zip(url, destination):
    encoded_url = encode_url_path(url)

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        destination.write_bytes(response.read())


def obtain_selected_hbmame_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected HBMAME DAT ZIP archives...")

    total_entries = len(selected)

    if total_entries:
        logger.report_progress(
            source="hbmame",
            phase="obtaining_archives",
            current=0,
            total=total_entries,
            message=f"Preparing {total_entries} selected HBMAME archives...",
        )

    for index, name in enumerate(selected, start=1):
        logger.report_progress(
            source="hbmame",
            phase="obtaining_archives",
            current=index - 1,
            total=total_entries,
            item=name,
            message=f"Checking archive {index}/{total_entries}: {name}",
        )

        entry = entries_by_name.get(name)

        if entry is None:
            selection = selected[name]

            if is_hbmame_update_category(selection["category"]):
                match_key = update_set_family_name(name)
            else:
                match_key = versionless_hbmame_entry_name(name)

            entry = entries_by_name.get(match_key)

        logger.log("")
        logger.log(f"Checking HBMAME DAT entry: {name}")

        if entry is None:
            raise HBMameDeploymentError(
                f"Selected HBMAME entry not found in inventory: {name}"
            )

        selected[name]["matched_name"] = entry["name"]

        url = entry.get("url")
        if not url:
            raise HBMameDeploymentError(
                f"Selected HBMAME entry has no download URL: {name}"
            )

        current_name = entry["name"]
        archive_identity = entry.get("parent_name") or current_name
        logger.log(f"  Archive identity: {archive_identity}")

        version = extract_hbmame_version(archive_identity)
        logger.log(f"  Archive version: {version}")

        archive_folder = archive_root / version / safe_folder_name(archive_identity)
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
                raise HBMameDeploymentError(
                    "HBMAME ZIP download failed. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[name] = destination

        logger.report_progress(
            source="hbmame",
            phase="obtaining_archives",
            current=index,
            total=total_entries,
            item=name,
            message=f"Archive ready: {name}",
        )

    return archive_paths


def extract_zip_to_destination(zip_path, destination_folder):
    destination_folder.mkdir(parents=True, exist_ok=True)

    extracted_count = 0

    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue

            archive.extract(member, destination_folder)
            extracted_count += 1

    return extracted_count


def prune_hbmame_archives(archive_root, keep_versions, logger):
    if not archive_root.exists():
        logger.log("HBMAME archive pruning: archive folder does not exist")
        return

    version_folders = [
        folder for folder in archive_root.iterdir()
        if folder.is_dir() and re.fullmatch(r"0\.\d+(?:\.\d+)?", folder.name)
    ]

    version_folders.sort(
        key=lambda folder: tuple(int(part) for part in folder.name.split(".")),
        reverse=True,
    )

    removed_any = False

    for folder in version_folders[keep_versions:]:
        shutil.rmtree(folder)
        logger.log(f"HBMAME archive pruning: removed {folder}")
        removed_any = True

    if not removed_any:
        logger.log("HBMAME archive pruning: nothing to remove")


def deploy_selected_hbmame_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    hbmame_yaml = sources_dir / "hbmame.yaml"
    inventory_json = state_dir / "hbmame_inventory.json"
    archive_root = project_root / "data" / "archive" / "hbmame"

    config = load_hbmame_config(config_path)

    hbmame_root = Path(config["datroot_parent"]) / config["hbmame_folder"]

    grouped_downloads = parse_hbmame_download_mappings(hbmame_yaml)
    selected = flatten_download_mappings(grouped_downloads)

    if not selected:
        logger.log("No HBMAME DAT entries selected for download.")
        logger.log("Edit config/sources/hbmame.yaml and move entries into download.")
        return SourceResult(
            source_name="hbmame",
            source_label="HBMAME",
            outcome=RESULT_COMPLETED,
            message="No HBMAME DAT entries selected for processing.",
        )

    inventory = load_hbmame_inventory(inventory_json)
    entries_by_name = inventory_entries_by_matching_key(inventory)

    logger.report_progress(
        source="hbmame",
        phase="preparing_archives",
        message="Preparing selected HBMAME archive acquisition...",
    )

    archive_paths = obtain_selected_hbmame_archives(
        selected=selected,
        entries_by_name=entries_by_name,
        archive_root=archive_root,
        logger=logger,
    )

    total_entries = len(selected)

    logger.report_progress(
        source="hbmame",
        phase="deploying_dats",
        current=0,
        total=total_entries,
        message=f"Preparing to deploy {total_entries} HBMAME DAT entries...",
    )

    logger.log("")
    logger.log("Deploying HBMAME DATs to the configured destination...")
    logger.log(f"Destination root: {hbmame_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for HBMAME deployment.")
        clear_folder_contents(hbmame_root, logger)
    else:
        logger.log("Safety cleanup disabled for HBMAME deployment.")
        logger.log("Existing files in the HBMAME DatRoot folder will not be removed.")

    for index, (name, selection) in enumerate(selected.items(), start=1):
        zip_path = archive_paths[name]

        deploy_name = selection.get("matched_name", name)

        logger.report_progress(
            source="hbmame",
            phase="deploying_dats",
            current=index - 1,
            total=total_entries,
            item=deploy_name,
            message=(
                f"Extracting DAT entry {index}/{total_entries}: "
                f"{deploy_name}"
            ),
        )

        if is_hbmame_update_category(selection["category"]):
            destination_folder = hbmame_root / deploy_name
        else:
            destination_folder = hbmame_root / selection["destination"]

        logger.log("")
        logger.log(f"Deploying HBMAME DAT entry: {deploy_name}")
        logger.log(f"  Destination folder: {destination_folder}")

        extracted_count = extract_zip_to_destination(
            zip_path=zip_path,
            destination_folder=destination_folder,
        )

        logger.log(f"  Extracted files: {extracted_count}")

        logger.report_progress(
            source="hbmame",
            phase="deploying_dats",
            current=index,
            total=total_entries,
            item=deploy_name,
            message=f"DAT entry deployed: {deploy_name}",
        )

    logger.report_progress(
        source="hbmame",
        phase="pruning_archives",
        message="Applying HBMAME archive retention policy...",
    )

    keep_versions = load_keep_versions(config_path)

    logger.log("")
    logger.log(
        f"Applying HBMAME archive retention policy "
        f"(keep_versions={keep_versions})"
    )

    prune_hbmame_archives(
        archive_root=archive_root,
        keep_versions=keep_versions,
        logger=logger,
    )

    return SourceResult(
        source_name="hbmame",
        source_label="HBMAME",
        outcome=RESULT_COMPLETED,
        message="HBMAME completed successfully.",
    )
