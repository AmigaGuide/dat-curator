"""
redump_deploy.py

Redump deployment and archive management logic for dat-curator.

Responsibilities:
- DAT deployment
- BIOS DAT deployment
- Cuesheet/GDI deployment
- Archive pruning
- RomVault DAT root updates
"""

import re
import shutil
import zipfile
from pathlib import Path
from .utils import redump_archive_folder_name


VALID_DAT_SUFFIXES = {".dat", ".xml"}


class DeploymentError(Exception):
    """Raised when deployment cannot continue safely."""


def load_redump_config(path):
    datroot_parent = None
    redump_folder = None
    allow_datroot_cleanup = None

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
            value = unquote_yaml_value(value.strip())

            path_key = tuple(current_section + [key])

            if path_key == ("romvault", "datroot_parent"):
                datroot_parent = value

            elif path_key == ("sources", "redump", "romset_folder"):
                redump_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

    if datroot_parent is None:
        raise DeploymentError(
            "Unable to determine romvault.datroot_parent from config.yaml"
        )

    if redump_folder is None:
        raise DeploymentError(
            "Unable to determine sources.redump.romset_folder from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise DeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "redump_folder": redump_folder,
        "allow_datroot_cleanup": allow_datroot_cleanup,
    }


def unquote_yaml_value(value):
    value = value.strip()

    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
        value = value.replace('\\"', '"').replace("\\\\", "\\")

    return value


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


def parse_simple_config(config_file):
    """
    Minimal YAML-like parser for dat-curator's simple config.yaml structure.

    This intentionally supports only the simple nested key/value layout used by
    config.example.yaml. It avoids adding a PyYAML dependency at this stage.
    """
    config = {}
    stack = [(0, config)]

    for raw_line in config_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].rstrip()

        if not line.strip():
            continue

        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()

        if ":" not in stripped:
            continue

        key, value = stripped.split(":", 1)
        key = key.strip()
        value = value.strip()

        while stack and indent <= stack[-1][0] and len(stack) > 1:
            stack.pop()

        parent = stack[-1][1]

        if value == "":
            new_dict = {}
            parent[key] = new_dict
            stack.append((indent, new_dict))
            continue

        if value.startswith('"') and value.endswith('"'):
            value = value[1:-1]

        elif value.startswith("'") and value.endswith("'"):
            value = value[1:-1]

        elif value.lower() == "true":
            value = True

        elif value.lower() == "false":
            value = False

        else:
            try:
                value = int(value)
            except ValueError:
                pass

        parent[key] = value

    return config


def load_deployment_config(project_root):
    config_file = project_root / "config" / "config.yaml"

    if not config_file.exists():
        raise DeploymentError(f"Missing config file: {config_file}")

    config = parse_simple_config(config_file)

    try:
        datroot_parent = Path(config["romvault"]["datroot_parent"])
        tosort = Path(config["romvault"]["tosort"])
        redump_config = config["sources"]["redump"]
        romset_folder = redump_config["romset_folder"]
        bios_folder = redump_config["bios_folder"]
        keep_versions = config["archive"]["keep_versions"]

    except KeyError as error:
        raise DeploymentError(f"Missing required config setting: {error}") from error

    if keep_versions == 0:
        raise DeploymentError(
            "Invalid archive.keep_versions value: 0. "
            "Use 1 to keep only the latest version, or -1 to keep all versions."
        )

    if keep_versions < -1:
        raise DeploymentError(
            "Invalid archive.keep_versions value. "
            "Use -1, 1, or a positive number."
        )

    return {
        "datroot_parent": datroot_parent,
        "tosort": tosort,
        "redump_romset_folder": romset_folder,
        "redump_bios_folder": bios_folder,
        "keep_versions": keep_versions,
    }


def ensure_folder(path):
    path.mkdir(parents=True, exist_ok=True)


def classify_redump_file(filename):
    if (
        " BIOS Datfile " in filename
        or " BIOS Images " in filename
    ):
        return "bios_dat"

    if " Datfile " in filename:
        return "dat"

    if " Cuesheets " in filename:
        return "artefact"

    return "unknown"


