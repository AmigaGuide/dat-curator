"""Shared validation for relative DAT deployment paths.

This module performs no filesystem operations and has no
dependencies on other dat-curator modules.
"""


class PathSafetyError(ValueError):
    """Raised when a proposed deployment path is invalid."""


RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

INVALID_WINDOWS_CHARACTERS = set('<>:"\\|?*')


def validate_windows_parts(value):
    """Validate a relative Windows deployment path.

    Paths must use forward slashes. Return the validated
    pathname components without modifying their spelling.
    """
    if not isinstance(value, str) or not value:
        raise PathSafetyError("Deployment path must be a non-empty string.")

    if value.startswith("/") or "\\" in value:
        raise PathSafetyError(
            f"Absolute or backslash-containing path: {value!r}"
        )

    parts = value.split("/")

    for part in parts:
        if part in ("", ".", ".."):
            raise PathSafetyError(
                f"Unsafe path component: {value!r}"
            )

        if part.endswith((" ", ".")):
            raise PathSafetyError(
                f"Trailing space or dot in path: {value!r}"
            )

        if any(
            character in INVALID_WINDOWS_CHARACTERS
            or ord(character) < 32
            for character in part
        ):
            raise PathSafetyError(
                f"Invalid Windows filename: {value!r}"
            )

        base_name = part.split(".", 1)[0].upper()

        if base_name in RESERVED_NAMES:
            raise PathSafetyError(
                f"Reserved Windows device name: {value!r}"
            )

    return parts
