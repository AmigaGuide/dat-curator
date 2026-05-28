import json
import re
import shutil
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from .utils import safe_folder_name, unquote_yaml_value


class HBMameDeploymentError(Exception):
    pass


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


def parse_hbmame_download_mappings(hbmame_yaml):
    result = {}
    in_download = False
    current_category = None
    current_subsection = None

    with hbmame_yaml.open("r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.rstrip("\n")

            if not line.strip() or line.lstrip().startswith("#"):
                continue

            stripped = line.strip()

            if not line.startswith(" ") and stripped.endswith(":"):
                in_download = stripped[:-1] == "download"
                current_category = None
                current_subsection = None
                continue

            if not in_download:
                continue

            if (
                line.startswith("  ")
                and not line.startswith("    ")
                and stripped.endswith(":")
            ):
                current_category = unquote_yaml_value(stripped[:-1])
                current_subsection = None
                result.setdefault(current_category, {})
                continue

            if (
                line.startswith("    ")
                and not line.startswith("      ")
                and stripped.endswith(":")
            ):
                current_subsection = unquote_yaml_value(stripped[:-1])
                result.setdefault(current_category, {}).setdefault(
                    current_subsection,
                    {},
                )
                continue

            if ":" in stripped:
                name, destination = stripped.split(":", 1)
                name = unquote_yaml_value(name)
                destination = unquote_yaml_value(destination)

                if current_category is None:
                    continue

                result.setdefault(current_category, {}).setdefault(
                    current_subsection,
                    {},
                )[name] = destination

    return result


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
        headers={"User-Agent": "dat-curator/0.1"},
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        destination.write_bytes(response.read())


def obtain_selected_hbmame_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected HBMAME DAT ZIP archives...")

    for name in selected:
        entry = entries_by_name.get(name)

        logger.log("")
        logger.log(f"Checking HBMAME DAT entry: {name}")

        if entry is None:
            raise HBMameDeploymentError(
                f"Selected HBMAME entry not found in inventory: {name}"
            )

        url = entry.get("url")
        if not url:
            raise HBMameDeploymentError(
                f"Selected HBMAME entry has no download URL: {name}"
            )

        archive_identity = entry.get("parent_name") or name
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
        return

    inventory = load_hbmame_inventory(inventory_json)
    entries_by_name = inventory_entries_by_name(inventory)

    archive_paths = obtain_selected_hbmame_archives(
        selected=selected,
        entries_by_name=entries_by_name,
        archive_root=archive_root,
        logger=logger,
    )

    logger.log("")
    logger.log("Deploying HBMAME DATs to RomVault...")
    logger.log(f"Destination root: {hbmame_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for HBMAME deployment.")
        clear_folder_contents(hbmame_root, logger)
    else:
        logger.log("Safety cleanup disabled for HBMAME deployment.")
        logger.log("Existing files in the HBMAME DatRoot folder will not be removed.")

    for name, selection in selected.items():
        zip_path = archive_paths[name]
        destination_folder = hbmame_root / selection["destination"]

        logger.log("")
        logger.log(f"Deploying HBMAME DAT entry: {name}")
        logger.log(f"  Destination folder: {destination_folder}")

        extracted_count = extract_zip_to_destination(
            zip_path=zip_path,
            destination_folder=destination_folder,
        )

        logger.log(f"  Extracted files: {extracted_count}")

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
