import json
import shutil
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .utils import safe_folder_name, unquote_yaml_value
from .yaml_utils import load_yaml, remove_metadata_keys
from .result import RESULT_COMPLETED, SourceResult


class MameRefDeploymentError(Exception):
    pass


def encode_url_path(url):
    parsed = urlparse(url)
    safe_path = quote(parsed.path)
    return parsed._replace(path=safe_path).geturl()


def load_mameref_config(config_path):
    datroot_parent = None
    mameref_folder = None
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

            elif path_key == ("sources", "mameref", "romset_folder"):
                mameref_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

    if datroot_parent is None:
        raise MameRefDeploymentError(
            "Unable to determine romvault.datroot_parent from config.yaml"
        )

    if mameref_folder is None:
        raise MameRefDeploymentError(
            "Unable to determine sources.mameref.romset_folder from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise MameRefDeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "mameref_folder": mameref_folder,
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


def parse_mameref_download_mappings(mameref_yaml):
    """Parse selected MAME Reference Set download mappings."""
    config = load_yaml(mameref_yaml)

    download_section = config.get("download", {})

    if not isinstance(download_section, dict):
        return {}

    return remove_metadata_keys(download_section)


def flatten_download_mappings(grouped):
    selected = {}

    for category, entries in grouped.items():
        for name, destination in entries.items():
            selected[name] = {
                "category": category,
                "destination": destination,
            }

    return selected


def load_mameref_inventory(inventory_json):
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


def archive_folder_for_entry(archive_root, category, name):
    return archive_root / safe_folder_name(category) / safe_folder_name(name)


def obtain_selected_mameref_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected MAME Reference Set ZIP archives...")

    total_entries = len(selected)

    if total_entries:
        logger.report_progress(
            source="mameref",
            phase="obtaining_archives",
            current=0,
            total=total_entries,
            message=(
                f"Preparing {total_entries} selected "
                "MAME Reference Set archives..."
            ),
        )

    for index, (name, selection) in enumerate(
        selected.items(), start=1
    ):
        logger.report_progress(
            source="mameref",
            phase="obtaining_archives",
            current=index - 1,
            total=total_entries,
            item=name,
            message=(
                f"Checking archive {index}/{total_entries}: {name}"
            ),
        )
        entry = entries_by_name.get(name)

        logger.log("")
        logger.log(f"Checking MAME Reference Set DAT entry: {name}")

        if entry is None:
            raise MameRefDeploymentError(
                f"Selected MAME Reference Set entry not found in inventory: {name}"
            )

        url = entry.get("url")
        if not url:
            raise MameRefDeploymentError(
                f"Selected MAME Reference Set entry has no download URL: {name}"
            )

        archive_folder = archive_folder_for_entry(
            archive_root,
            selection["category"],
            name,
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
                raise MameRefDeploymentError(
                    "MAME Reference Set ZIP download failed. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[name] = destination

        logger.report_progress(
            source="mameref",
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


def deploy_selected_mameref_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    mameref_yaml = sources_dir / "mameref.yaml"
    inventory_json = state_dir / "mameref_inventory.json"
    archive_root = project_root / "data" / "archive" / "mameref"

    config = load_mameref_config(config_path)

    mameref_root = Path(config["datroot_parent"]) / config["mameref_folder"]

    grouped_downloads = parse_mameref_download_mappings(mameref_yaml)
    selected = flatten_download_mappings(grouped_downloads)

    if not selected:
        logger.log("No MAME Reference Set DAT entries selected for download.")
        logger.log("Edit config/sources/mameref.yaml and move entries into download.")
        return SourceResult(
            source_name="mameref",
            source_label="MAME Reference Sets",
            outcome=RESULT_COMPLETED,
            message="No MAME Reference Set DAT entries selected for processing.",
        )

    inventory = load_mameref_inventory(inventory_json)
    entries_by_name = inventory_entries_by_name(inventory)

    logger.report_progress(
        source="mameref",
        phase="preparing_archives",
        message="Preparing MAME Reference Set archive acquisition...",
    )

    archive_paths = obtain_selected_mameref_archives(
        selected=selected,
        entries_by_name=entries_by_name,
        archive_root=archive_root,
        logger=logger,
    )

    total_entries = len(selected)

    logger.report_progress(
        source="mameref",
        phase="deploying_dats",
        current=0,
        total=total_entries,
        message=(
            f"Preparing to deploy {total_entries} "
            "MAME Reference Set DAT entries..."
        ),
    )

    logger.log("")
    logger.log("Deploying MAME Reference Sets to the configured destination...")
    logger.log(f"Destination root: {mameref_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for MAME Reference Sets deployment.")
        clear_folder_contents(mameref_root, logger)
    else:
        logger.log("Safety cleanup disabled for MAME Reference Sets deployment.")
        logger.log(
            "Existing files in the MAME Reference Sets DatRoot folder "
            "will not be removed."
        )

    for index, (name, selection) in enumerate(
        selected.items(), start=1
    ):
        zip_path = archive_paths[name]
        destination_folder = mameref_root / selection["destination"]

        logger.report_progress(
            source="mameref",
            phase="deploying_dats",
            current=index - 1,
            total=total_entries,
            item=name,
            message=(
                f"Extracting DAT entry {index}/{total_entries}: {name}"
            ),
        )

        logger.log("")
        logger.log(f"Deploying MAME Reference Set DAT entry: {name}")
        logger.log(f"  Destination folder: {destination_folder}")

        extracted_count = extract_zip_to_destination(
            zip_path=zip_path,
            destination_folder=destination_folder,
        )

        logger.log(f"  Extracted files: {extracted_count}")

        logger.report_progress(
            source="mameref",
            phase="deploying_dats",
            current=index,
            total=total_entries,
            item=name,
            message=f"DAT entry deployed: {name}",
        )

    return SourceResult(
        source_name="mameref",
        source_label="MAME Reference Sets",
        outcome=RESULT_COMPLETED,
        message="MAME Reference Sets completed successfully.",
    )
