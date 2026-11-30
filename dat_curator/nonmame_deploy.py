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
from .result import (
    RESULT_COMPLETED, RESULT_DEPLOYMENT_FAILURE, RESULT_NETWORK_FAILURE,
    RESULT_ARCHIVE_FAILURE, SourceResult,
)
from .archive_inspection import (
    ArchiveInspectionError, inspect_zip, validate_destination,
    validate_deployment_paths,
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
from .path_safety import validate_windows_parts
from yaml import YAMLError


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


def nonmame_collection_id(category, name):
    """Encode the category and stable DAT identity as an unambiguous JSON key."""
    return json.dumps(
        [category, normalise_nonmame_entry_name(name)], ensure_ascii=False
    )


def parse_nonmame_download_mappings(nonmame_yaml, *, config=None):
    """Parse selected NonMAME download mappings."""
    if config is None:
        config = load_yaml(nonmame_yaml)
    if not isinstance(config, dict) or "download" not in config:
        raise NonMameDeploymentError("Invalid or missing NonMAME download mapping.")
    return nonmame_selection_mapping(config["download"])


def nonmame_selection_mapping(section):
    if section is None or section == []:
        return {}
    if not isinstance(section, dict):
        raise NonMameDeploymentError("Invalid NonMAME selection mapping.")
    return remove_metadata_keys(section)


def flatten_download_mappings(grouped):
    """Preserve selections using category and DAT name together."""
    selected = {}
    identities = set()

    for category, entries in grouped.items():
        if not isinstance(category, str) or not category or not isinstance(entries, dict):
            raise NonMameDeploymentError(f"Invalid NonMAME category: {category}")
        for name, destination in entries.items():
            if not isinstance(name, str) or not name or not isinstance(destination, str):
                raise NonMameDeploymentError(f"Invalid NonMAME selection: {category} / {name}")
            identity = nonmame_collection_id(category, name)
            if identity in identities:
                raise NonMameDeploymentError(
                    f"Duplicate stable NonMAME selection: {category} / {name}"
                )
            identities.add(identity)
            selected[(category, name)] = {
                "category": category,
                "destination": destination,
            }

    return selected


def load_nonmame_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def inventory_entries_by_name(inventory):
    """Index unique stable identities; never silently select an ambiguous version."""
    items = inventory.get("entries") if isinstance(inventory, dict) else None
    if not isinstance(items, list):
        raise NonMameDeploymentError("Invalid NonMAME inventory.")
    entries = {}
    for entry in items:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("category"), str)
            or not entry["category"]
            or not isinstance(entry.get("name"), str)
            or not entry["name"]
        ):
            raise NonMameDeploymentError("Invalid NonMAME inventory entry.")
        category = entry["category"]
        stable_name = normalise_nonmame_entry_name(entry["name"])
        key = (category, stable_name)
        if key in entries:
            raise NonMameDeploymentError(
                f"Ambiguous NonMAME inventory identity: {category} / {stable_name}"
            )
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


def prune_nonmame_archive_folder(archive_folder, keep_versions, logger, *, protected_archive=None):
    """Prune old NonMAME ZIP versions from one stable archive folder."""
    if keep_versions == -1:
        return
    if keep_versions < 1:
        raise NonMameDeploymentError("Invalid NonMAME archive retention setting.")

    zip_files = sorted(
        (
            item
            for item in archive_folder.iterdir()
            if item.is_file() and item.suffix.lower() == ".zip"
        ),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )

    # Always retain the archive used by the verified deployment, even if
    # its modification time is older than another cached version.
    if protected_archive is not None:
        protected_archive = Path(protected_archive)
        if protected_archive not in zip_files:
            raise NonMameDeploymentError(
                f"Current NonMAME archive is missing: {protected_archive}"
            )
        zip_files.remove(protected_archive)
        zip_files.insert(0, protected_archive)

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

        filename = Path(unquote(urlparse(url).path)).name

        if not filename.lower().endswith(".zip"):
            filename = f"{safe_folder_name(name)}.zip"

        validate_windows_parts(filename)
        archive_folder.mkdir(parents=True, exist_ok=True)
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


