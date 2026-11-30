import json
import re
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import __version__
from .utils import unquote_yaml_value
from .yaml_utils import load_yaml, remove_metadata_keys
from .archive_inspection import (
    ArchiveInspectionError, hash_zip_member, zip_deployment_members,
    validate_deployment_paths,
)
from .deployment_execute import (
    DeploymentExecutionError, validate_deployment_root, require_directory,
    ensure_safe_parents,
)
from .deployment_manifest import (
    DeploymentManifestError, load_manifest, manifest_path, new_manifest,
    validate_manifest,
)
from .deployment_plan import build_deployment_plan, file_location, file_sha256, matches_record
from .deployment_preflight import DeploymentPreflightError
from .deployment_transaction import (
    TransactionPreparationError, deployment_lock, copy_verified,
)
from .deployment_journal import DeploymentJournalError, require_no_unfinished_transactions
from .deployment_recovery import DeploymentRecoveryError, deploy_zip_transaction
from .path_safety import validate_windows_parts
from .result import (
    RESULT_COMPLETED, RESULT_REVIEW_REQUIRED, RESULT_DEPLOYMENT_FAILURE,
    RESULT_ARCHIVE_FAILURE, RESULT_NETWORK_FAILURE, SourceResult,
)
from yaml import YAMLError

FOLDERS = {"TeknoParrot Collection", "TeknoParrot Supplementary"}


class TeknoParrotDeploymentError(Exception):
    pass


class TeknoParrotDownloadError(TeknoParrotDeploymentError):
    pass


def teknoparrot_assets_by_type(assets, asset_type):
    return {
        name: asset
        for name, asset in assets.items()
        if asset.get("type") == asset_type
    }


def selection_folders(config, section):
    mapping = config.get(section, {})
    if mapping is None or mapping == []:
        return []
    if not isinstance(mapping, dict):
        raise TeknoParrotDeploymentError(f"Invalid {section} mapping.")
    folders = remove_metadata_keys(mapping).get("TeknoParrot", [])
    if folders is None:
        folders = []
    if (
        not isinstance(folders, list)
        or any(not isinstance(name, str) or name not in FOLDERS for name in folders)
        or len(folders) != len(set(folders))
    ):
        raise TeknoParrotDeploymentError(f"Invalid or duplicate {section} folders.")
    return folders


def parse_teknoparrot_download_mappings(teknoparrot_yaml):
    config = load_yaml(teknoparrot_yaml)
    return selection_folders(config, "download")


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


def load_teknoparrot_inventory(inventory_json):
    with inventory_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def assets_by_name(inventory):
    items = inventory.get("assets")
    if not isinstance(items, list):
        raise TeknoParrotDeploymentError("Invalid TeknoParrot inventory.")
    assets = {}
    for asset in items:
        if not isinstance(asset, dict):
            raise TeknoParrotDeploymentError("Invalid TeknoParrot asset.")
        name = asset.get("name")
        validate_windows_parts(name)
        if "/" in name or name.casefold() in {key.casefold() for key in assets}:
            raise TeknoParrotDeploymentError(f"Duplicate or unsafe asset: {name}")
        assets[name] = asset
    return assets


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


