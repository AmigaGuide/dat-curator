import json
import shutil
import urllib.request
import zipfile
from pathlib import Path
from io import BytesIO
from urllib.parse import quote

from .yaml_utils import METADATA_KEYS, load_yaml, remove_metadata_keys
from .nointro_archive import (
    NointroArchiveError,
    acquire_supplemental,
    love_pack_archive_date,
    validate_archived_supplemental,
)


class NointroDeploymentError(Exception):
    pass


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


def load_nointro_config(path):

    datroot_parent = None
    nointro_folder = None
    allow_datroot_cleanup = None
    keep_versions = None
    check_supplemental_dats = False
    current_section = []

    with path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.rstrip("\n")

            if not line.strip() or line.lstrip().startswith("#"):
                continue

            indent = len(line) - len(line.lstrip(" "))
            stripped = line.strip()

            if stripped.endswith(":"):
                key = stripped[:-1]

                level = indent // 2

                current_section = current_section[:level]
                current_section.append(key)

                continue

            if ":" not in stripped:
                continue

            key, value = stripped.split(":", 1)
            key = key.strip()
            value = unquote_yaml_key(value.strip())

            path_key = tuple(current_section + [key])

            if path_key == ("romvault", "datroot_parent"):
                datroot_parent = value

            elif path_key == ("sources", "nointro", "romset_folder"):
                nointro_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

            elif path_key == ("archive", "keep_versions"):
                keep_versions = int(value)

            elif path_key == ("sources", "nointro", "check_supplemental_dats"):
                if value.casefold() not in ("true", "false"):
                    raise NointroDeploymentError(
                        "sources.nointro.check_supplemental_dats "
                        "must be true or false."
                    )

                check_supplemental_dats = value.casefold() == "true"

    if not datroot_parent:
        raise NointroDeploymentError(
            "Unable to determine romvault.DatRoot_parent from config.yaml"
        )

    if keep_versions is None:
        raise NointroDeploymentError(
            "Unable to determine archive.keep_versions from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise NointroDeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    if nointro_folder is None:
        raise NointroDeploymentError(
            "Unable to determine sources.nointro.romset_folder from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "nointro_folder": nointro_folder,
        "allow_datroot_cleanup": allow_datroot_cleanup,
        "keep_versions": keep_versions,
        "check_supplemental_dats": check_supplemental_dats,
    }


def encode_url_path(url):
    parts = url.split("/", 3)

    if len(parts) < 4:
        return url

    prefix = "/".join(parts[:3])
    path = parts[3]

    return f"{prefix}/{quote(path, safe='/:%?=&')}"


def deploy_datomatic_zip_payload(payload, entry, destination_folder, logger):
    with zipfile.ZipFile(BytesIO(payload), "r") as archive:
        dat_members = [
            member
            for member in archive.infolist()
            if not member.is_dir()
            and Path(member.filename).suffix.lower() in (".dat", ".xml")
        ]

        if len(dat_members) != 1:
            raise NointroDeploymentError(
                f"Expected one DAT/XML in downloaded ZIP for "
                f"{entry.get('system_name')}, found {len(dat_members)}."
            )

        member = dat_members[0]
        destination_path = destination_folder / Path(member.filename).name

        with archive.open(member) as source, destination_path.open("wb") as target:
            shutil.copyfileobj(source, target)

    logger.log(f"    DAT extracted from ZIP to: {destination_path}")


def load_json(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def normalise_name(value):
    return " ".join(value.casefold().split())


def parse_simple_nested_yaml(path, heading):
    """Parse a nested No-Intro YAML section."""
    config = load_yaml(path)

    section = config.get(heading, {})

    if not isinstance(section, dict):
        return {}

    return remove_metadata_keys(section)


def parse_destinations_yaml(path):
    result = {}
    current_section = None
    in_heading = False

    with path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.rstrip("\n")

            if not line.strip() or line.lstrip().startswith("#"):
                continue

            if not line.startswith(" ") and line.rstrip(":") == "destinations":
                in_heading = True
                continue

            if in_heading and not line.startswith(" "):
                break

            if not in_heading:
                continue

            stripped = line.strip()

            if line.startswith("  ") and not line.startswith("    "):
                if ":" not in stripped:
                    continue

                key, value = stripped.split(":", 1)
                section_key = unquote_yaml_key(key.strip())

                if section_key in METADATA_KEYS:
                    current_section = None
                    continue

                current_section = section_key

                value = value.strip()
                if value:
                    result[current_section] = unquote_yaml_key(value)
                else:
                    result[current_section] = {}

                continue

            if line.startswith("    ") and current_section:
                if ":" not in stripped:
                    continue

                key, value = stripped.split(":", 1)

                subcategory = unquote_yaml_key(key.strip())

                if subcategory in METADATA_KEYS:
                    continue

                destination = unquote_yaml_key(value.strip())
                result.setdefault(current_section, {})[subcategory] = destination

    return result


def unquote_yaml_key(value):
    value = value.strip()

    if value == "[]":
        return value

    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
        value = value.replace('\\"', '"').replace("\\\\", "\\")

    return value


def flatten_download_selections(downloads):
    selections = []

    for section, value in downloads.items():
        if isinstance(value, dict):
            for subcategory, names in value.items():
                for name in names:
                    selections.append(
                        {
                            "section": section,
                            "subcategory": subcategory,
                            "system_name": name,
                        }
                    )
        else:
            for name in value:
                selections.append(
                    {
                        "section": section,
                        "subcategory": None,
                        "system_name": name,
                    }
                )

    return selections


def inventory_key(entry):
    return (
        normalise_name(entry.get("section") or ""),
        normalise_name(entry.get("subcategory") or ""),
        normalise_name(entry.get("system_name") or ""),
    )


def selection_key(selection):
    return (
        normalise_name(selection.get("section") or ""),
        normalise_name(selection.get("subcategory") or ""),
        normalise_name(selection.get("system_name") or ""),
    )


def destination_for_entry(entry, destinations):
    section = entry.get("section")
    subcategory = entry.get("subcategory")

    value = destinations.get(section)

    if isinstance(value, dict):
        destination = value.get(subcategory)
    else:
        destination = value

    if not destination:
        destination = subcategory or section

    return Path(destination)


def filename_for_entry(entry):
    display_name = entry.get("display_name") or entry.get("system_name")

    if display_name.lower().endswith(".dat"):
        return display_name

    return f"{display_name}.dat"


def latest_love_pack_from_inventory(entries, project_root):
    """Find the Love Pack referenced by the current inventory."""
    love_pack_names = {
        entry.get("love_pack")
        for entry in entries
        if entry.get("source") == "love_pack" and entry.get("love_pack")
    }

    if not love_pack_names:
        return None

    incoming_dir = project_root / "data" / "incoming" / "nointro"
    archive_root = (
        project_root / "data" / "archive" / "nointro" / "love-packs"
    )

    candidates = []

    for name in love_pack_names:
        # Existing location, retained for backward compatibility.
        incoming_path = incoming_dir / name

        if incoming_path.is_file():
            candidates.append(incoming_path)

        # New permanent archive location.
        try:
            version = love_pack_archive_date(Path(name))
        except NointroArchiveError:
            continue

        archived_path = archive_root / version / name

        if archived_path.is_file():
            candidates.append(archived_path)

    if not candidates:
        return None

    candidates.sort(
        key=lambda path: (
            love_pack_archive_date(path),
            path.name.casefold(),
        ),
        reverse=True,
    )

    return candidates[0]


def deploy_love_pack_entry(entry, love_pack_path, destination_folder, logger):
    zip_member = entry.get("zip_member")

    if not zip_member:
        raise NointroDeploymentError(
            f"Missing ZIP member for Love Pack entry: {entry.get('system_name')}"
        )

    destination_folder.mkdir(parents=True, exist_ok=True)
    destination_path = destination_folder / Path(zip_member).name

    with zipfile.ZipFile(love_pack_path, "r") as archive:
        with archive.open(zip_member) as source, destination_path.open("wb") as target:
            shutil.copyfileobj(source, target)

    logger.log(f"    DAT deployed to: {destination_path}")


def deploy_archived_supplemental(
    archive_path: Path,
    entry: dict,
    destination_folder: Path,
    logger,
) -> Path:
    """Deploy a supplemental DAT from its local archive.

    No network requests are performed.
    """
    # Validate before modifying the destination folder.
    validate_archived_supplemental(archive_path)

    if archive_path.suffix.casefold() == ".zip":
        with zipfile.ZipFile(archive_path, "r") as archive:
            dat_members = [
                member
                for member in archive.infolist()
                if not member.is_dir()
                and Path(member.filename).suffix.casefold()
                in (".dat", ".xml")
            ]

            # The validator has already verified there is one.
            member = dat_members[0]
            destination = destination_folder / Path(member.filename).name

            destination_folder.mkdir(parents=True, exist_ok=True)

            with archive.open(member) as source:
                with destination.open("wb") as target:
                    shutil.copyfileobj(source, target)

    else:
        destination = destination_folder / archive_path.name

        destination_folder.mkdir(parents=True, exist_ok=True)
        shutil.copy2(archive_path, destination)

    logger.log(
        f"    Supplemental DAT deployed from archive: {destination}"
    )

    return destination


def download_datomatic_entry(entry, destination_folder, logger):
    dat_url = entry.get("dat_url")

    if not dat_url:
        raise NointroDeploymentError(
            f"Missing DAT URL for DAT-o-MATIC entry: {entry.get('system_name')}"
        )

    destination_folder.mkdir(parents=True, exist_ok=True)

    encoded_url = encode_url_path(dat_url)

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": "dat-curator/0.1"},
    )

    logger.log(f"    Downloading DAT-o-MATIC entry: {dat_url}")
    logger.log(f"    Downloading DAT-o-MATIC entry: {encoded_url}")

    with urllib.request.urlopen(request, timeout=120) as response:
        payload = response.read()

    if zipfile.is_zipfile(BytesIO(payload)):
        deploy_datomatic_zip_payload(
            payload=payload,
            entry=entry,
            destination_folder=destination_folder,
            logger=logger,
        )
        return

    destination_path = destination_folder / filename_for_entry(entry)

    with destination_path.open("wb") as target:
        target.write(payload)

    logger.log(f"    DAT downloaded to: {destination_path}")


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


def deploy_selected_nointro_platforms(
    project_root,
    sources_dir,
    state_dir,
    logger,
    supplemental_download=None,
):
    nointro_yaml = sources_dir / "nointro.yaml"
    inventory_json = state_dir / "nointro_inventory.json"

    if not nointro_yaml.exists():
        raise NointroDeploymentError(
            f"No-Intro configuration file is missing: {nointro_yaml}"
        )

    if not inventory_json.exists():
        raise NointroDeploymentError(
            f"No-Intro inventory file is missing: {inventory_json}"
        )

    downloads = parse_simple_nested_yaml(nointro_yaml, "download")
    destinations = parse_destinations_yaml(nointro_yaml)
    selections = flatten_download_selections(downloads)

    if not selections:
        logger.log("No No-Intro platforms selected for deployment.")
        return False

    inventory = load_json(inventory_json)
    entries = inventory.get("entries", [])

    entries_by_key = {
        inventory_key(entry): entry
        for entry in entries
    }

    selected_entries = []
    missing = []

    for selection in selections:
        entry = entries_by_key.get(selection_key(selection))

        if entry:
            selected_entries.append(entry)
        else:
            missing.append(selection)

    if missing:
        logger.log("No-Intro deployment stopped: selected entries missing from inventory.")
        for selection in missing:
            logger.log(
                f"  Missing: {selection['section']} / "
                f"{selection.get('subcategory') or '-'} / {selection['system_name']}"
            )
        raise NointroDeploymentError(
            f"{len(missing)} selected No-Intro DAT(s) "
            "could not be found in the current inventory. "
            "Deployment cancelled."
        )

    total_entries = len(selected_entries)

    logger.report_progress(
        source="nointro",
        phase="preparing_deployment",
        message=f"Preparing {total_entries} selected No-Intro DATs...",
    )

    love_pack_path = latest_love_pack_from_inventory(entries, project_root)

    config_path = project_root / "config" / "config.yaml"
    config = load_nointro_config(config_path)

    if not config["check_supplemental_dats"]:
        supplemental_selected = [
            entry
            for entry in selected_entries
            if entry.get("source") != "love_pack"
        ]

        if supplemental_selected:
            names = ", ".join(
                entry.get("system_name", "Unknown")
                for entry in supplemental_selected
            )

            raise NointroDeploymentError(
                "Supplemental DAT deployment is disabled, but "
                f"the following supplemental DATs are selected: {names}. "
                "Enable supplemental checking or remove these "
                "selections before deployment."
            )

    love_pack_entries = [
        entry
        for entry in selected_entries
        if entry.get("source") == "love_pack"
    ]

    if love_pack_entries:
        if not love_pack_path or not love_pack_path.is_file():
            raise NointroDeploymentError(
                "The Love Pack required for deployment could not be found. "
                "DAT destination cleanup has been cancelled."
            )

        try:
            with zipfile.ZipFile(love_pack_path) as archive:
                members = set(archive.namelist())

                for entry in love_pack_entries:
                    member = entry.get("zip_member")

                    if not member or member not in members:
                        raise NointroDeploymentError(
                            "Selected DAT is missing from the Love Pack: "
                            f"{entry.get('system_name')}"
                        )

                damaged_member = archive.testzip()

                if damaged_member:
                    raise NointroDeploymentError(
                        "Love Pack integrity check failed: "
                        f"{damaged_member}"
                    )

        except (zipfile.BadZipFile, OSError, RuntimeError) as error:
            raise NointroDeploymentError(
                f"Unable to validate Love Pack before deployment: {error}"
            ) from error

        logger.log(
            "No-Intro Love Pack pre-deployment validation passed."
        )


    supplemental_entries = [
        entry
        for entry in selected_entries
        if entry.get("source") != "love_pack"
    ]

    prepared_supplementals = {}

    if supplemental_entries:
        if supplemental_download is None:
            raise NointroDeploymentError(
                "Supplemental archive acquisition is not yet "
                "configured. DAT deployment has been cancelled."
            )

        supplemental_archive_root = (
            project_root
            / "data"
            / "archive"
            / "nointro"
            / "supplemental"
        )

        logger.report_progress(
            source="nointro",
            phase="checking_supplemental_archives",
            message="Checking selected No-Intro supplemental archives...",
        )

        prepared_supplementals = prepare_supplemental_archives(
            selected_entries=selected_entries,
            archive_root=supplemental_archive_root,
            download=supplemental_download,
            logger=logger,
        )

        logger.log(
            "No-Intro supplemental archive preparation completed."
        )


    datroot_parent = Path(config["datroot_parent"])
    nointro_folder = config["nointro_folder"]

    nointro_root = datroot_parent / nointro_folder

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for No-Intro deployment.")
        clear_folder_contents(nointro_root, logger)
    else:
        logger.log("Safety cleanup disabled for No-Intro deployment.")
        logger.log("Existing files in the No-Intro DatRoot folder will not be removed.")

    logger.log("")
    logger.log("Deploying No-Intro DATs to the configured destination...")
    logger.log(f"Selected No-Intro DATs: {len(selected_entries)}")
    logger.log(f"Destination root: {nointro_root}")

    logger.report_progress(
        source="nointro",
        phase="deploying_dats",
        current=0,
        total=total_entries,
        message=f"Preparing to deploy {total_entries} No-Intro DAT entries...",
    )

    for index, entry in enumerate(selected_entries, start=1):
        name = entry.get("system_name") or "Unknown"
        section = entry.get("section") or "Unknown"

        logger.report_progress(
            source="nointro",
            phase="deploying_dats",
            current=index - 1,
            total=total_entries,
            item=f"{section} / {name}",
            message=f"Deploying DAT {index}/{total_entries}: {name}",
        )
        destination = destination_for_entry(entry, destinations)
        destination_folder = nointro_root / destination

        logger.log(f"Deploying No-Intro platform: {entry.get('system_name')}")
        logger.log(f"  Source: {entry.get('source')}")
        logger.log(f"  Category: {entry.get('section')}")
        if entry.get("subcategory"):
            logger.log(f"  Subcategory: {entry.get('subcategory')}")
        logger.log(f"  Version: {entry.get('version')}")
        logger.log(f"  Destination folder: {destination_folder}")

        if entry.get("source") == "love_pack":
            if not love_pack_path:
                raise NointroDeploymentError("Love Pack ZIP not found for deployment.")

            deploy_love_pack_entry(
                entry=entry,
                love_pack_path=love_pack_path,
                destination_folder=destination_folder,
                logger=logger,
            )

        else:
            archive_path = prepared_supplementals[
                inventory_key(entry)
            ]

            deploy_archived_supplemental(
                archive_path=archive_path,
                entry=entry,
                destination_folder=destination_folder,
                logger=logger,
            )

        logger.report_progress(
            source="nointro",
            phase="deploying_dats",
            current=index,
            total=total_entries,
            item=f"{section} / {name}",
            message=f"DAT deployed: {name}",
        )

    logger.log("No-Intro deployment completed successfully.")
    return True
