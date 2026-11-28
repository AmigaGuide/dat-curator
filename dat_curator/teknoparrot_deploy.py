import json
import re
import shutil
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .utils import unquote_yaml_value
from .yaml_utils import load_yaml, remove_metadata_keys


class TeknoParrotDeploymentError(Exception):
    pass


def teknoparrot_assets_by_type(assets, asset_type):
    return {
        name: asset
        for name, asset in assets.items()
        if asset.get("type") == asset_type
    }


def parse_teknoparrot_download_mappings(teknoparrot_yaml):
    config = load_yaml(teknoparrot_yaml)
    download_section = config.get("download", {})

    if not isinstance(download_section, dict):
        return []

    download_section = remove_metadata_keys(download_section)
    return download_section.get("TeknoParrot", []) or []


def encode_url_path(url):
    parsed = urlparse(url)
    safe_path = quote(parsed.path)
    return parsed._replace(path=safe_path).geturl()


def extract_release_version(asset_name):
    """Extract the release date and optional revision for archiving."""
    match = re.search(
        r"(\d{4}-\d{2}-\d{2})_RomVault(?:\.Rev\.(\d+))?\.zip$",
        asset_name,
        re.IGNORECASE,
    )

    if not match:
        return "unknown"

    release_date, revision = match.groups()

    if revision is not None:
        return f"{release_date}_Rev.{int(revision)}"

    return release_date


def load_keep_versions(config_path):
    with config_path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            stripped = raw_line.strip()

            if stripped.startswith("keep_versions:"):
                _, value = stripped.split(":", 1)
                return int(value.strip())

    return 1


