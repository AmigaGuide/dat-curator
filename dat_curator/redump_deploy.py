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
from .redump_options import read_redump_options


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
        return "cuesheets"

    if " SBI " in filename:
        return "sbi"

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


def prune_archive_versions(platform_archive_folder, keep_versions, logger, *, protected_version=None):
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

    if protected_version is not None and protected_version in version_folders:
        version_folders.remove(protected_version)
        version_folders.insert(0, protected_version)
    folders_to_remove = version_folders[keep_versions:]
    removed = []

    for folder in folders_to_remove:
        shutil.rmtree(folder)
        removed.append(folder)
        logger.log(f"    Pruned old archive version: {folder}")

    if not removed:
        logger.log("    Archive pruning: no old versions to remove")

    return removed


def deploy_redump_version_folder(
    project_root, version_folder, copy_artefacts, logger,
    enabled_artefacts=("cuesheets",), *, acquired_files=None,
):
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

    files = version_folder.iterdir() if acquired_files is None else acquired_files
    for source_path in sorted(files):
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

        elif file_type in ("cuesheets", "sbi"):
            if copy_artefacts and file_type in enabled_artefacts:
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
        protected_version=version_folder,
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
    logger,
    *, acquired_files=None,
):
    logger.progress("Redump: deploying selected entries...")
    archive_root = project_root / "data" / "archive" / "redump"

    config_path = project_root / "config" / "config.yaml"
    config = load_redump_config(config_path)
    preferences = read_redump_options(
        project_root / "config" / "sources" / "redump.yaml"
    )
    enabled_artefacts = tuple(
        artefact_type
        for option, artefact_type in (("download_cuesheets", "cuesheets"), ("download_sbi", "sbi"))
        if preferences[option]
    )

    redump_root = (
        Path(config["datroot_parent"])
        / config["redump_folder"]
    )

    if acquired_files is not None:
        expected = {("systems", name) for name in selected_systems} | {("bios", name) for name in selected_bios}
        if set(acquired_files) != expected:
            raise DeploymentError("Incomplete acquired Redump version selection.")
        for key, files in acquired_files.items():
            expected_kind = "dat" if key[0] == "systems" else "bios_dat"
            if (not files or classify_redump_file(files[0].name) != expected_kind
                    or any(not path.is_file() or path.parent != files[0].parent for path in files)):
                raise DeploymentError(f"Incomplete acquired Redump files: {key}")

    logger.log("")
    logger.log("Deploying Redump DATs to the configured destination...")
    logger.log(f"Destination root: {redump_root}")

    if config["allow_datroot_cleanup"]:
        logger.log("Safety cleanup enabled for Redump deployment.")
        clear_folder_contents(redump_root, logger)
    else:
        logger.log("Safety cleanup disabled for Redump deployment.")
        logger.log(
            "Existing files in the Redump DatRoot folder will not be removed."
        )

    for system in selected_systems:
        system_archive_folder = (
            archive_root
            / redump_archive_folder_name(system, "datfile")
        )

        selected_files = acquired_files[("systems", system)] if acquired_files is not None else None
        version_folder = selected_files[0].parent if selected_files else latest_version_folder(system_archive_folder)

        logger.log("")
        logger.log(f"Deploying Redump System: {system}")

        if version_folder is None:
            logger.log("  Status: skipped - no archived System DAT found")
            continue

        logger.log(f"  Archive version: {version_folder.name}")

        deploy_redump_version_folder(
            project_root=project_root,
            version_folder=version_folder,
            copy_artefacts=True,
            logger=logger,
            enabled_artefacts=enabled_artefacts,
            acquired_files=selected_files,
        )

    for bios in selected_bios:
        bios_archive_folder = (
            archive_root
            / redump_archive_folder_name(bios, "bios_datfile")
        )

        selected_files = acquired_files[("bios", bios)] if acquired_files is not None else None
        bios_version_folder = selected_files[0].parent if selected_files else latest_version_folder(bios_archive_folder)

        logger.log("")
        logger.log(f"Deploying Redump BIOS: {bios}")

        if bios_version_folder is None:
            logger.log("  Status: skipped - no archived BIOS DAT found")
            continue

        logger.log(
            f"  BIOS archive version: {bios_version_folder.name}"
        )

        deploy_redump_version_folder(
            project_root=project_root,
            version_folder=bios_version_folder,
            copy_artefacts=False,
            logger=logger,
            acquired_files=selected_files,
        )
