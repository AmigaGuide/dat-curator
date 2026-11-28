import json
import shutil
import urllib.request
import zipfile
import re
import os
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .utils import safe_folder_name, unquote_yaml_value
from .yaml_utils import load_yaml, remove_metadata_keys
from .result import RESULT_COMPLETED, SourceResult


class NonMameDeploymentError(Exception):
    pass


class NonMameDownloadError(NonMameDeploymentError):
    """A NonMAME archive could not be downloaded."""


class NonMameArchiveError(NonMameDeploymentError):
    """A downloaded NonMAME archive failed validation."""


def normalise_nonmame_entry_name(name):
    """Return a stable identity for known rolling NonMAME DAT entries."""

    # FBNeo 1.0.0.3 is a rolling development build. Pleasuredome
    # includes both a release date and Git revision in the DAT name.
    #
    # Example:
    #   FBNeo 1.0.0.3 260723 GIT7a28a7d debug ROMs (split)
    # becomes:
    #   FBNeo 1.0.0.3 debug ROMs (split)
    match = re.match(
        r"^(FBNeo 1\.0\.0\.3)\s+\d{6}\s+GIT[0-9A-Fa-f]+\s+(.+)$",
        name,
    )

    if match:
        return f"{match.group(1)} {match.group(2)}"

    # Fruit Machines is identified by a dated snapshot.
    #
    # Example:
    #   Fruit Machines (20251022)
    # becomes:
    #   Fruit Machines
    match = re.match(
        r"^(Fruit Machines)\s+\(\d{8}\)$",
        name,
    )

    if match:
        return match.group(1)

    # Future Pinball and Visual Pinball are rolling dated snapshots.
    # Pleasuredome currently includes an additional closing parenthesis
    # in the displayed DAT names, so accept either one or two here.
    #
    # Examples:
    #   Future Pinball (2026-07-15)
    #   Future Pinball (2026-07-15))
    # become:
    #   Future Pinball
    match = re.match(
        r"^(Future Pinball|Visual Pinball)\s+\(\d{4}-\d{2}-\d{2}\)\)?$",
        name,
    )

    if match:
        return match.group(1)

    # PinMAME 3.6.0 uses a rolling build number.
    #
    # Examples:
    #   PinMAME 3.6.0-929 ROMs (split)
    #   PinMAME 3.6.0-1227 ROMs (split)
    # become:
    #   PinMAME 3.6.0 ROMs (split)
    #
    # Other PinMAME versions, such as the historic 3.5 entry, are
    # deliberately left unchanged.
    match = re.match(
        r"^(PinMAME 3\.6\.0)-\d+\s+(.+)$",
        name,
    )

    if match:
        return f"{match.group(1)} {match.group(2)}"

    return name


def encode_url_path(url):
    parsed = urlparse(url)
    safe_path = quote(parsed.path)
    return parsed._replace(path=safe_path).geturl()


def github_raw_download_url(url):
    """Convert GitHub raw-file links to the direct content endpoint."""
    parsed = urlparse(url)

    if (
        parsed.scheme.lower() != "https"
        or parsed.netloc.lower() != "github.com"
    ):
        return url

    parts = parsed.path.split("/")

    if len(parts) < 6 or parts[3] != "raw":
        return url

    direct_path = "/" + "/".join(
        parts[1:3] + parts[4:]
    )

    return parsed._replace(
        netloc="raw.githubusercontent.com",
        path=direct_path,
    ).geturl()