def load_teknoparrot_config(config_path):
    datroot_parent = None
    tosort_folder = None
    teknoparrot_folder = None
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

            elif path_key == ("romvault", "tosort"):
                tosort_folder = value

            elif path_key == ("sources", "teknoparrot", "romset_folder"):
                teknoparrot_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

    if datroot_parent is None:
        raise TeknoParrotDeploymentError(
            "Unable to determine romvault.datroot_parent from config.yaml"
        )

    if tosort_folder is None:
        raise TeknoParrotDeploymentError(
            "Unable to determine romvault.tosort from config.yaml"
        )

    if teknoparrot_folder is None:
        raise TeknoParrotDeploymentError(
            "Unable to determine sources.teknoparrot.romset_folder from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise TeknoParrotDeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "tosort_folder": tosort_folder,
        "teknoparrot_folder": teknoparrot_folder,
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


def load_teknoparrot_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def assets_by_name(inventory):
    return {
        asset["name"]: asset
        for asset in inventory.get("assets", [])
    }


def format_size(size_bytes):
    if size_bytes is None:
        return "unknown size"

    size = float(size_bytes)

    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            if unit == "bytes":
                return f"{int(size)} {unit}"

            return f"{size:.1f} {unit}"

        size /= 1024

    return f"{size:.1f} GB"


def download_zip(url, destination, logger=None):
    """Download a TeknoParrot ZIP with structured byte progress."""
    encoded_url = encode_url_path(url)

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    temp_destination = destination.with_suffix(
        destination.suffix + ".part"
    )

    if temp_destination.exists():
        temp_destination.unlink()

    with urllib.request.urlopen(request, timeout=300) as response:
        total_size_header = response.headers.get("Content-Length")
        total_size = (
            int(total_size_header)
            if total_size_header
            else None
        )

        if total_size is not None and total_size <= 0:
            total_size = None

        downloaded = 0
        next_log_threshold = 25 * 1024 * 1024
        chunk_size = 1024 * 1024
        last_reported_percent = 0

        if logger:
            logger.log(
                f"  Download size: {format_size(total_size)}"
            )

            logger.report_progress(
                source="teknoparrot",
                phase="downloading_archive",
                current=0 if total_size else None,
                total=total_size,
                item=destination.name,
                message=(
                    f"Downloading {destination.name} "
                    f"({format_size(total_size)})..."
                ),
            )

        with temp_destination.open("wb") as output:
            while True:
                chunk = response.read(chunk_size)

                if not chunk:
                    break

                output.write(chunk)
                downloaded += len(chunk)

                # Report approximately every 5% for known-size
                # downloads. Reserve 100% for successful completion.
                if logger and total_size:
                    percent = min(
                        99,
                        (downloaded * 100) // total_size,
                    )

                    if percent >= last_reported_percent + 5:
                        logger.report_progress(
                            source="teknoparrot",
                            phase="downloading_archive",
                            current=min(
                                downloaded,
                                total_size - 1,
                            ),
                            total=total_size,
                            item=destination.name,
                            message=(
                                f"Downloading {destination.name}: "
                                f"{format_size(downloaded)} / "
                                f"{format_size(total_size)}"
                            ),
                        )

                        last_reported_percent = percent

                if logger and downloaded >= next_log_threshold:
                    if total_size:
                        percent = (downloaded / total_size) * 100
                        logger.log(
                            "  Downloaded: "
                            f"{format_size(downloaded)} / "
                            f"{format_size(total_size)} "
                            f"({percent:.1f}%)"
                        )
                    else:
                        logger.log(
                            f"  Downloaded: {format_size(downloaded)}"
                        )

                        logger.report_progress(
                            source="teknoparrot",
                            phase="downloading_archive",
                            item=destination.name,
                            message=(
                                f"Downloading {destination.name}: "
                                f"{format_size(downloaded)} received; "
                                "total size unknown."
                            ),
                        )

                    next_log_threshold += 25 * 1024 * 1024

    # Preserve the existing temporary-file deployment behaviour.
    temp_destination.replace(destination)

    if logger:
        logger.log(
            f"  Download complete: {format_size(downloaded)}"
        )

        logger.report_progress(
            source="teknoparrot",
            phase="download_complete",
            current=total_size if total_size else None,
            total=total_size,
            item=destination.name,
            message=(
                f"Downloaded {destination.name}: "
                f"{format_size(downloaded)}."
            ),
        )


def obtain_selected_teknoparrot_archives(selected, assets, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected TeknoParrot ZIP archives...")

    for name in selected:
        asset = assets.get(name)

        logger.log("")
        logger.log(f"Checking TeknoParrot asset: {name}")

        if asset is None:
            raise TeknoParrotDeploymentError(
                f"Selected TeknoParrot asset not found in inventory: {name}"
            )

        url = asset.get("url")
        if not url:
            raise TeknoParrotDeploymentError(
                f"Selected TeknoParrot asset has no download URL: {name}"
            )

        release_version = extract_release_version(name)
        logger.log(f"  Archive version: {release_version}")

        archive_folder = archive_root / release_version
        archive_folder.mkdir(parents=True, exist_ok=True)

        filename = Path(unquote(urlparse(url).path)).name
        if not filename.lower().endswith(".zip"):
            filename = name

        destination = archive_folder / filename

        if destination.exists():
            logger.log(f"  Status: skipped - already archived: {destination.name}")
        else:
            logger.log(f"  Status: downloading: {url}")

            try:
                download_zip(url, destination, logger)
            except OSError as error:
                logger.log(f"  Status: failed - {error}")
                raise TeknoParrotDeploymentError(
                    "TeknoParrot ZIP download failed. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[name] = destination

    return archive_paths


def extract_teknoparrot_zip(
    zip_path,
    datroot_folder,
    tosort_folder,
    selected_folders,
    logger,
):
    datroot_folder.mkdir(parents=True, exist_ok=True)
    tosort_folder.mkdir(parents=True, exist_ok=True)

    dat_count = 0
    txt_count = 0
    other_count = 0

    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue

            source_path = Path(member.filename)
            filename = source_path.name
            suffix = source_path.suffix.casefold()
            parts = source_path.parts

            if not parts:
                continue

            top_level_folder = parts[0]

            if top_level_folder not in selected_folders:
                continue


            if suffix == ".dat":
                archive.extract(member, datroot_folder)
                dat_count += 1

            elif suffix == ".txt":
                target = tosort_folder / filename

                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)

                txt_count += 1

            else:
                other_count += 1

    logger.log(f"  DAT files extracted: {dat_count}")
    logger.log(f"  TXT files copied to ToSort: {txt_count}")

    if other_count:
        logger.log(f"  Other files skipped: {other_count}")


def teknoparrot_archive_sort_key(folder):
    """Sort archive folders by release date and numeric revision."""
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2})(?:_Rev\.(\d+))?",
        folder.name,
        re.IGNORECASE,
    )

    if not match:
        return (False, "", 0)

    release_date, revision = match.groups()

    return (True, release_date, int(revision or 0))


