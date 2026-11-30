import json
import re
import shutil
import urllib.request
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .utils import safe_folder_name, unquote_yaml_value
from .yaml_utils import METADATA_KEYS, load_yaml, remove_metadata_keys
from .result import RESULT_COMPLETED, RESULT_DEPLOYMENT_FAILURE, SourceResult
from .archive_inspection import (
    ArchiveInspectionError, inspect_zip, validate_deployment_paths,
)
from .deployment_manifest import (
    DeploymentManifestError, load_manifest, manifest_path, new_manifest,
    validate_manifest,
)
from .deployment_plan import build_deployment_plan, file_location
from .deployment_transaction import TransactionPreparationError, deployment_lock
from .deployment_journal import (
    DeploymentJournalError, require_no_unfinished_transactions,
)
from .deployment_preflight import DeploymentPreflightError
from .deployment_execute import DeploymentExecutionError, validate_deployment_root
from .deployment_recovery import DeploymentRecoveryError, deploy_zip_transaction
from yaml import YAMLError


class HBMameDeploymentError(Exception):
    pass


def update_set_family_name(name):
    return re.sub(
        r"\s+\(v0\.\d+(?:\.\d+)?\s+to\s+v0\.\d+(?:\.\d+)?\)",
        "",
        name,
    ).strip()


def is_hbmame_update_category(category):
    return category == "HBMAME Update sets"


def versionless_hbmame_entry_name(name):
    return re.sub(r"\b0\.\d+(?:\.\d+)?\s+", "", name).strip()


def inventory_entries_by_matching_key(inventory):
    entries = {}

    for entry in inventory.get("entries", []):
        name = entry["name"]
        category = entry.get("category")

        entries[name] = entry

        if is_hbmame_update_category(category):
            entries.setdefault(update_set_family_name(name), entry)
        else:
            entries.setdefault(versionless_hbmame_entry_name(name), entry)

    return entries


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


def normalise_hbmame_download_section(download_section):
    """Normalise HBMAME download YAML into category/subsection mappings."""
    if download_section is None or download_section == []:
        return {}
    if not isinstance(download_section, dict):
        raise HBMameDeploymentError("Invalid HBMAME selection mapping.")
    normalised = {}

    for category, value in download_section.items():
        if category in METADATA_KEYS:
            continue

        if not isinstance(category, str) or not isinstance(value, dict):
            raise HBMameDeploymentError(f"Invalid HBMAME category: {category}")

        normalised.setdefault(category, {})

        for key, item in value.items():
            if key in METADATA_KEYS:
                continue

            if isinstance(item, dict):
                normalised[category][key] = remove_metadata_keys(item)
            else:
                normalised[category].setdefault(None, {})[key] = item

    return normalised


def parse_hbmame_download_mappings(hbmame_yaml, *, config=None):
    """Parse selected HBMAME download mappings from hbmame.yaml."""
    if config is None:
        config = load_yaml(hbmame_yaml)
    if not isinstance(config, dict) or "download" not in config:
        raise HBMameDeploymentError("Invalid or missing HBMAME download mapping.")
    return normalise_hbmame_download_section(config["download"])


def flatten_download_mappings(grouped):
    selected = {}

    for category, subsections in grouped.items():
        for subsection, entries in subsections.items():
            for name, destination in entries.items():
                if (
                    not isinstance(name, str) or not name
                    or not isinstance(destination, str)
                    or name in selected
                    or (subsection is not None and not isinstance(subsection, str))
                ):
                    raise HBMameDeploymentError(
                        f"Invalid or duplicate HBMAME selection: {name}"
                    )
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
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        destination.write_bytes(response.read())


def obtain_selected_hbmame_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected HBMAME DAT ZIP archives...")

    total_entries = len(selected)

    if total_entries:
        logger.report_progress(
            source="hbmame",
            phase="obtaining_archives",
            current=0,
            total=total_entries,
            message=f"Preparing {total_entries} selected HBMAME archives...",
        )

    for index, name in enumerate(selected, start=1):
        logger.report_progress(
            source="hbmame",
            phase="obtaining_archives",
            current=index - 1,
            total=total_entries,
            item=name,
            message=f"Checking archive {index}/{total_entries}: {name}",
        )

        entry = entries_by_name.get(name)

        logger.log("")
        logger.log(f"Checking HBMAME DAT entry: {name}")

        if entry is None:
            raise HBMameDeploymentError(
                f"Selected HBMAME entry not found in inventory: {name}"
            )

        selected[name]["matched_name"] = entry["name"]

        url = entry.get("url")
        if not url:
            raise HBMameDeploymentError(
                f"Selected HBMAME entry has no download URL: {name}"
            )

        current_name = entry["name"]
        archive_identity = entry.get("parent_name") or current_name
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

        logger.report_progress(
            source="hbmame",
            phase="obtaining_archives",
            current=index,
            total=total_entries,
            item=name,
            message=f"Archive ready: {name}",
        )

    return archive_paths