def download_zip(url, destination, logger=None, *, expected_size=None):
    """Download a TeknoParrot ZIP with structured byte progress."""
    encoded_url = encode_url_path(url)

    request = urllib.request.Request(
        encoded_url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    temp_destination = None

    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=".teknoparrot-", suffix=".part", delete=False
        ) as temporary:
            temp_destination = Path(temporary.name)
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

        if total_size is not None and downloaded != total_size:
            raise OSError("Incomplete TeknoParrot ZIP download.")
        if type(expected_size) is int and expected_size > 0 and downloaded != expected_size:
            raise ArchiveInspectionError("Downloaded ZIP size differs from release inventory.")
        with zipfile.ZipFile(temp_destination) as archive:
            if archive.testzip() is not None:
                raise ArchiveInspectionError("Downloaded TeknoParrot ZIP failed CRC verification.")
        if destination.exists() or destination.is_symlink():
            raise OSError(f"Archive destination appeared during download: {destination}")
        temp_destination.replace(destination)
    finally:
        if temp_destination is not None:
            temp_destination.unlink(missing_ok=True)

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
    seen = set()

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
        if not isinstance(url, str) or not url:
            raise TeknoParrotDeploymentError(
                f"Selected TeknoParrot asset has no download URL: {name}"
            )

        release_version = extract_release_version(name)
        logger.log(f"  Archive version: {release_version}")

        if release_version == "unknown":
            raise TeknoParrotDeploymentError(f"Unrecognised archive version: {name}")
        archive_folder = archive_root / release_version

        filename = Path(unquote(urlparse(url).path)).name
        if not filename.lower().endswith(".zip"):
            filename = name

        validate_windows_parts(filename)
        if filename.casefold() != name.casefold():
            raise TeknoParrotDeploymentError(f"Asset URL filename differs from inventory: {name}")
        destination = archive_folder / filename
        key = str(destination).casefold()
        if key in seen:
            raise TeknoParrotDeploymentError(f"Archive destination collision: {destination}")
        seen.add(key)
        ensure_safe_parents(archive_root, destination.relative_to(archive_root).as_posix())
        status, _ = file_location(archive_root, destination.relative_to(archive_root).as_posix())
        if status not in ("file", "missing"):
            raise TeknoParrotDeploymentError(f"Unsafe archive destination: {destination}")

        if status == "file":
            logger.log(f"  Status: skipped - already archived: {destination.name}")
        else:
            logger.log(f"  Status: downloading: {url}")

            try:
                download_zip(url, destination, logger, expected_size=asset.get("size"))
            except OSError as error:
                logger.log(f"  Status: failed - {error}")
                raise TeknoParrotDownloadError(
                    "TeknoParrot ZIP download failed. "
                    "Deployment skipped to avoid a partial update."
                ) from error

            logger.log(f"  Saved to: {destination}")

        size = asset.get("size")
        if type(size) is int and size > 0 and destination.stat().st_size != size:
            raise ArchiveInspectionError(f"ZIP size differs from release inventory: {name}")
        archive_paths[name] = destination

    return archive_paths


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


def prune_teknoparrot_archives(archive_root, keep_versions, logger, *, protected_versions=()):
    if keep_versions == -1:
        return
    version_folders = []
    for folder in archive_root.iterdir():
        if not teknoparrot_archive_sort_key(folder)[0]:
            continue
        try:
            require_directory(folder)
        except DeploymentExecutionError:
            continue
        version_folders.append(folder)
    version_folders.sort(key=teknoparrot_archive_sort_key, reverse=True)
    protected = [p for p in version_folders if p.name in protected_versions]
    remaining = [p for p in version_folders if p not in protected]
    for folder in remaining[max(0, keep_versions - len(protected)):]:
        shutil.rmtree(folder)
        logger.log(f"TeknoParrot archive pruning: removed {folder}")


def inspect_collection(zip_path, selected, root, version):
    """Validate the full archive; record DAT ownership and selected TXT handoffs."""
    manifest = new_manifest("teknoparrot", root)
    handoffs = []
    with zipfile.ZipFile(zip_path) as archive:
        members = zip_deployment_members(archive)
        if archive.testzip() is not None:
            raise ArchiveInspectionError(f"Corrupt TeknoParrot collection ZIP: {zip_path}")
        folders = {path.split("/")[0] for path, _ in members
                   if "/" in path and path.casefold().endswith(".dat")}
        for folder in folders:
            if folder.casefold() in {name.casefold() for name in FOLDERS} and folder not in FOLDERS:
                raise ArchiveInspectionError(f"Unexpected DAT folder spelling: {folder}")
        for folder in selected:
            if folder not in folders:
                raise ArchiveInspectionError(f"Selected DAT folder absent from release: {folder}")
            files = []
            for path, member in members:
                if path.startswith(folder + "/") and path.casefold().endswith(".dat"):
                    files.append({"path": path, **hash_zip_member(archive, member)})
            manifest["collections"][folder] = {
                "version": version, "files": files,
            }
        for path, member in members:
            if path.split("/")[0] in selected and path.casefold().endswith(".txt"):
                handoffs.append((zip_path, member.filename, Path(path).name,
                                 hash_zip_member(archive, member)))
    validate_deployment_paths(
        r["path"] for c in manifest["collections"].values() for r in c["files"]
    )
    validate_manifest(manifest, "teknoparrot", root)
    return manifest, folders, handoffs