def prune_teknoparrot_archives(archive_root, keep_versions, logger):
    if not archive_root.exists():
        logger.log("TeknoParrot archive pruning: archive folder does not exist")
        return

    version_folders = [
        folder for folder in archive_root.iterdir()
        if folder.is_dir()
    ]

    version_folders.sort(
        key=teknoparrot_archive_sort_key,
        reverse=True,
    )

    removed_any = False

    for folder in version_folders[keep_versions:]:
        shutil.rmtree(folder)
        logger.log(f"TeknoParrot archive pruning: removed {folder}")
        removed_any = True

    if not removed_any:
        logger.log("TeknoParrot archive pruning: nothing to remove")


def deploy_selected_teknoparrot_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    inventory_json = state_dir / "teknoparrot_inventory.json"
    archive_root = project_root / "data" / "archive" / "teknoparrot"

    config = load_teknoparrot_config(config_path)

    datroot_folder = (
        Path(config["datroot_parent"])
        / config["teknoparrot_folder"]
    )

    tosort_folder = Path(config["tosort_folder"]) / config["teknoparrot_folder"]

    inventory = load_teknoparrot_inventory(inventory_json)
    assets = assets_by_name(inventory)

    teknoparrot_yaml = sources_dir / "teknoparrot.yaml"
    selected_folders = parse_teknoparrot_download_mappings(teknoparrot_yaml)

    selected = {
        asset_name: "."
        for asset_name, asset in assets.items()
        if asset.get("type") == "dat"
    }

    if not selected_folders:
        logger.log("No TeknoParrot folders selected for deployment.")
        logger.log(
            "Edit config/sources/teknoparrot.yaml and move entries into download."
        )
        return

    logger.report_progress(
        source="teknoparrot",
        phase="obtaining_archives",
        message="Obtaining selected TeknoParrot collection archives...",
    )

    archive_paths = obtain_selected_teknoparrot_archives(
        selected=selected,
        assets=assets,
        archive_root=archive_root,
        logger=logger,
    )

    extras = teknoparrot_assets_by_type(assets, "pcsx2x6_extras")

    extras_archive_paths = {}

    if selected_folders and extras:
        logger.report_progress(
            source="teknoparrot",
            phase="obtaining_extras",
            message="Obtaining PCSX2x6 extras archives...",
        )

        extras_archive_paths = obtain_selected_teknoparrot_archives(
            selected={name: "." for name in extras},
            assets=assets,
            archive_root=archive_root,
            logger=logger,
        )

    logger.report_progress(
        source="teknoparrot",
        phase="deploying_dats",
        message="Extracting and deploying selected TeknoParrot DATs...",
    )
    logger.log("")
    logger.log("Deploying TeknoParrot DATs to the configured destination...")
    logger.log(f"Destination root: {datroot_folder}")
    logger.log(f"ToSort folder: {tosort_folder}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for TeknoParrot deployment.")
        clear_folder_contents(datroot_folder, logger)
    else:
        logger.log("Safety cleanup disabled for TeknoParrot deployment.")
        logger.log(
            "Existing files in the TeknoParrot DatRoot folder will not be removed."
        )

    for name, destination in selected.items():
        zip_path = archive_paths[name]

        if destination in ("", "."):
            destination_folder = datroot_folder
        else:
            destination_folder = datroot_folder / destination

        logger.log("")
        logger.log(f"Deploying TeknoParrot asset: {name}")
        logger.log(f"  Destination folder: {destination_folder}")

        extract_teknoparrot_zip(
            zip_path=zip_path,
            datroot_folder=destination_folder,
            tosort_folder=tosort_folder,
            selected_folders=selected_folders,
            logger=logger,
        )

    if extras_archive_paths:
        logger.report_progress(
            source="teknoparrot",
            phase="copying_extras",
            message="Copying PCSX2x6 extras archives to ToSort...",
        )

        logger.log("")
        logger.log("Copying TeknoParrot PCSX2x6 extras to ToSort...")

        tosort_folder.mkdir(parents=True, exist_ok=True)

        for name, zip_path in extras_archive_paths.items():
            destination = tosort_folder / zip_path.name
            shutil.copy2(zip_path, destination)

            logger.log(f"  Extras ZIP copied to ToSort: {destination}")

    logger.report_progress(
        source="teknoparrot",
        phase="pruning_archives",
        message="Applying TeknoParrot archive retention policy...",
    )
    keep_versions = load_keep_versions(config_path)

    logger.log("")
    logger.log(
        f"Applying TeknoParrot archive retention policy "
        f"(keep_versions={keep_versions})"
    )

    prune_teknoparrot_archives(
        archive_root=archive_root,
        keep_versions=keep_versions,
        logger=logger,
    )
