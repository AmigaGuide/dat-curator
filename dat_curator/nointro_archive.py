import hashlib
import re
import shutil
import zipfile
import os
import tempfile
import stat
from datetime import date, datetime
from pathlib import Path

from .archive_inspection import ArchiveInspectionError, zip_deployment_members
from .path_safety import validate_windows_parts


LOVE_PACK_DATE_PATTERN = re.compile(
    r"\((\d{4}-\d{2}-\d{2})\)\.zip$",
    re.IGNORECASE,
)


class NointroArchiveError(Exception):
    """Raised when a Love Pack cannot be archived safely."""


def require_archive_path(path: Path, *, directory=False, missing_ok=False):
    """Reject linked, reparse-point and non-ordinary archive paths."""
    for parent in (*reversed(path.parents), path):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            if missing_ok:
                return False
            raise NointroArchiveError(f"Archive path is missing: {parent}")
        reject_linked_archive_path(parent)
        expected_directory = parent != path or directory
        if not (stat.S_ISDIR(info.st_mode) if expected_directory else stat.S_ISREG(info.st_mode)):
            raise NointroArchiveError(f"Unsafe archive path: {parent}")
    return True


def ensure_nointro_incoming_folder(project_root: Path) -> Path:
    """Prepare the Love Pack inbox and a non-destructive filename-only hint."""
    incoming_dir = project_root / "data" / "incoming" / "nointro"
    require_archive_path(incoming_dir, directory=True, missing_ok=True)
    incoming_dir.mkdir(parents=True, exist_ok=True)
    require_archive_path(incoming_dir, directory=True)

    hint = incoming_dir / "Place No-Intro Love Pack ZIPs in this folder.txt"
    try:
        # Exclusive creation: preserve any existing object or user content.
        with hint.open("xb"):
            pass
    except OSError:
        # The hint is optional; its absence must not block Love Pack handling.
        pass

    return incoming_dir


def love_pack_archive_date(path: Path) -> str:
    """Extract and validate the date in a Love Pack ZIP filename."""
    match = LOVE_PACK_DATE_PATTERN.search(path.name)

    if not match:
        raise NointroArchiveError(
            f"Love Pack filename has no recognised date: {path.name}"
        )

    version = match.group(1)

    try:
        date.fromisoformat(version)
    except ValueError as error:
        raise NointroArchiveError(
            f"Invalid Love Pack date: {path.name}"
        ) from error

    return version


def file_sha256(path: Path) -> str:
    """Calculate a file's SHA-256 digest."""
    digest = hashlib.sha256()

    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def validate_love_pack(path: Path) -> None:
    """Check that a Love Pack is readable and contains DAT files."""
    require_archive_path(path)
    try:
        with zipfile.ZipFile(path) as archive:
            zip_deployment_members(archive)
            if not any(
                member.filename.lower().endswith(".dat")
                and not member.is_dir()
                for member in archive.infolist()
            ):
                raise NointroArchiveError(
                    f"Love Pack contains no DAT files: {path.name}"
                )

            damaged_member = archive.testzip()

            if damaged_member:
                raise NointroArchiveError(
                    f"Love Pack contains a damaged member: {damaged_member}"
                )

    except (zipfile.BadZipFile, OSError, RuntimeError, ArchiveInspectionError) as error:
        raise NointroArchiveError(
            f"Unable to validate Love Pack: {path.name}"
        ) from error


