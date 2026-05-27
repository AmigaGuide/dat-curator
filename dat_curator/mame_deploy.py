import json
import shutil
import urllib.request
import zipfile
import re
from pathlib import Path
from urllib.parse import quote, urlparse, unquote

from .utils import safe_folder_name, unquote_yaml_value


class MameDeploymentError(Exception):
    pass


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


def parse_mame_download_mappings(mame_yaml):
    result = {}
    in_download = False
    current_category = None
    current_subsection = None

    with mame_yaml.open("r", encoding="utf-8") as file:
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

            if line.startswith("  ") and not line.startswith("    ") and stripped.endswith(":"):
                current_category = unquote_yaml_value(stripped[:-1])
                current_subsection = None
                result.setdefault(current_category, {})
                continue

            if line.startswith("    ") and not line.startswith("      ") and stripped.endswith(":"):
                current_subsection = unquote_yaml_value(stripped[:-1])
                result.setdefault(current_category, {}).setdefault(current_subsection, {})
                continue

            if ":" in stripped:
                name, destination = stripped.split(":", 1)
                name = unquote_yaml_value(name)
                destination = unquote_yaml_value(destination)

                if current_category is None:
                    continue

                result.setdefault(current_category, {}).setdefault(
                    current_subsection, {}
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


def load_mame_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def inventory_entries_by_name(inventory):
    # This is a temporary hardcoded bridge.
    # Better later: store the expanded EXTRAs entries in mame_inventory.json too, so deployment doesn’t need
    # to know the filenames.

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
        headers={"User-Agent": "dat-curator/0.1"},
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


def obtain_selected_mame_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected MAME DAT ZIP archives...")

    for name in selected:
        entry = entries_by_name.get(name)

        logger.log("")
        logger.log(f"Checking MAME DAT entry: {name}")

        if entry is None:
            raise MameDeploymentError(f"Selected MAME entry not found in inventory: {name}")

        url = entry.get("url")
        if not url:
            raise MameDeploymentError(f"Selected MAME entry has no download URL: {name}")

        archive_identity = entry.get("parent_name") or name
        logger.log(f"  Archive identity: {archive_identity}")

        version = extract_mame_version(archive_identity)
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
                raise MameDeploymentError(
                    "MAME ZIP download failed. Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[name] = destination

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
    selected = flatten_download_mappings(grouped_downloads)

    if not selected:
        logger.log("No MAME DAT entries selected for download.")
        logger.log("Edit config/sources/mame.yaml and move entries into download.")
        return

    inventory = load_mame_inventory(inventory_json)
    entries_by_name = inventory_entries_by_name(inventory)

    archive_paths = obtain_selected_mame_archives(
        selected=selected,
        entries_by_name=entries_by_name,
        archive_root=archive_root,
        logger=logger,
    )

    logger.log("")
    logger.log("Deploying MAME DATs to RomVault...")
    logger.log(f"Destination root: {mame_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for MAME deployment.")
        clear_folder_contents(mame_root, logger)
    else:
        logger.log("Safety cleanup disabled for MAME deployment.")
        logger.log("Existing files in the MAME DatRoot folder will not be removed.")

    for name, selection in selected.items():
        zip_path = archive_paths[name]
        destination_folder = mame_root / selection["destination"]

        logger.log("")
        logger.log(f"Deploying MAME DAT entry: {name}")
        logger.log(f"  Destination folder: {destination_folder}")

        entry = entries_by_name[name]

        extracted_count = extract_zip_to_destination(
            zip_path=zip_path,
            destination_folder=destination_folder,
            inner_file=entry.get("inner_file"),
        )

        logger.log(f"  Extracted files: {extracted_count}")

    keep_versions = load_keep_versions(config_path)

    logger.log("")
    logger.log(f"Applying MAME archive retention policy (keep_versions={keep_versions})")

    prune_mame_archives(
        archive_root=archive_root,
        keep_versions=keep_versions,
        logger=logger,
    )