def validate_tosort(project, datroot_parent, config):
    """Check the independent ToSort path; allow absent ordinary directories."""
    base = Path(config["tosort_folder"])
    if not base.is_absolute() or ".." in base.parts:
        raise TeknoParrotDeploymentError("Configure an absolute ToSort folder.")
    root = base.joinpath(*validate_windows_parts(config["teknoparrot_folder"]))
    for parent in (*reversed(root.parents), root):
        try:
            parent.lstat()
        except FileNotFoundError:
            break
        require_directory(parent)
    for protected in (datroot_parent, project / "data", project / "config"):
        identity = protected.resolve()
        target = root.resolve()
        if target.is_relative_to(identity) or identity.is_relative_to(target):
            raise TeknoParrotDeploymentError("ToSort overlaps DatRoot or project state.")
    return root


def create_tosort(root):
    parent = root
    while not parent.exists():
        parent = parent.parent
    require_directory(parent)
    if parent != root:
        ensure_safe_parents(parent, root.relative_to(parent).as_posix() + "/placeholder")
    require_directory(root)


def copy_handoff(root, filename, record, open_source, logger):
    """Leave every existing object untouched; reuse identical bytes or suffix."""
    validate_windows_parts(filename)
    stem, suffix = Path(filename).stem, Path(filename).suffix
    number = 0
    while True:
        require_directory(root)
        candidate = filename if number == 0 else f"{stem} ({number}){suffix}"
        validate_windows_parts(candidate)
        occupied = [p for p in root.iterdir() if p.name.casefold() == candidate.casefold()]
        if occupied:
            # No reads through links or other unsafe objects.
            if len(occupied) == 1:
                status, path = file_location(root, occupied[0].name)
                if status == "file" and matches_record(path, record):
                    logger.log(f"  ToSort already contains identical content: {path}")
                    return
            number += 1
            continue
        try:
            with open_source() as source:
                copy_verified(source, root / candidate, record)
        except FileExistsError:
            # File appeared before exclusive creation; re-evaluate the collision.
            continue
        logger.log(f"  ToSort copied: {root / candidate}")
        return


def deploy_selected_teknoparrot_entries(project_root, sources_dir, state_dir, logger):
    try:
        return _deploy_selected_teknoparrot_entries(
            Path(project_root), sources_dir, state_dir, logger
        )
    except TeknoParrotDownloadError as error:
        outcome = RESULT_NETWORK_FAILURE
        details = str(error)
    except (ArchiveInspectionError, zipfile.BadZipFile, EOFError) as error:
        outcome = RESULT_ARCHIVE_FAILURE
        details = str(error)
    except (
        TeknoParrotDeploymentError, DeploymentManifestError, TransactionPreparationError,
        DeploymentJournalError, DeploymentPreflightError, DeploymentExecutionError,
        DeploymentRecoveryError, OSError, ValueError, YAMLError, RuntimeError,
    ) as error:
        outcome = RESULT_DEPLOYMENT_FAILURE
        details = str(error)
    logger.log(f"TeknoParrot deployment stopped: {details}")
    return SourceResult("teknoparrot", "TeknoParrot", outcome,
                        "TeknoParrot deployment could not be completed safely.", [details])