def prepare_nonmame_manifest(selected, entries_by_name, archive_paths, root):
    """Describe the stable collection identities and actual acquired ZIP files."""
    manifest = new_manifest("nonmame", root)
    all_paths = []
    archives = {}
    for (category, name), selection in selected.items():
        stable_name = normalise_nonmame_entry_name(name)
        identity = nonmame_collection_id(category, name)
        entry = entries_by_name[(category, stable_name)]
        category_folder = safe_folder_name(category)
        if not category_folder:
            raise NonMameDeploymentError(f"Invalid NonMAME destination category: {category}")
        prefix = "/".join(
            [category_folder] + validate_destination(selection["destination"])
        )
        zip_path = archive_paths[(category, name)]
        files = inspect_zip(zip_path, destination=prefix)
        if not files:
            raise NonMameArchiveError(f"Archive contains no deployable files: {category} / {name}")
        manifest["collections"][identity] = {
            "version": entry["name"],
            "category": category,
            "name": stable_name,
            "files": files,
        }
        all_paths.extend(item["path"] for item in files)
        archives[identity] = (zip_path, prefix)

    validate_deployment_paths(all_paths)
    validate_manifest(manifest, "nonmame", root)
    return manifest, archives


def deploy_selected_nonmame_entries(project_root, sources_dir, state_dir, logger):
    """Acquire archives and deploy a verified ownership transaction."""
    try:
        return _deploy_selected_nonmame_entries(
            Path(project_root), sources_dir, state_dir, logger
        )
    except NonMameDownloadError as error:
        outcome, message = RESULT_NETWORK_FAILURE, "NonMAME archive download failed."
        details = str(error)
    except (NonMameArchiveError, ArchiveInspectionError) as error:
        outcome, message = RESULT_ARCHIVE_FAILURE, "NonMAME archive validation failed."
        details = str(error)
    except (
        NonMameDeploymentError, DeploymentManifestError, TransactionPreparationError,
        DeploymentJournalError, DeploymentPreflightError, DeploymentExecutionError,
        DeploymentRecoveryError, OSError, ValueError, YAMLError,
    ) as error:
        outcome = RESULT_DEPLOYMENT_FAILURE
        message = "NonMAME deployment could not be completed safely."
        details = str(error)

    logger.log(f"NonMAME deployment stopped: {details}")
    return SourceResult(
        source_name="nonmame", source_label="NonMAME", outcome=outcome,
        message=message, details=[details],
    )