def prune_hbmame_archives(archive_root, keep_versions, logger):
    if keep_versions == -1:
        logger.log("HBMAME archive pruning: retaining all versions")
        return
    if keep_versions < 1:
        raise HBMameDeploymentError("Invalid HBMAME archive retention setting.")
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


def resolve_hbmame_entry(name, selection, inventory):
    """Prefer an exact entry, otherwise require a unique same-category family."""
    entries = inventory.get("entries") if isinstance(inventory, dict) else None
    if not isinstance(entries, list):
        raise HBMameDeploymentError("Invalid HBMAME inventory.")

    category = selection["category"]
    candidates = []
    exact = []
    family_name = (
        update_set_family_name if is_hbmame_update_category(category)
        else versionless_hbmame_entry_name
    )

    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or not entry["name"]
            or not isinstance(entry.get("category"), str)
        ):
            raise HBMameDeploymentError("Invalid HBMAME inventory entry.")
        if entry["category"] != category:
            continue
        if entry["name"] == name:
            exact.append(entry)
        if family_name(entry["name"]) == family_name(name):
            candidates.append(entry)

    matches = exact or candidates
    if len(matches) != 1:
        raise HBMameDeploymentError(
            f"Missing or ambiguous HBMAME inventory match: {name}"
        )
    entry = matches[0]
    if not isinstance(entry.get("url"), str) or not entry["url"]:
        raise HBMameDeploymentError(f"HBMAME inventory entry has no URL: {name}")
    return entry


def prepare_hbmame_manifest(selected, archive_paths, root):
    """Build ownership using configured selection identities and matched versions."""
    manifest = new_manifest("hbmame", root)
    all_paths = []
    archives = {}
    for name, selection in selected.items():
        matched = selection["matched_name"]
        prefix = (
            matched if is_hbmame_update_category(selection["category"])
            else selection["destination"]
        )
        files = inspect_zip(archive_paths[name], destination=prefix)
        if not files:
            raise HBMameDeploymentError(f"Archive contains no deployable files: {name}")
        manifest["collections"][name] = {
            "version": matched,
            "category": selection["category"],
            "files": files,
        }
        all_paths.extend(item["path"] for item in files)
        archives[name] = (archive_paths[name], prefix)

    validate_deployment_paths(all_paths)
    validate_manifest(manifest, "hbmame", root)
    return manifest, archives


def deploy_selected_hbmame_entries(project_root, sources_dir, state_dir, logger):
    """Acquire HBMAME archives and deploy a verified ownership transaction."""
    try:
        return _deploy_selected_hbmame_entries(
            Path(project_root), sources_dir, state_dir, logger
        )
    except (
        HBMameDeploymentError, ArchiveInspectionError, DeploymentManifestError,
        TransactionPreparationError, DeploymentJournalError, DeploymentPreflightError,
        DeploymentExecutionError, DeploymentRecoveryError, OSError, ValueError, YAMLError,
    ) as error:
        logger.log(f"HBMAME deployment stopped: {error}")
        return SourceResult(
            source_name="hbmame", source_label="HBMAME",
            outcome=RESULT_DEPLOYMENT_FAILURE,
            message="HBMAME deployment could not be completed safely.",
            details=[str(error)],
        )


