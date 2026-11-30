import json
import urllib.request
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .utils import safe_folder_name, unquote_yaml_value
from .yaml_utils import load_yaml, remove_metadata_keys
from .result import RESULT_COMPLETED, RESULT_DEPLOYMENT_FAILURE, SourceResult
from .deployment_manifest import (
    DeploymentManifestError, load_manifest, manifest_path,
)
from .deployment_plan import build_deployment_plan, file_location
from .deployment_transaction import (
    TransactionPreparationError, deployment_lock, stage_zip_files,
    snapshot_owned_files,
)
from .deployment_journal import (
    DeploymentJournalError, require_no_unfinished_transactions,
    create_transaction_workspace, create_transaction_journal,
)
from .deployment_preflight import DeploymentPreflightError
from .deployment_execute import (
    DeploymentExecutionError, require_directory, ensure_safe_parents,
)
from .deployment_recovery import (
    DeploymentRecoveryError, apply_transaction, finalise_transaction,
)
from .mameref_prepare import MameRefPreparationError, prepare_mameref_manifest
from .path_safety import PathSafetyError, validate_windows_parts
from yaml import YAMLError


class MameRefDeploymentError(Exception):
    pass


def encode_url_path(url):
    parsed = urlparse(url)
    safe_path = quote(parsed.path)
    return parsed._replace(path=safe_path).geturl()


def load_mameref_config(config_path):
    datroot_parent = None
    mameref_folder = None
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

            elif path_key == ("sources", "mameref", "romset_folder"):
                mameref_folder = value

            elif path_key == ("safety", "allow_datroot_cleanup"):
                allow_datroot_cleanup = value.casefold() == "true"

    if datroot_parent is None:
        raise MameRefDeploymentError(
            "Unable to determine romvault.datroot_parent from config.yaml"
        )

    if mameref_folder is None:
        raise MameRefDeploymentError(
            "Unable to determine sources.mameref.romset_folder from config.yaml"
        )

    if allow_datroot_cleanup is None:
        raise MameRefDeploymentError(
            "Unable to determine safety.allow_datroot_cleanup from config.yaml"
        )

    return {
        "datroot_parent": datroot_parent,
        "mameref_folder": mameref_folder,
        "allow_datroot_cleanup": allow_datroot_cleanup,
    }


def parse_mameref_download_mappings(mameref_yaml, *, config=None):
    """Parse selected MAME Reference Set download mappings."""
    if config is None:
        config = load_yaml(mameref_yaml)
    if not isinstance(config, dict):
        raise MameRefDeploymentError("Invalid MAME Reference Sets configuration.")
    download_section = config.get("download")
    if not isinstance(download_section, dict):
        raise MameRefDeploymentError("Invalid or missing download mapping.")
    return remove_metadata_keys(download_section)


def flatten_download_mappings(grouped):
    selected = {}

    for category, entries in grouped.items():
        if not isinstance(category, str) or not isinstance(entries, dict):
            raise MameRefDeploymentError("Invalid MAME Reference Sets category.")
        for name, destination in entries.items():
            if (
                not isinstance(name, str) or not name
                or not isinstance(destination, str)
                or name in selected
            ):
                raise MameRefDeploymentError(
                    f"Invalid or duplicate MAME Reference Sets entry: {name}"
                )
            selected[name] = {
                "category": category,
                "destination": destination,
            }

    return selected


def load_mameref_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def inventory_entries_by_name(inventory):
    if not isinstance(inventory, dict) or not isinstance(inventory.get("entries"), list):
        raise MameRefDeploymentError("Invalid inventory.")
    entries_by_name = {}
    for entry in inventory["entries"]:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or not entry["name"]
            or entry["name"] in entries_by_name
            or not isinstance(entry.get("category"), str)
        ):
            raise MameRefDeploymentError("Invalid or duplicate inventory entry.")
        entries_by_name[entry["name"]] = entry
    return entries_by_name

def download_zip(url, destination):
    encoded_url = encode_url_path(url)

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        destination.write_bytes(response.read())


def archive_folder_for_entry(archive_root, category, name):
    return archive_root / safe_folder_name(category) / safe_folder_name(name)