def load_nonmame_config(config_path):
    datroot_parent = None
    nonmame_folder = None
    allow_datroot_cleanup = None
    keep_versions = None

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

            elif path_key == ("archive", "keep_versions"):
                keep_versions = int(value)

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

    if keep_versions is None:
        raise NonMameDeploymentError(
            "Unable to determine archive.keep_versions from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "nonmame_folder": nonmame_folder,
        "allow_datroot_cleanup": allow_datroot_cleanup,
        "keep_versions": keep_versions,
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
    """Parse selected NonMAME download mappings."""
    config = load_yaml(nonmame_yaml)

    download_section = config.get("download", {})

    if not isinstance(download_section, dict):
        return {}

    return remove_metadata_keys(download_section)


def flatten_download_mappings(grouped):
    """Preserve selections using category and DAT name together."""
    selected = {}

    for category, entries in grouped.items():
        for name, destination in entries.items():
            selected[(category, name)] = {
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
        category = entry["category"]
        stable_name = normalise_nonmame_entry_name(entry["name"])

        key = (category, stable_name)
        entries[key] = entry

    return entries


def download_zip(url, destination):
    """Download and validate a ZIP before publishing it to the archive."""
    encoded_url = encode_url_path(github_raw_download_url(url))

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    destination.parent.mkdir(parents=True, exist_ok=True)

    temporary = None

    try:
        # Download to the destination filesystem so the final
        # replacement can be performed atomically.
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=".nonmame-download-",
            suffix=".tmp",
            dir=destination.parent,
            delete=False,
        ) as target:
            temporary = Path(target.name)

            with urllib.request.urlopen(request, timeout=300) as response:
                shutil.copyfileobj(response, target)

        # Reject incomplete, corrupt or empty ZIP archives.
        with zipfile.ZipFile(temporary, "r") as archive:
            if not any(
                not member.is_dir()
                for member in archive.infolist()
            ):
                raise zipfile.BadZipFile(
                    "Downloaded NonMAME ZIP contains no files."
                )

            damaged_member = archive.testzip()

            if damaged_member is not None:
                raise zipfile.BadZipFile(
                    f"Damaged NonMAME ZIP member: {damaged_member}"
                )

        # Only a validated archive receives its permanent filename.
        os.replace(temporary, destination)
        temporary = None

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def archive_folder_for_entry(archive_root, category, name):
    return (
        archive_root
        / safe_folder_name(category)
        / safe_folder_name(name)
    )


def prune_nonmame_archive_folder(archive_folder, keep_versions, logger):
    """Prune old NonMAME ZIP versions from one stable archive folder."""
    if keep_versions == -1:
        return

    zip_files = sorted(
        (
            item
            for item in archive_folder.iterdir()
            if item.is_file() and item.suffix.lower() == ".zip"
        ),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )

    old_files = zip_files[keep_versions:]

    for old_file in old_files:
        old_file.unlink()
        logger.log(f"  Removed old archive: {old_file.name}")


def obtain_selected_nonmame_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected NonMAME DAT ZIP archives...")

    total_entries = len(selected)

    if total_entries:
        logger.report_progress(
            source="nonmame",
            phase="obtaining_archives",
            current=0,
            total=total_entries,
            message=f"Preparing {total_entries} selected NonMAME archives...",
        )

    for index, ((category, name), selection) in enumerate(
        selected.items(), start=1
    ):
        logger.report_progress(
            source="nonmame",
            phase="obtaining_archives",
            current=index - 1,
            total=total_entries,
            item=f"{category} / {name}",
            message=(
                f"Checking archive {index}/{total_entries}: "
                f"{category} / {name}"
            ),
        )
        stable_name = normalise_nonmame_entry_name(name)
        entry = entries_by_name.get((category, stable_name))

        logger.log("")
        logger.log(f"Checking NonMAME DAT entry: {category} / {name}")

        if entry is None:
            raise NonMameDeploymentError(
                f"Selected NonMAME entry not found in inventory: {category} / {name}"
            )

        if entry["name"] != name:
            logger.log(f"  Current upstream entry: {entry['name']}")

        url = entry.get("url")
        if not url:
            raise NonMameDeploymentError(
                f"Selected NonMAME entry has no download URL: {category} / {name}"
            )

        archive_folder = archive_folder_for_entry(
            archive_root=archive_root,
            category=category,
            name=stable_name,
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

            except zipfile.BadZipFile as error:
                logger.log(f"  Status: invalid archive - {error}")

                raise NonMameArchiveError(
                    f"NonMAME ZIP validation failed for "
                    f"{category} / {name}. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            except OSError as error:
                logger.log(f"  Status: download failed - {error}")

                raise NonMameDownloadError(
                    f"NonMAME ZIP download failed for "
                    f"{category} / {name}: {error}. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[(category, name)] = destination

        logger.report_progress(
            source="nonmame",
            phase="obtaining_archives",
            current=index,
            total=total_entries,
            item=f"{category} / {name}",
            message=f"Archive ready: {category} / {name}",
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
        return SourceResult(
            source_name="nonmame",
            source_label="NonMAME",
            outcome=RESULT_COMPLETED,
            message="No NonMAME DAT entries selected for processing.",
        )

    inventory = load_nonmame_inventory(inventory_json)
    entries_by_name = inventory_entries_by_name(inventory)

    logger.report_progress(
        source="nonmame",
        phase="preparing_archives",
        message="Preparing selected NonMAME archive acquisition...",
    )

    archive_paths = obtain_selected_nonmame_archives(
        selected=selected,
        entries_by_name=entries_by_name,
        archive_root=archive_root,
        logger=logger,
    )

    total_entries = len(selected)

    logger.report_progress(
        source="nonmame",
        phase="pruning_archives",
        current=0,
        total=total_entries,
        message=f"Preparing archive retention for {total_entries} NonMAME collections...",
    )

    logger.log("")
    logger.log(
        "Applying NonMAME archive retention policy "
        f"(keep_versions={config['keep_versions']})"
    )

    for index, ((category, name), selection) in enumerate(
        selected.items(), start=1
    ):
        stable_name = normalise_nonmame_entry_name(name)

        logger.report_progress(
            source="nonmame",
            phase="pruning_archives",
            current=index - 1,
            total=total_entries,
            item=f"{category} / {name}",
            message=f"Checking archive retention {index}/{total_entries}: {category} / {name}",
        )

        archive_folder = archive_folder_for_entry(
            archive_root=archive_root,
            category=category,
            name=stable_name,
        )

        prune_nonmame_archive_folder(
            archive_folder=archive_folder,
            keep_versions=config["keep_versions"],
            logger=logger,
        )

        logger.report_progress(
            source="nonmame",
            phase="pruning_archives",
            current=index,
            total=total_entries,
            item=f"{category} / {name}",
            message=f"Archive retention checked: {category} / {name}",
        )

    logger.report_progress(
        source="nonmame",
        phase="deploying_dats",
        current=0,
        total=total_entries,
        message=f"Preparing to deploy {total_entries} NonMAME DAT entries...",
    )

    logger.log("")
    logger.log("Deploying NonMAME DATs to the configured destination...")
    logger.log(f"Destination root: {nonmame_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for NonMAME deployment.")
        clear_folder_contents(nonmame_root, logger)
    else:
        logger.log("Safety cleanup disabled for NonMAME deployment.")
        logger.log("Existing files in the NonMAME DatRoot folder will not be removed.")

    for index, ((category, name), selection) in enumerate(
        selected.items(), start=1
    ):
        zip_path = archive_paths[(category, name)]

        logger.report_progress(
            source="nonmame",
            phase="deploying_dats",
            current=index - 1,
            total=total_entries,
            item=f"{category} / {name}",
            message=f"Extracting DAT entry {index}/{total_entries}: {category} / {name}",
        )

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

        logger.report_progress(
            source="nonmame",
            phase="deploying_dats",
            current=index,
            total=total_entries,
            item=f"{category} / {name}",
            message=f"DAT entry deployed: {category} / {name}",
        )

    return SourceResult(
        source_name="nonmame",
        source_label="NonMAME",
        outcome=RESULT_COMPLETED,
        message="NonMAME completed successfully.",
    )
