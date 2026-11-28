"""Read and write DatRoot deployment ownership manifests.

This module does not deploy, replace or delete DAT files.
"""

import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath


SCHEMA = "dat-curator.deployment.v1"

SOURCES = {
    "redump",
    "nointro",
    "mame",
    "mameref",
    "hbmame",
    "nonmame",
    "teknoparrot",
}


class DeploymentManifestError(Exception):
    """Raised when a deployment manifest is invalid or unsafe."""


def manifest_path(project_root, source):
    """Return the state-file path for a supported DAT source."""
    if source not in SOURCES:
        raise DeploymentManifestError(
            f"Unsupported deployment source: {source}"
        )

    return (
        Path(project_root)
        / "data"
        / "state"
        / "deployment"
        / f"{source}.json"
    )


def normalise_root(root):
    """Return a normalised absolute deployment-root path."""
    return str(Path(root).resolve())


def validate_relative_path(value):
    """Validate a DAT destination path stored relative to its root."""
    if not isinstance(value, str) or not value:
        raise DeploymentManifestError("Invalid deployed file path.")

    if "\\" in value or "\x00" in value or ":" in value:
        raise DeploymentManifestError(
            f"Invalid deployed file path: {value!r}"
        )

    path = PurePosixPath(value)

    if (
        path.is_absolute()
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise DeploymentManifestError(
            f"Unsafe deployed file path: {value!r}"
        )

    return value


def new_manifest(source, destination_root):
    """Create an empty manifest without writing it to disk."""
    if source not in SOURCES:
        raise DeploymentManifestError(
            f"Unsupported deployment source: {source}"
        )

    return {
        "schema": SCHEMA,
        "source": source,
        "destination_root": normalise_root(destination_root),
        "collections": {},
    }


def validate_manifest(manifest, source, destination_root):
    """Validate structure, source identity and destination identity."""
    if not isinstance(manifest, dict):
        raise DeploymentManifestError(
            "Deployment manifest must contain a JSON object."
        )

    if manifest.get("schema") != SCHEMA:
        raise DeploymentManifestError(
            "Unrecognised deployment manifest schema."
        )

    if manifest.get("source") != source:
        raise DeploymentManifestError(
            "Deployment manifest belongs to a different source."
        )

    expected_root = normalise_root(destination_root)

    if manifest.get("destination_root") != expected_root:
        raise DeploymentManifestError(
            "Deployment destination differs from the recorded root."
        )

    collections = manifest.get("collections")

    if not isinstance(collections, dict):
        raise DeploymentManifestError(
            "Deployment collections must be a JSON object."
        )

    owned_paths = set()

    for collection_id, collection in collections.items():
        if not isinstance(collection_id, str) or not collection_id:
            raise DeploymentManifestError(
                "Invalid deployment collection identity."
            )

        if not isinstance(collection, dict):
            raise DeploymentManifestError(
                f"Invalid deployment collection: {collection_id}"
            )

        if not isinstance(collection.get("version"), str):
            raise DeploymentManifestError(
                f"Missing collection version: {collection_id}"
            )

        files = collection.get("files")

        if not isinstance(files, list):
            raise DeploymentManifestError(
                f"Invalid file list: {collection_id}"
            )

        for item in files:
            if not isinstance(item, dict):
                raise DeploymentManifestError(
                    f"Invalid file record: {collection_id}"
                )

            relative_path = validate_relative_path(
                item.get("path")
            )

            if relative_path.casefold() in owned_paths:
                raise DeploymentManifestError(
                    f"Duplicate owned file path: {relative_path}"
                )

            owned_paths.add(relative_path.casefold())

            size = item.get("size")

            if type(size) is not int or size < 0:
                raise DeploymentManifestError(
                    f"Invalid deployed file size: {relative_path}"
                )

            digest = item.get("sha256")

            if (
                not isinstance(digest, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", digest) is None
            ):
                raise DeploymentManifestError(
                    f"Invalid SHA-256 hash: {relative_path}"
                )

    return manifest


def load_manifest(project_root, source, destination_root):
    """Load a manifest, or return an empty one if none exists."""
    path = manifest_path(project_root, source)

    if not path.exists():
        return new_manifest(source, destination_root)

    try:
        with path.open("r", encoding="utf-8") as file:
            manifest = json.load(file)
    except (OSError, ValueError) as exc:
        raise DeploymentManifestError(
            f"Unable to read deployment manifest: {path}"
        ) from exc

    return validate_manifest(
        manifest,
        source,
        destination_root,
    )


def save_manifest(project_root, source, destination_root, manifest):
    """Validate and atomically replace a source's manifest file."""
    validate_manifest(manifest, source, destination_root)

    path = manifest_path(project_root, source)
    path.parent.mkdir(parents=True, exist_ok=True)

    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{source}-",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)

            json.dump(manifest, file, indent=2, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())

        os.replace(temporary_path, path)

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
