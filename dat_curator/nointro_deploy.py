import json
import shutil
import urllib.request
import zipfile
from pathlib import Path
from io import BytesIO
from urllib.parse import quote


allow_datroot_cleanup = False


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
    result = {}
    current_section = None
    current_subcategory = None
    in_heading = False

    with path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            line = raw_line.rstrip("\n")

            if not line.strip() or line.lstrip().startswith("#"):
                continue

            if not line.startswith(" ") and line.rstrip(":") == heading:
                in_heading = True
                continue

            if in_heading and not line.startswith(" "):
                break

            if not in_heading:
                continue

            stripped = line.strip()

            if stripped == "[]":
                continue

            if line.startswith("  ") and not line.startswith("    ") and stripped.endswith(":"):
                current_section = unquote_yaml_key(stripped[:-1])
                current_subcategory = None

                if current_section not in result:
                    result[current_section] = []

                continue

            if line.startswith("    ") and not line.startswith("      ") and stripped.endswith(":"):
                current_subcategory = unquote_yaml_key(stripped[:-1])

                if current_section:
                    if not isinstance(result.get(current_section), dict):
                        result[current_section] = {}

                    result[current_section].setdefault(current_subcategory, [])

                continue

            if stripped.startswith("- "):
                value = unquote_yaml_key(stripped[2:])

                if current_section and current_subcategory:
                    if not isinstance(result.get(current_section), dict):
                        result[current_section] = {}

                    result[current_section].setdefault(current_subcategory, []).append(value)

                elif current_section:
                    if not isinstance(result.get(current_section), list):
                        result[current_section] = []

                    result[current_section].append(value)

    return result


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
                current_section = unquote_yaml_key(key.strip())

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
    love_pack_names = {
        entry.get("love_pack")
        for entry in entries
        if entry.get("source") == "love_pack" and entry.get("love_pack")
    }

    if not love_pack_names:
        return None

    incoming_dir = project_root / "data" / "incoming" / "nointro"

    candidates = [
        incoming_dir / name
        for name in love_pack_names
        if (incoming_dir / name).exists()
    ]

    if not candidates:
        return None

    candidates.sort(key=lambda path: path.stat().st_mtime, reverse=True)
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


def deploy_selected_nointro_platforms(project_root, sources_dir, state_dir, logger):
    nointro_yaml = sources_dir / "nointro.yaml"
    inventory_json = state_dir / "nointro_inventory.json"

    if not nointro_yaml.exists():
        logger.log("No-Intro deployment skipped: nointro.yaml does not exist.")
        return

    if not inventory_json.exists():
        logger.log("No-Intro deployment skipped: nointro_inventory.json does not exist.")
        return

    downloads = parse_simple_nested_yaml(nointro_yaml, "download")
    destinations = parse_destinations_yaml(nointro_yaml)
    selections = flatten_download_selections(downloads)

    if not selections:
        logger.log("No No-Intro platforms selected for deployment.")
        return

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
        return

    love_pack_path = latest_love_pack_from_inventory(entries, project_root)

    config_path = project_root / "config" / "config.yaml"
    config = load_nointro_config(config_path)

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
    logger.log("Deploying No-Intro DATs to RomVault...")
    logger.log(f"Selected No-Intro DATs: {len(selected_entries)}")
    logger.log(f"Destination root: {nointro_root}")

    for entry in selected_entries:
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
            download_datomatic_entry(
                entry=entry,
                destination_folder=destination_folder,
                logger=logger,
            )
