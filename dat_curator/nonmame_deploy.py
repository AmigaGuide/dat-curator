import json
import shutil
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from .utils import safe_folder_name, unquote_yaml_value


class NonMameDeploymentError(Exception):
    pass


def encode_url_path(url):
    parsed = urlparse(url)
    safe_path = quote(parsed.path)
    return parsed._replace(path=safe_path).geturl()


def load_nonmame_config(config_path):
    datroot_parent = None
    nonmame_folder = None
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

            elif path_key == ("sources", "nonmame", "romset_folder"):
                nonmame_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

    if datroot_parent is None:
        raise NonMameDeploymentError(
            "Unable to determine romvault.datroot_parent from config.yaml"
        )

    if nonmame_folder is None:
        raise NonMameDeploymentError(
            "Unable to determine sources.nonmame.romset_folder from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise NonMameDeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "nonmame_folder": nonmame_folder,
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


def parse_nonmame_download_mappings(nonmame_yaml):
    result = {}
    in_download = False
    current_category = None

    with nonmame_yaml.open("r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.rstrip("\n")

            if not line.strip() or line.lstrip().startswith("#"):
                continue

            stripped = line.strip()

            if not line.startswith(" ") and stripped.endswith(":"):
                in_download = stripped[:-1] == "download"
                current_category = None
                continue

            if not in_download:
                continue

            if (
                line.startswith("  ")
                and not line.startswith("    ")
                and stripped.endswith(":")
            ):
                current_category = unquote_yaml_value(stripped[:-1])
                result.setdefault(current_category, {})
                continue

            if ":" in stripped:
                name, destination = stripped.split(":", 1)
                name = unquote_yaml_value(name)
                destination = unquote_yaml_value(destination)

                if current_category is None:
                    continue

                result.setdefault(current_category, {})[name] = destination

    return result


def flatten_download_mappings(grouped):
    selected = {}

    for category, entries in grouped.items():
        for name, destination in entries.items():
            selected[name] = {
                "category": category,
                "destination": destination,
            }

    return selected


def load_nonmame_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def inventory_entries_by_name(inventory):
    entries = {}

    for entry in inventory.get("entries", []):
        key = (entry["category"], entry["name"])
        entries[key] = entry

    return entries


def download_zip(url, destination):
    encoded_url = encode_url_path(url)

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": "dat-curator/0.1"},
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        destination.write_bytes(response.read())


def archive_folder_for_entry(archive_root, category, name):
    return (
        archive_root
        / safe_folder_name(category)
        / safe_folder_name(name)
    )


def obtain_selected_nonmame_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected NonMAME DAT ZIP archives...")

    for name, selection in selected.items():
        category = selection["category"]
        entry = entries_by_name.get((category, name))

        logger.log("")
        logger.log(f"Checking NonMAME DAT entry: {category} / {name}")

        if entry is None:
            raise NonMameDeploymentError(
                f"Selected NonMAME entry not found in inventory: {category} / {name}"
            )

        url = entry.get("url")
        if not url:
            raise NonMameDeploymentError(
                f"Selected NonMAME entry has no download URL: {category} / {name}"
            )

        archive_folder = archive_folder_for_entry(
            archive_root=archive_root,
            category=category,
            name=name,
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
                raise NonMameDeploymentError(
                    "NonMAME ZIP download failed. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[(category, name)] = destination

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


def deploy_selected_nonmame_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    nonmame_yaml = sources_dir / "nonmame.yaml"
    inventory_json = state_dir / "nonmame_inventory.json"
    archive_root = project_root / "data" / "archive" / "nonmame"

    config = load_nonmame_config(config_path)

    nonmame_root = Path(config["datroot_parent"]) / config["nonmame_folder"]

    grouped_downloads = parse_nonmame_download_mappings(nonmame_yaml)
    selected = flatten_download_mappings(grouped_downloads)

    if not selected:
        logger.log("No NonMAME DAT entries selected for download.")
        logger.log("Edit config/sources/nonmame.yaml and move entries into download.")
        return

    inventory = load_nonmame_inventory(inventory_json)
    entries_by_name = inventory_entries_by_name(inventory)

    archive_paths = obtain_selected_nonmame_archives(
        selected=selected,
        entries_by_name=entries_by_name,
        archive_root=archive_root,
        logger=logger,
    )

    logger.log("")
    logger.log("Deploying NonMAME DATs to RomVault...")
    logger.log(f"Destination root: {nonmame_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for NonMAME deployment.")
        clear_folder_contents(nonmame_root, logger)
    else:
        logger.log("Safety cleanup disabled for NonMAME deployment.")
        logger.log("Existing files in the NonMAME DatRoot folder will not be removed.")

    for name, selection in selected.items():
        category = selection["category"]
        zip_path = archive_paths[(category, name)]

        destination_folder = (
            nonmame_root
            / safe_folder_name(category)
            / selection["destination"]
        )

        logger.log("")
        logger.log(f"Deploying NonMAME DAT entry: {category} / {name}")
        logger.log(f"  Destination folder: {destination_folder}")

        extracted_count = extract_zip_to_destination(
            zip_path=zip_path,
            destination_folder=destination_folder,
        )

        logger.log(f"  Extracted files: {extracted_count}")