def ingest_love_pack(path: Path, archive_root: Path) -> Path:
    """Move a validated Love Pack into its permanent dated archive."""
    version = love_pack_archive_date(path)
    validate_love_pack(path)

    destination = archive_root / version / path.name

    if require_archive_path(destination, missing_ok=True):
        if file_sha256(path) == file_sha256(destination):
            # An identical archive is already safely stored.
            path.unlink()
            return destination

        raise NointroArchiveError(
            "A different Love Pack already exists at the destination: "
            f"{destination}"
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    require_archive_path(destination.parent, directory=True)

    shutil.move(str(path), str(destination))

    return destination


def find_archived_love_packs(archive_root: Path) -> list[Path]:
    """Find Love Packs without following linked archive paths."""
    if not require_archive_path(archive_root, directory=True, missing_ok=True):
        return []

    reject_linked_archive_path(archive_root)

    if not archive_root.is_dir():
        return []

    love_packs = []

    for version_dir in sorted(archive_root.iterdir()):
        reject_linked_archive_path(version_dir)

        if not version_dir.is_dir():
            continue

        for path in sorted(version_dir.iterdir()):
            reject_linked_archive_path(path)

            if not path.is_file():
                continue

            if not (
                path.name.startswith("No-Intro Love Pack")
                and path.suffix.casefold() == ".zip"
            ):
                continue

            try:
                version = love_pack_archive_date(path)
            except NointroArchiveError:
                continue

            if version_dir.name != version:
                continue

            love_packs.append(path)

    return sorted(
        love_packs,
        key=lambda path: (
            love_pack_archive_date(path),
            path.name.casefold(),
        ),
        reverse=True,
    )


def plan_love_pack_pruning(
    archive_root: Path,
    keep_versions: int,
    protected_names: set[str],
) -> list[Path]:
    """Identify Love Pack ZIPs eligible for removal.

    This function is read-only. It never deletes files.
    """
    if not isinstance(keep_versions, int) or isinstance(keep_versions, bool):
        raise ValueError("keep_versions must be an integer.")

    if keep_versions == 0 or keep_versions < -1:
        raise ValueError(
            "keep_versions must be -1 or a positive integer."
        )

    if keep_versions == -1:
        return []

    love_packs = find_archived_love_packs(archive_root)

    # Count distinct publication dates, not individual ZIP files.
    versions = sorted(
        {love_pack_archive_date(path) for path in love_packs},
        reverse=True,
    )

    retained_versions = set(versions[:keep_versions])

    return [
        path
        for path in love_packs
        if love_pack_archive_date(path) not in retained_versions
        and path.name not in protected_names
    ]


def prune_archived_love_packs(
    archive_root: Path,
    keep_versions: int,
    protected_names: set[str],
    logger,
) -> list[Path]:
    """Remove eligible Love Packs after filesystem safety checks."""
    candidates = plan_love_pack_pruning(
        archive_root=archive_root,
        keep_versions=keep_versions,
        protected_names=protected_names,
    )

    if not candidates:
        logger.log("No-Intro Love Pack pruning: nothing to remove.")
        return []

    root_absolute = Path(os.path.abspath(archive_root))

    # Validate all candidates before deleting any archive.
    for path in candidates:
        candidate_absolute = Path(os.path.abspath(path))

        try:
            relative = candidate_absolute.relative_to(root_absolute)
        except ValueError as error:
            raise NointroArchiveError(
                f"Love Pack path escapes archive root: {path}"
            ) from error

        if len(relative.parts) != 2:
            raise NointroArchiveError(
                f"Unexpected Love Pack archive structure: {path}"
            )

        if (
            path.name in protected_names
            or love_pack_archive_date(path) != path.parent.name
        ):
            raise NointroArchiveError(
                f"Love Pack is protected or incorrectly located: {path}"
            )

        for checked_path in (archive_root, path.parent, path):
            reject_linked_archive_path(checked_path)

        if not path.is_file():
            raise NointroArchiveError(
                f"Love Pack pruning candidate is missing: {path}"
            )

    removed = []

    for path in candidates:
        # Check again immediately before removing the file.
        for checked_path in (archive_root, path.parent, path):
            reject_linked_archive_path(checked_path)

        if not path.is_file():
            raise NointroArchiveError(
                f"Love Pack pruning candidate disappeared: {path}"
            )

        logger.log(f"No-Intro Love Pack pruning: removing {path}")

        path.unlink()
        removed.append(path)

        try:
            path.parent.rmdir()
        except OSError:
            # Preserve directories containing other files.
            pass

    logger.log(
        f"No-Intro Love Pack pruning: removed {len(removed)} archive(s)."
    )

    return removed


def normalise_supplemental_version(version: str) -> str:
    """Normalise a supplemental release version for archive storage.

    Supports date-only and timestamped releases without combining
    distinct releases published on the same day.
    """
    if not isinstance(version, str):
        raise NointroArchiveError(
            "Supplemental version must be a string."
        )

    if re.fullmatch(r"\d{8}", version):
        version = (
            f"{version[:4]}-{version[4:6]}-{version[6:]}"
        )

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", version):
        try:
            return date.fromisoformat(version).isoformat()
        except ValueError as error:
            raise NointroArchiveError(
                f"Invalid supplemental date: {version}"
            ) from error

    timestamp = version.replace("_", " ", 1)

    if re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}",
        timestamp,
    ):
        try:
            parsed = datetime.strptime(
                timestamp,
                "%Y-%m-%d %H-%M-%S",
            )
        except ValueError as error:
            raise NointroArchiveError(
                f"Invalid supplemental timestamp: {version}"
            ) from error

        return parsed.strftime("%Y-%m-%d_%H-%M-%S")

    raise NointroArchiveError(
        f"Unrecognised supplemental version: {version}"
    )