def _deploy_selected_hbmame_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    hbmame_yaml = sources_dir / "hbmame.yaml"
    changes_yaml = sources_dir / "hbmame_changes.yaml"
    inventory_json = state_dir / "hbmame_inventory.json"
    archive_root = project_root / "data" / "archive" / "hbmame"

    config = load_hbmame_config(config_path)
    keep_versions = load_keep_versions(config_path)
    if keep_versions != -1 and keep_versions < 1:
        raise HBMameDeploymentError("Invalid HBMAME archive retention setting.")

    parent = Path(config["datroot_parent"])
    root = validate_deployment_root(
        project_root, parent, config["hbmame_folder"]
    )

    with deployment_lock(project_root, root) as transaction_root:
        require_no_unfinished_transactions(transaction_root)
        if changes_yaml.exists():
            raise HBMameDeploymentError("HBMAME review is pending.")

        raw = load_yaml(hbmame_yaml)
        selected = flatten_download_mappings(
            parse_hbmame_download_mappings(hbmame_yaml, config=raw)
        )
        if not selected:
            logger.log("No HBMAME DAT entries selected; retaining existing DATs.")
            return SourceResult(
                source_name="hbmame", source_label="HBMAME",
                outcome=RESULT_COMPLETED,
                message="No HBMAME DAT entries selected for processing.",
            )

        relative = manifest_path(project_root, "hbmame").relative_to(project_root)
        status, path = file_location(project_root, relative.as_posix())
        if status not in ("file", "missing"):
            raise HBMameDeploymentError(f"Unsafe ownership manifest: {path}")
        existing = load_manifest(project_root, "hbmame", root)
        for name, collection in existing["collections"].items():
            if not isinstance(collection.get("category"), str):
                raise HBMameDeploymentError(f"Missing ownership category: {name}")
            if name in selected and collection["category"] != selected[name]["category"]:
                raise HBMameDeploymentError(f"Owned collection category changed: {name}")

        inventory = load_hbmame_inventory(inventory_json)
        entries_by_name = {
            name: resolve_hbmame_entry(name, selection, inventory)
            for name, selection in selected.items()
        }
        identities = [
            (entry["category"], entry["name"]) for entry in entries_by_name.values()
        ]
        if len(set(identities)) != len(identities):
            raise HBMameDeploymentError("Multiple selections match the same HBMAME entry.")

        logger.report_progress(
            source="hbmame", phase="preparing_archives",
            message="Preparing selected HBMAME archive acquisition...",
        )
        archive_paths = obtain_selected_hbmame_archives(
            selected, entries_by_name, archive_root, logger
        )
        proposed, archives = prepare_hbmame_manifest(selected, archive_paths, root)
        actions = build_deployment_plan(existing, proposed, "hbmame", root)

        for action in actions:
            logger.log(f"  {action['action']}: {action['path']}")
            if action["action"] == "conflict":
                raise HBMameDeploymentError(f"{action['path']}: {action['reason']}")

        removals = [action for action in actions if action["action"] in ("remove", "missing")]
        if removals:
            if not config["allow_datroot_cleanup"]:
                raise HBMameDeploymentError(
                    "Owned DAT removal requires safety.allow_datroot_cleanup."
                )
            skip = raw.get("skip", {})
            skipped = flatten_download_mappings(normalise_hbmame_download_section(skip))
            if set(skipped) & set(selected):
                raise HBMameDeploymentError("An entry appears in download and skip.")
            for name in {action["collection"] for action in removals} - set(selected):
                if (
                    name not in skipped
                    or skipped[name]["category"] != existing["collections"][name]["category"]
                ):
                    raise HBMameDeploymentError(f"No explicit deselection in owned category: {name}")
                entry = resolve_hbmame_entry(name, skipped[name], inventory)
                if (entry["category"], entry["name"]) in identities:
                    raise HBMameDeploymentError(
                        f"Deselected entry also matches a selected HBMAME entry: {name}"
                    )

        if (
            changes_yaml.exists()
            or load_yaml(hbmame_yaml) != raw
            or load_hbmame_config(config_path) != config
            or load_keep_versions(config_path) != keep_versions
        ):
            raise HBMameDeploymentError("Configuration or review state changed during acquisition.")

        deploy_zip_transaction(
            project_root, "hbmame", root, parent,
            transaction_root, existing, proposed, actions, archives, logger,
            removals_approved=bool(removals),
        )

        # Preserve the existing retention workflow, but never prune on a
        # failed or unfinished deployment.
        logger.report_progress(
            source="hbmame", phase="pruning_archives",
            message="Applying HBMAME archive retention policy...",
        )
        logger.log(f"Applying HBMAME archive retention policy (keep_versions={keep_versions})")
        prune_hbmame_archives(archive_root, keep_versions, logger)

    return SourceResult(
        source_name="hbmame", source_label="HBMAME",
        outcome=RESULT_COMPLETED,
        message="HBMAME completed successfully.",
    )