def obtain_selected_mameref_archives(selected, entries_by_name, archive_root, logger):
    archive_paths = {}
    archive_root.mkdir(parents=True, exist_ok=True)

    logger.log("")
    logger.log("Obtaining selected MAME Reference Set ZIP archives...")

    total_entries = len(selected)

    if total_entries:
        logger.report_progress(
            source="mameref",
            phase="obtaining_archives",
            current=0,
            total=total_entries,
            message=(
                f"Preparing {total_entries} selected "
                "MAME Reference Set archives..."
            ),
        )

    for index, (name, selection) in enumerate(
        selected.items(), start=1
    ):
        logger.report_progress(
            source="mameref",
            phase="obtaining_archives",
            current=index - 1,
            total=total_entries,
            item=name,
            message=(
                f"Checking archive {index}/{total_entries}: {name}"
            ),
        )
        entry = entries_by_name.get(name)

        logger.log("")
        logger.log(f"Checking MAME Reference Set DAT entry: {name}")

        if entry is None:
            raise MameRefDeploymentError(
                f"Selected MAME Reference Set entry not found in inventory: {name}"
            )

        url = entry.get("url")
        if not url:
            raise MameRefDeploymentError(
                f"Selected MAME Reference Set entry has no download URL: {name}"
            )

        archive_folder = archive_folder_for_entry(
            archive_root,
            selection["category"],
            name,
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
                raise MameRefDeploymentError(
                    "MAME Reference Set ZIP download failed. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        archive_paths[name] = destination

        logger.report_progress(
            source="mameref",
            phase="obtaining_archives",
            current=index,
            total=total_entries,
            item=name,
            message=f"Archive ready: {name}",
        )

    return archive_paths


def deploy_selected_mameref_entries(project_root, sources_dir, state_dir, logger):
    """Acquire archives and deploy a single verified ownership transaction."""
    try:
        return _deploy_selected_mameref_entries(
            Path(project_root), sources_dir, state_dir, logger
        )
    except (
        MameRefDeploymentError, MameRefPreparationError,
        DeploymentManifestError, TransactionPreparationError,
        DeploymentJournalError, DeploymentPreflightError,
        DeploymentExecutionError, DeploymentRecoveryError,
        PathSafetyError, OSError, ValueError, YAMLError,
    ) as error:
        logger.log(f"MAME Reference Sets deployment stopped: {error}")
        return SourceResult(
            source_name="mameref",
            source_label="MAME Reference Sets",
            outcome=RESULT_DEPLOYMENT_FAILURE,
            message="MAME Reference Sets deployment could not be completed safely.",
            details=[str(error)],
        )


def _deploy_selected_mameref_entries(project_root, sources_dir, state_dir, logger):
    config = load_mameref_config(project_root / "config" / "config.yaml")
    mameref_yaml = sources_dir / "mameref.yaml"
    inventory_json = state_dir / "mameref_inventory.json"
    archive_root = project_root / "data" / "archive" / "mameref"

    parent = Path(config["datroot_parent"])
    folder_parts = validate_windows_parts(config["mameref_folder"])
    if not parent.is_absolute() or ".." in parent.parts:
        raise MameRefDeploymentError("Configure an absolute DatRoot parent.")

    for directory in (*reversed(parent.parents), parent):
        require_directory(directory)

    mameref_root = parent.joinpath(*folder_parts)
    current = parent
    for part in folder_parts:
        current = current / part
        try:
            current.lstat()
        except FileNotFoundError:
            break
        require_directory(current)
    root_identity = mameref_root.resolve()
    for protected in (project_root / "data", project_root / "config"):
        protected = protected.resolve()
        if (
            root_identity.is_relative_to(protected)
            or protected.is_relative_to(root_identity)
        ):
            raise MameRefDeploymentError("DatRoot overlaps project data or config.")

    with deployment_lock(project_root, mameref_root) as transaction_root:
        require_no_unfinished_transactions(transaction_root)
        if (sources_dir / "mameref_changes.yaml").exists():
            raise MameRefDeploymentError("MAME Reference Sets review is pending.")

        raw = load_yaml(mameref_yaml)
        selected = flatten_download_mappings(
            parse_mameref_download_mappings(mameref_yaml, config=raw)
        )
        if not selected:
            logger.log("No MAME Reference Set DAT entries selected; retaining existing DATs.")
            return SourceResult(
                source_name="mameref",
                source_label="MAME Reference Sets",
                outcome=RESULT_COMPLETED,
                message="No MAME Reference Set DAT entries selected for processing.",
            )

        relative = manifest_path(project_root, "mameref").relative_to(project_root)
        status, path = file_location(project_root, relative.as_posix())
        if status not in ("file", "missing"):
            raise MameRefDeploymentError(f"Unsafe ownership manifest: {path}")

        existing = load_manifest(project_root, "mameref", mameref_root)
        inventory = load_mameref_inventory(inventory_json)
        entries_by_name = inventory_entries_by_name(inventory)

        for name, selection in selected.items():
            entry = entries_by_name.get(name)
            if entry is None or entry["category"] != selection["category"]:
                raise MameRefDeploymentError(
                    f"Selected entry does not match current inventory: {name}"
                )

        logger.report_progress(
            source="mameref", phase="preparing_archives",
            message="Preparing MAME Reference Set archive acquisition...",
        )
        archive_paths = obtain_selected_mameref_archives(
            selected, entries_by_name, archive_root, logger
        )
        proposed = prepare_mameref_manifest(
            selected, archive_paths, mameref_root
        )
        actions = build_deployment_plan(
            existing, proposed, "mameref", mameref_root
        )

        for action in actions:
            logger.log(f"  {action['action']}: {action['path']}")
            if action["action"] == "conflict":
                raise MameRefDeploymentError(
                    f"{action['path']}: {action['reason']}"
                )

        removals = [
            action for action in actions
            if action["action"] in ("remove", "missing")
        ]
        if removals:
            if not config["allow_datroot_cleanup"]:
                raise MameRefDeploymentError(
                    "Owned DAT removal requires safety.allow_datroot_cleanup."
                )

            # Omission alone is not authority to remove a collection.
            # Require an explicit skip entry in the current inventory.
            skip = raw.get("skip")
            if not isinstance(skip, dict):
                raise MameRefDeploymentError("Invalid or missing skip mapping.")
            skipped = flatten_download_mappings(remove_metadata_keys(skip))
            if set(skipped) & set(selected):
                raise MameRefDeploymentError("An entry appears in download and skip.")
            for action in removals:
                name = action["collection"]
                if name not in selected and (
                    name not in skipped or name not in entries_by_name
                    or skipped[name]["category"] != entries_by_name[name]["category"]
                ):
                    raise MameRefDeploymentError(
                        f"No explicit deselection in current inventory: {name}"
                    )

        if (
            (sources_dir / "mameref_changes.yaml").exists()
            or load_yaml(mameref_yaml) != raw
            or load_mameref_config(project_root / "config" / "config.yaml") != config
        ):
            raise MameRefDeploymentError(
                "Configuration or review state changed during acquisition."
            )

        if existing == proposed and all(
            action["action"] == "unchanged" for action in actions
        ):
            logger.log("MAME Reference Sets deployment is already current.")
        else:
            # The executor requires an ordinary root directory.
            # Create only missing folders and never clear existing ones.
            ensure_safe_parents(parent, "/".join(folder_parts + ["placeholder"]))
            workspace = create_transaction_workspace(transaction_root, "mameref")
            logger.log(f"Transaction workspace: {workspace}")

            changed = {
                action["collection"] for action in actions
                if action["action"] in ("add", "replace")
            }
            for name in sorted(changed):
                stage_zip_files(
                    archive_paths[name], selected[name]["destination"],
                    proposed["collections"][name]["files"],
                    mameref_root, workspace,
                )

            snapshot_owned_files(
                existing, actions, "mameref", mameref_root, workspace
            )
            create_transaction_journal(
                existing, proposed, actions, "mameref", mameref_root,
                workspace, removals_approved=bool(removals),
            )
            logger.report_progress(
                source="mameref", phase="deploying_dats",
                current=0, total=len(actions),
                message="Applying verified MAME Reference Sets transaction...",
            )
            apply_transaction(project_root, "mameref", mameref_root, workspace)
            finalise_transaction(project_root, "mameref", mameref_root, workspace)
            logger.report_progress(
                source="mameref", phase="deploying_dats",
                current=len(actions), total=len(actions),
                message="MAME Reference Sets ownership committed.",
            )

    return SourceResult(
        source_name="mameref",
        source_label="MAME Reference Sets",
        outcome=RESULT_COMPLETED,
        message="MAME Reference Sets completed successfully.",
    )