def supplemental_archive_folder(
    archive_root: Path,
    entry: dict,
) -> Path:
    """Determine the archive folder for a supplemental DAT."""
    subcategory = entry.get("subcategory")
    system_name = entry.get("system_name")
    version = entry.get("version")

    if not all(
        isinstance(value, str) and value.strip()
        for value in (subcategory, system_name, version)
    ):
        raise NointroArchiveError(
            "Supplemental DAT requires a subcategory, "
            "system name and version."
        )

    version = normalise_supplemental_version(version)

    for value in (subcategory, system_name):
        try:
            if len(validate_windows_parts(value)) != 1:
                raise ValueError("Expected one filename component.")
        except ValueError as error:
            raise NointroArchiveError(f"Unsafe supplemental archive path component: {value}") from error

    return (
        archive_root
        / subcategory
        / system_name
        / version
    )


def find_archived_supplemental(
    archive_root: Path,
    entry: dict,
) -> Path | None:
    """Locate a previously archived supplemental DAT version.

    This function is read-only and performs no network requests.
    """
    version_folder = supplemental_archive_folder(
        archive_root,
        entry,
    )

    if not require_archive_path(version_folder, directory=True, missing_ok=True):
        return None

    candidates = []
    for path in sorted(version_folder.iterdir()):
        if path.suffix.casefold() in (".zip", ".dat", ".xml"):
            require_archive_path(path)
            validate_windows_parts(path.name)
            candidates.append(path)

    if not candidates:
        return None

    if len(candidates) > 1:
        filenames = ", ".join(path.name for path in candidates)

        raise NointroArchiveError(
            "Multiple supplemental archive files found for "
            f"{entry.get('system_name')} "
            f"({entry.get('version')}): {filenames}"
        )

    return candidates[0]


def validate_archived_supplemental(path: Path) -> None:
    """Validate a supplemental DAT or ZIP before reuse.

    Raises NointroArchiveError if the file is unusable.
    Does not modify the archive.
    """
    require_archive_path(path)

    suffix = path.suffix.casefold()

    if suffix == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
                zip_deployment_members(archive, flat_dat=True)
                dat_members = [
                    member
                    for member in archive.infolist()
                    if not member.is_dir()
                    and Path(member.filename).suffix.casefold()
                    in (".dat", ".xml")
                ]

                if len(dat_members) != 1:
                    raise NointroArchiveError(
                        "Supplemental ZIP must contain exactly "
                        f"one DAT/XML file: {path.name}"
                    )

                if dat_members[0].file_size == 0:
                    raise NointroArchiveError(
                        f"Supplemental ZIP contains an empty DAT: {path.name}"
                    )

                with archive.open(dat_members[0]) as source:
                    header = source.read(4096)

                header = header.removeprefix(b"\xef\xbb\xbf").lstrip().lower()

                if (
                    header.startswith(b"<!doctype html")
                    or header.startswith(b"<html")
                ):
                    raise NointroArchiveError(
                        "Supplemental ZIP contains an HTML page "
                        f"instead of DAT/XML content: {path.name}"
                    )

                damaged_member = archive.testzip()

                if damaged_member:
                    raise NointroArchiveError(
                        "Supplemental ZIP integrity check failed: "
                        f"{damaged_member}"
                    )

        except (zipfile.BadZipFile, OSError, RuntimeError, ArchiveInspectionError) as error:
            raise NointroArchiveError(
                f"Unable to validate supplemental ZIP: {path.name}"
            ) from error

    elif suffix in (".dat", ".xml"):
        if path.stat().st_size == 0:
            raise NointroArchiveError(
                f"Supplemental DAT/XML is empty: {path.name}"
            )

        # A server may return an HTML Terms or error page
        # instead of the requested DAT.
        with path.open("rb") as source:
            header = source.read(4096)

        # Ignore a UTF-8 BOM and leading whitespace.
        header = header.removeprefix(b"\xef\xbb\xbf").lstrip()
        header = header.lower()

        if (
            header.startswith(b"<!doctype html")
            or header.startswith(b"<html")
        ):
            raise NointroArchiveError(
                "Supplemental download appears to contain "
                f"an HTML page rather than DAT/XML content: {path.name}"
            )

    else:
        raise NointroArchiveError(
            f"Unsupported supplemental archive format: {path.name}"
        )


