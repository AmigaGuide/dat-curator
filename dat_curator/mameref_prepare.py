"""Prepare MAME Reference Sets deployment ownership records.

Reads selected local ZIP archives without modifying DatRoot,
extracting files, or saving ownership manifests.
"""

from .archive_inspection import (
    ArchiveInspectionError,
    inspect_zip,
    validate_deployment_paths,
)
from .deployment_manifest import (
    new_manifest,
    validate_manifest,
)


class MameRefPreparationError(Exception):
    """Raised when a proposed deployment cannot be prepared safely."""


def prepare_mameref_manifest(
    selected,
    archive_paths,
    destination_root,
):
    """Describe the files a MAME Reference Sets run would deploy.

    selected:
        Mapping of collection names to dictionaries containing
        their configured relative 'destination'.

    archive_paths:
        Mapping of collection names to existing local ZIP paths.

    destination_root:
        Configured MAME Reference Sets DatRoot folder.

    Returns a validated, in-memory deployment manifest.
    """
    manifest = new_manifest("mameref", destination_root)
    all_paths = []

    for collection_name, selection in selected.items():
        if (
            not isinstance(collection_name, str)
            or not collection_name
        ):
            raise MameRefPreparationError(
                "Invalid MAME Reference Sets collection name."
            )

        if not isinstance(selection, dict):
            raise MameRefPreparationError(
                f"Invalid selection: {collection_name}"
            )

        if collection_name not in archive_paths:
            raise MameRefPreparationError(
                f"Missing archive for selected entry: {collection_name}"
            )

        try:
            files = inspect_zip(
                archive_paths[collection_name],
                destination=selection.get("destination"),
            )
        except ArchiveInspectionError as exc:
            raise MameRefPreparationError(
                f"Unable to prepare {collection_name}: {exc}"
            ) from exc

        if not files:
            raise MameRefPreparationError(
                f"Archive contains no deployable files: "
                f"{archive_paths[collection_name]}"
            )

        all_paths.extend(item["path"] for item in files)

        manifest["collections"][collection_name] = {
            "version": collection_name,
            "files": files,
        }

    try:
        validate_deployment_paths(all_paths)
    except ArchiveInspectionError as exc:
        raise MameRefPreparationError(
            f"Invalid combined deployment: {exc}"
        ) from exc

    validate_manifest(
        manifest,
        "mameref",
        destination_root,
    )

    return manifest