def _deploy_selected_teknoparrot_entries(project, sources, state, logger):
    config_path = project / "config/config.yaml"
    yaml_path = sources / "teknoparrot.yaml"
    changes = sources / "teknoparrot_changes.yaml"
    inventory_path = state / "teknoparrot_inventory.json"
    archive_root = project / "data/archive/teknoparrot"
    config = load_teknoparrot_config(config_path)
    keep = load_keep_versions(config_path)
    if keep != -1 and keep < 1:
        raise TeknoParrotDeploymentError("Invalid archive retention setting.")
    parent = Path(config["datroot_parent"])
    root = validate_deployment_root(project, parent, config["teknoparrot_folder"])
    tosort = validate_tosort(project, parent, config)

    with deployment_lock(project, root) as transactions:
        require_no_unfinished_transactions(transactions)
        if changes.exists():
            return SourceResult("teknoparrot", "TeknoParrot", RESULT_REVIEW_REQUIRED,
                                "TeknoParrot review is pending.")
        raw = load_yaml(yaml_path)
        if not isinstance(raw, dict) or "download" not in raw:
            raise TeknoParrotDeploymentError("Invalid TeknoParrot selection mapping.")
        selected = selection_folders(raw, "download")
        skipped = selection_folders(raw, "skip")
        if set(selected) & set(skipped):
            raise TeknoParrotDeploymentError("Contradictory TeknoParrot folder selections.")
        if not selected:
            logger.log("No TeknoParrot folders selected; retaining existing DATs.")
            return SourceResult("teknoparrot", "TeknoParrot", RESULT_COMPLETED,
                                "No TeknoParrot folders selected.")
        inventory = load_teknoparrot_inventory(inventory_path)
        assets = assets_by_name(inventory)
        if any(a.get("type") not in ("dat", "pcsx2x6_extras") for a in assets.values()):
            return SourceResult("teknoparrot", "TeknoParrot", RESULT_REVIEW_REQUIRED,
                                "Unknown TeknoParrot release assets require review.")
        dat_assets = teknoparrot_assets_by_type(assets, "dat")
        if len(dat_assets) != 1:
            raise TeknoParrotDeploymentError("Expected one current TeknoParrot collection ZIP.")
        name = next(iter(dat_assets))
        version = extract_release_version(name)
        relative = manifest_path(project, "teknoparrot").relative_to(project).as_posix()
        status, path = file_location(project, relative)
        if status not in ("file", "missing"):
            raise TeknoParrotDeploymentError(f"Unsafe ownership manifest: {path}")
        existing = load_manifest(project, "teknoparrot", root)
        for folder, collection in existing["collections"].items():
            if folder not in FOLDERS or any(
                not r["path"].startswith(folder + "/") or not r["path"].casefold().endswith(".dat")
                for r in collection["files"]
            ):
                raise TeknoParrotDeploymentError(f"Invalid owned collection: {folder}")

        # Acquire every current recognised asset before touching either destination.
        ensure_safe_parents(project, archive_root.relative_to(project).as_posix() + "/placeholder")
        logger.report_progress(source="teknoparrot", phase="obtaining_archives",
                               message="Obtaining TeknoParrot release archives...")
        paths = obtain_selected_teknoparrot_archives(assets, assets, archive_root, logger)
        zip_path = paths[name]
        proposed, available, handoffs = inspect_collection(zip_path, selected, root, version)
        for extra_name in teknoparrot_assets_by_type(assets, "pcsx2x6_extras"):
            extra = paths[extra_name]
            with zipfile.ZipFile(extra) as archive:
                if archive.testzip() is not None:
                    raise ArchiveInspectionError(f"Corrupt extras ZIP: {extra}")
            handoffs.append((extra, None, extra.name,
                             {"size": extra.stat().st_size, "sha256": file_sha256(extra)}))
        actions = build_deployment_plan(existing, proposed, "teknoparrot", root)
        for action in actions:
            if action["action"] == "conflict":
                raise TeknoParrotDeploymentError(f"{action['path']}: {action['reason']}")
        removals = [a for a in actions if a["action"] in ("remove", "missing")]
        if removals:
            if not config["allow_datroot_cleanup"]:
                raise TeknoParrotDeploymentError("Owned DAT removal requires safety.allow_datroot_cleanup.")
            for folder in {a["collection"] for a in removals} - set(selected):
                if folder not in skipped or folder not in available:
                    raise TeknoParrotDeploymentError(f"No explicit deselection in current release: {folder}")
        if (changes.exists() or load_yaml(yaml_path) != raw
                or load_teknoparrot_inventory(inventory_path) != inventory
                or load_teknoparrot_config(config_path) != config
                or load_keep_versions(config_path) != keep):
            raise TeknoParrotDeploymentError("Configuration or inventory changed during acquisition.")
        validate_tosort(project, parent, config)
        deploy_zip_transaction(
            project, "teknoparrot", root, parent, transactions,
            existing, proposed, actions, {folder: (zip_path, "") for folder in selected},
            logger, removals_approved=bool(removals),
            dat_folders={folder: folder for folder in selected},
        )

        # DAT ownership is now committed. ToSort is a separate, append-only handoff.
        # A failure here can be retried without rewriting already committed DATs.
        if handoffs:
            create_tosort(validate_tosort(project, parent, config))
            logger.report_progress(source="teknoparrot", phase="copying_extras",
                                   message="Copying supporting files to ToSort...")
            for archive_path, member, filename, record in handoffs:
                if member is None:
                    copy_handoff(tosort, filename, record, lambda: archive_path.open("rb"), logger)
                else:
                    with zipfile.ZipFile(archive_path) as archive:
                        copy_handoff(tosort, filename, record, lambda: archive.open(member), logger)
        logger.report_progress(source="teknoparrot", phase="pruning_archives",
                               message="Applying TeknoParrot archive retention policy...")
        prune_teknoparrot_archives(archive_root, keep, logger,
                                  protected_versions={p.parent.name for p in paths.values()})
    return SourceResult("teknoparrot", "TeknoParrot", RESULT_COMPLETED,
                        "TeknoParrot completed successfully.")