def acquire_supplemental(
    archive_root: Path,
    entry: dict,
    download,
) -> tuple[Path, bool]:
    """Obtain a supplemental DAT, reusing a valid archived version.

    download is a callable returning (filename, payload_bytes).

    Returns:
        (archive_path, downloaded_now)
    """
    existing = find_archived_supplemental(archive_root, entry)

    if existing is not None:
        validate_archived_supplemental(existing)
        return existing, False

    # Only request a download when this version is absent.
    filename, payload = download(entry)

    if not isinstance(filename, str) or not filename:
        raise NointroArchiveError(
            "Supplemental download has no valid filename."
        )

    if (
        filename in (".", "..")
        or any(char in filename for char in '<>:"/\\|?*')
        or filename.endswith((".", " "))
        or Path(filename).suffix.casefold()
        not in (".zip", ".dat", ".xml")
    ):
        raise NointroArchiveError(
            f"Unsafe supplemental download filename: {filename}"
        )

    try:
        if len(validate_windows_parts(filename)) != 1:
            raise ValueError("Expected one filename component.")
    except ValueError as error:
        raise NointroArchiveError(f"Unsafe supplemental filename: {filename}") from error

    if not isinstance(payload, bytes) or not payload:
        raise NointroArchiveError(
            "Supplemental download returned no valid content."
        )

    folder = supplemental_archive_folder(archive_root, entry)
    require_archive_path(folder, directory=True, missing_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    require_archive_path(folder, directory=True)

    destination = folder / filename
    temporary = None

    try:
        # Use the correct extension so the existing validator
        # recognises the temporary file's format.
        with tempfile.NamedTemporaryFile(
            mode="wb",
            suffix=Path(filename).suffix,
            prefix=".download-",
            dir=folder,
            delete=False,
        ) as target:
            temporary = Path(target.name)
            target.write(payload)

        validate_archived_supplemental(temporary)

        # Never overwrite a previously archived file.
        if require_archive_path(destination, missing_ok=True):
            raise NointroArchiveError(
                f"Supplemental archive destination already exists: {destination}"
            )

        # Move the validated file into its permanent location.
        os.rename(temporary, destination)
        temporary = None

        return destination, True

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def reject_linked_archive_path(path: Path) -> None:
    """Reject symbolic links and Windows reparse points.

    Archive pruning must not traverse linked directories or
    accept linked files as pruning candidates.
    """
    if path.is_symlink():
        raise NointroArchiveError(
            f"Linked archive path is not permitted: {path}"
        )

    # On Windows, junctions and other reparse points may
    # not be reported by Path.is_symlink().
    attributes = getattr(
        path.lstat(),
        "st_file_attributes",
        0,
    )

    reparse_flag = getattr(
        stat,
        "FILE_ATTRIBUTE_REPARSE_POINT",
        0,
    )

    if reparse_flag and attributes & reparse_flag:
        raise NointroArchiveError(
            f"Windows reparse point in archive: {path}"
        )


def plan_supplemental_pruning(
    archive_root: Path,
    keep_versions: int,
    protected_paths: set[Path],
) -> list[Path]:
    """Identify older supplemental archives eligible for removal.

    Retention is calculated independently for each
    (subcategory, system_name) pair.

    Rejects linked archive paths and never deletes files.
    """
    if (
        not isinstance(keep_versions, int)
        or isinstance(keep_versions, bool)
    ):
        raise ValueError("keep_versions must be an integer.")

    if keep_versions == 0 or keep_versions < -1:
        raise ValueError(
            "keep_versions must be -1 or a positive integer."
        )

    if keep_versions == -1:
        return []

    # A missing archive root is normal on first use.
    # A broken symbolic link must not be mistaken for one.
    if not archive_root.exists() and not archive_root.is_symlink():
        return []

    reject_linked_archive_path(archive_root)

    if not archive_root.is_dir():
        return []

    candidates = []

    for subcategory_dir in sorted(archive_root.iterdir()):
        reject_linked_archive_path(subcategory_dir)

        if not subcategory_dir.is_dir():
            continue

        for system_dir in sorted(subcategory_dir.iterdir()):
            reject_linked_archive_path(system_dir)

            if not system_dir.is_dir():
                continue

            archives_by_version = {}

            for version_dir in sorted(system_dir.iterdir()):
                reject_linked_archive_path(version_dir)

                if not version_dir.is_dir():
                    continue

                version = version_dir.name

                try:
                    if normalise_supplemental_version(version) != version:
                        continue
                except NointroArchiveError:
                    continue

                files = []

                for path in version_dir.iterdir():
                    reject_linked_archive_path(path)

                    if (
                        path.is_file()
                        and path.suffix.casefold()
                        in (".zip", ".dat", ".xml")
                    ):
                        files.append(path)

                files.sort()

                if len(files) > 1:
                    raise NointroArchiveError(
                        "Multiple supplemental archives found for "
                        f"{system_dir.name} ({version})."
                    )

                if files:
                    archives_by_version[version] = files[0]

            # Each supplemental system has its own retention limit.
            retained = set(
                sorted(archives_by_version, reverse=True)[
                    :keep_versions
                ]
            )

            for version, path in archives_by_version.items():
                if version in retained:
                    continue

                if path in protected_paths:
                    continue

                candidates.append(path)

    return sorted(candidates)


def prune_archived_supplementals(
    archive_root: Path,
    keep_versions: int,
    protected_paths: set[Path],
    logger,
) -> list[Path]:
    """Remove eligible older supplemental DAT archives.

    Retention is calculated independently per system.
    Archive paths are checked again immediately before deletion.

    The caller must ensure deployment and inventory review
    have completed successfully.
    """
    candidates = plan_supplemental_pruning(
        archive_root=archive_root,
        keep_versions=keep_versions,
        protected_paths=protected_paths,
    )

    if not candidates:
        logger.log(
            "No-Intro supplemental pruning: nothing to remove."
        )
        return []

    # Confirm every candidate has the expected location:
    # archive_root / subcategory / system / version / filename.
    # Validate all candidates before removing the first file.
    root_absolute = Path(os.path.abspath(archive_root))

    for path in candidates:
        candidate_absolute = Path(os.path.abspath(path))

        try:
            relative = candidate_absolute.relative_to(root_absolute)
        except ValueError as error:
            raise NointroArchiveError(
                f"Supplemental pruning path escapes archive root: {path}"
            ) from error

        if len(relative.parts) != 4:
            raise NointroArchiveError(
                f"Unexpected supplemental archive structure: {path}"
            )

        if path in protected_paths:
            raise NointroArchiveError(
                f"Protected supplemental archive selected for pruning: {path}"
            )

        for checked_path in (
            archive_root,
            path.parent.parent.parent,
            path.parent.parent,
            path.parent,
            path,
        ):
            reject_linked_archive_path(checked_path)

        if not path.is_file():
            raise NointroArchiveError(
                f"Supplemental pruning candidate is missing: {path}"
            )

    removed = []

    for path in candidates:
        # Repeat the link checks immediately before deletion.
        for checked_path in (
            archive_root,
            path.parent.parent.parent,
            path.parent.parent,
            path.parent,
            path,
        ):
            reject_linked_archive_path(checked_path)

        if not path.is_file():
            raise NointroArchiveError(
                f"Supplemental pruning candidate disappeared: {path}"
            )

        logger.log(
            f"No-Intro supplemental pruning: removing {path}"
        )

        path.unlink()
        removed.append(path)

        # Only remove directories which are now empty.
        for directory in (
            path.parent,
            path.parent.parent,
            path.parent.parent.parent,
        ):
            try:
                directory.rmdir()
            except OSError:
                # Directory contains other files or folders.
                pass

    logger.log(
        "No-Intro supplemental pruning: removed "
        f"{len(removed)} archive(s)."
    )

    return removed