def dat_prefix(filename):
    """
    Return the stable prefix before the version/count block.

    Example:
    Commodore - Amiga CD - Datfile (592) (2026-04-24 11-37-58).zip
    -> Commodore - Amiga CD - Datfile
    """
    return re.sub(r"\s+\([^)]*\)\s+\([^)]*\)\.[^.]+$", "", filename)


def remove_existing_deployed_dat(destination_folder, source_filename):
    prefix = dat_prefix(source_filename)

    if not prefix:
        return

    for suffix in VALID_DAT_SUFFIXES:
        for existing in destination_folder.glob(f"{prefix} (*{suffix}"):
            existing.unlink()


def dat_members_from_zip(zip_path):
    with zipfile.ZipFile(zip_path, "r") as archive:
        dat_members = [
            member
            for member in archive.namelist()
            if Path(member).suffix.lower() in VALID_DAT_SUFFIXES
            and not member.endswith("/")
        ]

    return dat_members


def deploy_zip_dat(zip_path, destination_folder):
    dat_members = dat_members_from_zip(zip_path)

    if len(dat_members) == 0:
        raise DeploymentError(f"No .dat or .xml file found in ZIP: {zip_path}")

    if len(dat_members) > 1:
        raise DeploymentError(
            f"More than one .dat/.xml file found in ZIP: {zip_path}"
        )

    member = dat_members[0]
    destination = destination_folder / Path(member).name

    with zipfile.ZipFile(zip_path, "r") as archive:
        with archive.open(member) as source:
            with destination.open("wb") as target:
                shutil.copyfileobj(source, target)

    return destination


def deploy_plain_dat(source_path, destination_folder):
    destination = destination_folder / source_path.name
    shutil.copy2(source_path, destination)
    return destination


def deploy_dat_file(source_path, destination_folder):
    ensure_folder(destination_folder)
    remove_existing_deployed_dat(destination_folder, source_path.name)

    suffix = source_path.suffix.lower()

    if suffix == ".zip":
        return deploy_zip_dat(source_path, destination_folder)

    if suffix in VALID_DAT_SUFFIXES:
        return deploy_plain_dat(source_path, destination_folder)

    raise DeploymentError(f"Unsupported DAT file type: {source_path}")


def copy_artefact_to_tosort(source_path, tosort_folder):
    ensure_folder(tosort_folder)
    destination = tosort_folder / source_path.name
    shutil.copy2(source_path, destination)
    return destination


def prune_archive_versions(platform_archive_folder, keep_versions, logger):
    if keep_versions == -1:
        logger.log("    Archive pruning skipped: keep_versions is -1")
        return []

    if keep_versions < 1:
        raise DeploymentError(
            "archive.keep_versions must be -1 or a positive number."
        )

    version_folders = [
        path
        for path in platform_archive_folder.iterdir()
        if path.is_dir()
    ]

    version_folders.sort(key=lambda path: path.name, reverse=True)

    folders_to_remove = version_folders[keep_versions:]
    removed = []

    for folder in folders_to_remove:
        shutil.rmtree(folder)
        removed.append(folder)
        logger.log(f"    Pruned old archive version: {folder}")

    if not removed:
        logger.log("    Archive pruning: no old versions to remove")

    return removed