def _deploy_selected_nonmame_entries(project_root, sources_dir, state_dir, logger):
    config_path = project_root / "config" / "config.yaml"
    nonmame_yaml = sources_dir / "nonmame.yaml"
    changes_yaml = sources_dir / "nonmame_changes.yaml"
    inventory_json = state_dir / "nonmame_inventory.json"
    archive_root = project_root / "data" / "archive" / "nonmame"

    config = load_nonmame_config(config_path)
    keep_versions = config["keep_versions"]
    if keep_versions != -1 and keep_versions < 1:
        raise NonMameDeploymentError("Invalid NonMAME archive retention setting.")

    parent = Path(config["datroot_parent"])
    root = validate_deployment_root(project_root, parent, config["nonmame_folder"])

    with deployment_lock(project_root, root) as transaction_root:
        require_no_unfinished_transactions(transaction_root)
        if changes_yaml.exists():
            raise NonMameDeploymentError("NonMAME review is pending.")

        raw = load_yaml(nonmame_yaml)
        selected = flatten_download_mappings(
            parse_nonmame_download_mappings(nonmame_yaml, config=raw)
        )
        if not selected:
            logger.log("No NonMAME DAT entries selected; retaining existing DATs.")
            return SourceResult(
                source_name="nonmame", source_label="NonMAME",
                outcome=RESULT_COMPLETED,
                message="No NonMAME DAT entries selected for processing.",
            )

        relative = manifest_path(project_root, "nonmame").relative_to(project_root)
        status, path = file_location(project_root, relative.as_posix())
        if status not in ("file", "missing"):
            raise NonMameDeploymentError(f"Unsafe ownership manifest: {path}")
        existing = load_manifest(project_root, "nonmame", root)
        for identity, collection in existing["collections"].items():
            category, name = collection.get("category"), collection.get("name")
            if (
                not isinstance(category, str) or not category
                or not isinstance(name, str) or not name
                or name != normalise_nonmame_entry_name(name)
                or identity != nonmame_collection_id(category, name)
            ):
                raise NonMameDeploymentError(f"Invalid NonMAME ownership identity: {identity}")

        inventory = load_nonmame_inventory(inventory_json)
        entries_by_name = inventory_entries_by_name(inventory)
        selected_ids = {
            nonmame_collection_id(category, name) for category, name in selected
        }
        skipped = flatten_download_mappings(nonmame_selection_mapping(raw.get("skip", {})))
        skipped_ids = {
            nonmame_collection_id(category, name) for category, name in skipped
        }
        if selected_ids & skipped_ids:
            raise NonMameDeploymentError("A stable collection appears in download and skip.")
        archive_folders = set()
        for (category, name), selection in selected.items():
            stable_name = normalise_nonmame_entry_name(name)
            entry = entries_by_name.get((category, stable_name))
            if entry is None or not isinstance(entry.get("url"), str) or not entry["url"]:
                raise NonMameDeploymentError(f"Selected entry not in current inventory: {category} / {name}")

            # Validate both generated archive components and the configured
            # DatRoot destination before attempting archive acquisition.
            category_folder = safe_folder_name(category)
            identity_folder = safe_folder_name(stable_name)
            validate_windows_parts(category_folder)
            validate_windows_parts(identity_folder)
            validate_destination(selection["destination"])
            archive_key = (category_folder.casefold(), identity_folder.casefold())
            if archive_key in archive_folders:
                raise NonMameDeploymentError("NonMAME archive folder collision.")
            archive_folders.add(archive_key)

        logger.report_progress(
            source="nonmame", phase="preparing_archives",
            message="Preparing selected NonMAME archive acquisition...",
        )
        archive_paths = obtain_selected_nonmame_archives(
            selected, entries_by_name, archive_root, logger
        )
        proposed, archives = prepare_nonmame_manifest(
            selected, entries_by_name, archive_paths, root
        )
        actions = build_deployment_plan(existing, proposed, "nonmame", root)

        for action in actions:
            logger.log(f"  {action['action']}: {action['path']}")
            if action["action"] == "conflict":
                raise NonMameDeploymentError(f"{action['path']}: {action['reason']}")

        removals = [action for action in actions if action["action"] in ("remove", "missing")]
        if removals:
            if not config["allow_datroot_cleanup"]:
                raise NonMameDeploymentError(
                    "Owned DAT removal requires safety.allow_datroot_cleanup."
                )
            for identity in {action["collection"] for action in removals} - selected_ids:
                collection = existing["collections"][identity]
                category, name = collection["category"], collection["name"]
                entry = entries_by_name.get((category, name))
                if (
                    identity not in skipped_ids
                    or entry is None
                    or not isinstance(entry.get("url"), str)
                    or not entry["url"]
                ):
                    raise NonMameDeploymentError(
                        f"No explicit deselection in current inventory: {category} / {name}"
                    )

        if (
            changes_yaml.exists()
            or load_yaml(nonmame_yaml) != raw
            or load_nonmame_config(config_path) != config
        ):
            raise NonMameDeploymentError("Configuration or review state changed during acquisition.")

        deploy_zip_transaction(
            project_root, "nonmame", root, parent,
            transaction_root, existing, proposed, actions, archives, logger,
            removals_approved=bool(removals),
        )

        # Only prune archives after a verified, successful deployment.
        total_entries = len(selected)
        logger.log(f"Applying NonMAME archive retention policy (keep_versions={keep_versions})")
        for index, (category, name) in enumerate(selected, start=1):
            logger.report_progress(
                source="nonmame", phase="pruning_archives",
                current=index - 1, total=total_entries,
                item=f"{category} / {name}",
                message=f"Checking archive retention {index}/{total_entries}: {category} / {name}",
            )
            archive_folder = archive_folder_for_entry(
                archive_root, category, normalise_nonmame_entry_name(name)
            )
            prune_nonmame_archive_folder(
                archive_folder, keep_versions, logger,
                protected_archive=archive_paths[(category, name)],
            )
            logger.report_progress(
                source="nonmame", phase="pruning_archives",
                current=index, total=total_entries,
                item=f"{category} / {name}",
                message=f"Archive retention checked: {category} / {name}",
            )

    return SourceResult(
        source_name="nonmame", source_label="NonMAME",
        outcome=RESULT_COMPLETED,
        message="NonMAME completed successfully.",
    )
