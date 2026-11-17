import hashlib
import re
import shutil
import zipfile
from datetime import date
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