def deploy_redump_version_folder(project_root, version_folder, copy_artefacts, logger):
    config = load_deployment_config(project_root)

    redump_datroot = (
        config["datroot_parent"]
        / config["redump_romset_folder"]
    )

    redump_bios_datroot = (
        redump_datroot
        / config["redump_bios_folder"]
    )

    redump_tosort = (
        config["tosort"]
        / config["redump_romset_folder"]
    )

    logger.log("  Deployment:")

    deployed_anything = False

    for source_path in sorted(version_folder.iterdir()):
        if not source_path.is_file():
            continue

        file_type = classify_redump_file(source_path.name)

        if file_type == "dat":
            deployed = deploy_dat_file(source_path, redump_datroot)
            logger.log(f"    DAT deployed to: {deployed}")
            deployed_anything = True

        elif file_type == "bios_dat":
            deployed = deploy_dat_file(source_path, redump_bios_datroot)
            logger.log(f"    BIOS DAT deployed to: {deployed}")
            deployed_anything = True

        elif file_type == "artefact":
            if copy_artefacts:
                deployed = copy_artefact_to_tosort(source_path, redump_tosort)
                logger.log(f"    Artefact copied to ToSort: {deployed}")
                deployed_anything = True
            else:
                logger.log(f"    Artefact skipped: {source_path.name}")

    if not deployed_anything:
        logger.log("    Nothing deployed.")

    platform_archive_folder = version_folder.parent

    prune_archive_versions(
        platform_archive_folder=platform_archive_folder,
        keep_versions=config["keep_versions"],
        logger=logger,
    )


def latest_version_folder(platform_archive_folder):
    if not platform_archive_folder.exists():
        return None

    version_folders = [
        path for path in platform_archive_folder.iterdir()
        if path.is_dir()
    ]

    if not version_folders:
        return None

    version_folders.sort(key=lambda path: path.name, reverse=True)
    return version_folders[0]


def deploy_selected_redump_entries(
    project_root,
    selected_systems,
    selected_bios,
    dat_variant,
    logger,
):
    config = load_config()
    redump_config = load_yaml(project_root / "config" / "sources" / "redump.yaml")

    romvault_config = config.get("romvault", {})
    redump_romvault = redump_config.get("romvault", {})

    datroot_parent = romvault_config.get("datroot_parent")
    tosort = romvault_config.get("tosort")

    if not datroot_parent:
        raise DeploymentError(
            "RomVault DatRoot parent folder is not configured."
        )

    if not tosort:
        raise DeploymentError(
            "RomVault ToSort folder is not configured."
        )

    datroot_parent = Path(datroot_parent)
    tosort = Path(tosort)

    romset_folder = redump_romvault.get("romset_folder", "Redump")
    bios_folder = redump_romvault.get("bios_folder", "BIOS")

    redump_datroot = datroot_parent / romset_folder
    redump_tosort = tosort / romset_folder

    archive_root = project_root / "data" / "archive" / "redump"

    logger.progress("Redump: deploying selected entries.")

    for system in sorted(selected_systems, key=str.casefold):
        system_archive_folder = (
            archive_root
            / redump_archive_folder_name(system, "datfile")
            / dat_variant
        )

        if not system_archive_folder.exists():
            raise DeploymentError(
                f"No Redump archive exists for selected System: {system}"
            )

        version_folder = latest_version_folder(system_archive_folder)

        if version_folder is None:
            raise DeploymentError(
                f"No Redump DAT version exists for selected System: {system}"
            )

        logger.progress(f"Redump: deploying System {system}.")

        deploy_redump_version_folder(
            version_folder=version_folder,
            datroot_destination=redump_datroot,
            tosort_destination=redump_tosort,
            bios_destination=None,
            copy_artefacts=True,
            logger=logger,
        )

    for bios in sorted(selected_bios, key=str.casefold):
        bios_archive_folder = (
            archive_root
            / redump_archive_folder_name(bios, "bios_datfile")
        )

        if not bios_archive_folder.exists():
            raise DeploymentError(
                f"No Redump archive exists for selected BIOS: {bios}"
            )

        version_folder = latest_version_folder(bios_archive_folder)

        if version_folder is None:
            raise DeploymentError(
                f"No Redump BIOS DAT version exists for selected BIOS: {bios}"
            )

        logger.progress(f"Redump: deploying BIOS {bios}.")

        deploy_redump_version_folder(
            version_folder=version_folder,
            datroot_destination=redump_datroot,
            tosort_destination=redump_tosort,
            bios_destination=redump_datroot / bios_folder,
            copy_artefacts=False,
            logger=logger,
        )

    logger.progress("Redump: deployment complete.")
