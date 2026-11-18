import hashlib
import re
import shutil
import zipfile
import os
import tempfile
from datetime import date, datetime
from pathlib import Path


LOVE_PACK_DATE_PATTERN = re.compile(
    r"\((\d{4}-\d{2}-\d{2})\)\.zip$",
    re.IGNORECASE,
)


class NointroArchiveError(Exception):
    """Raised when a Love Pack cannot be archived safely."""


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
    try:
        with zipfile.ZipFile(path) as archive:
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

    except (zipfile.BadZipFile, OSError, RuntimeError) as error:
        raise NointroArchiveError(
            f"Unable to validate Love Pack: {path.name}"
        ) from error


def ingest_love_pack(path: Path, archive_root: Path) -> Path:
    """Move a validated Love Pack into its permanent dated archive."""
    version = love_pack_archive_date(path)
    validate_love_pack(path)

    destination = archive_root / version / path.name

    if destination.exists():
        if file_sha256(path) == file_sha256(destination):
            # An identical archive is already safely stored.
            path.unlink()
            return destination

        raise NointroArchiveError(
            "A different Love Pack already exists at the destination: "
            f"{destination}"
        )

    destination.parent.mkdir(parents=True, exist_ok=True)

    shutil.move(str(path), str(destination))

    return destination


def find_archived_love_packs(archive_root: Path) -> list[Path]:
    """Return archived Love Packs, newest publication date first."""
    love_packs = []

    if not archive_root.exists():
        return love_packs

    for path in archive_root.glob("*/No-Intro Love Pack*.zip"):
        try:
            version = love_pack_archive_date(path)
        except NointroArchiveError:
            continue

        # Only accept archives in their correctly dated directory.
        if path.parent.name != version:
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
    """Prune unprotected older Love Packs.

    The caller must ensure inventory review is complete before pruning.
    """
    candidates = plan_love_pack_pruning(
        archive_root=archive_root,
        keep_versions=keep_versions,
        protected_names=protected_names,
    )

    if not candidates:
        logger.log("No-Intro Love Pack pruning: nothing to remove.")
        return []

    removed = []

    for path in candidates:
        logger.log(f"No-Intro Love Pack pruning: removing {path}")

        path.unlink()
        removed.append(path)

        # Remove the dated directory if it is now empty.
        try:
            path.parent.rmdir()
        except OSError:
            # Another archive may still exist in this directory.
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
        if (
            value in (".", "..")
            or any(char in value for char in '<>:"/\\|?*')
            or value.endswith((".", " "))
        ):
            raise NointroArchiveError(
                f"Unsafe supplemental archive path component: {value}"
            )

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

    if not version_folder.is_dir():
        return None

    candidates = sorted(
        path
        for path in version_folder.iterdir()
        if path.is_file()
        and path.suffix.casefold() in (".zip", ".dat", ".xml")
    )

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
    if not path.is_file():
        raise NointroArchiveError(
            f"Supplemental archive does not exist: {path}"
        )

    suffix = path.suffix.casefold()

    if suffix == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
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

        except (zipfile.BadZipFile, OSError, RuntimeError) as error:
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

    if not isinstance(payload, bytes) or not payload:
        raise NointroArchiveError(
            "Supplemental download returned no valid content."
        )

    folder = supplemental_archive_folder(archive_root, entry)
    folder.mkdir(parents=True, exist_ok=True)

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
        if destination.exists():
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


def plan_supplemental_pruning(
    archive_root: Path,
    keep_versions: int,
    protected_paths: set[Path],
) -> list[Path]:
    """Identify older supplemental archives eligible for removal.

    Retention is calculated independently for each
    (subcategory, system_name) pair.

    This function is read-only and never deletes files.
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

    if keep_versions == -1 or not archive_root.is_dir():
        return []

    candidates = []

    for subcategory_dir in sorted(archive_root.iterdir()):
        if not subcategory_dir.is_dir():
            continue

        for system_dir in sorted(subcategory_dir.iterdir()):
            if not system_dir.is_dir():
                continue

            archives_by_version = {}

            for version_dir in system_dir.iterdir():
                if not version_dir.is_dir():
                    continue

                version = version_dir.name

                try:
                    if normalise_supplemental_version(version) != version:
                        continue
                except NointroArchiveError:
                    continue

                files = sorted(
                    path
                    for path in version_dir.iterdir()
                    if path.is_file()
                    and path.suffix.casefold()
                    in (".zip", ".dat", ".xml")
                )

                if len(files) > 1:
                    raise NointroArchiveError(
                        "Multiple supplemental archives found for "
                        f"{system_dir.name} ({version})."
                    )

                if files:
                    archives_by_version[version] = files[0]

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
    The caller must ensure deployment and inventory review
    have completed successfully before invoking this function.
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

    removed = []

    for path in candidates:
        logger.log(
            f"No-Intro supplemental pruning: removing {path}"
        )

        path.unlink()
        removed.append(path)

        # Remove the version folder only when empty.
        try:
            path.parent.rmdir()
        except OSError:
            # Preserve directories containing other files.
            pass

        # Remove the system folder only when empty.
        try:
            path.parent.parent.rmdir()
        except OSError:
            pass

        # Remove the subcategory folder only when empty.
        try:
            path.parent.parent.parent.rmdir()
        except OSError:
            pass

    logger.log(
        "No-Intro supplemental pruning: removed "
        f"{len(removed)} archive(s)."
    )

    return removed
