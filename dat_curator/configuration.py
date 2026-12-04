"""Shared global configuration readiness, repair and interactive CLI setup."""

from dataclasses import dataclass
import os
from pathlib import Path
import stat
import sys
import tempfile

import yaml

from .deployment_execute import (
    DeploymentExecutionError, require_directory, validate_deployment_root,
    validate_handoff_root,
)
from .path_safety import PathSafetyError, validate_windows_parts
from .paths import CONFIG_EXAMPLE_FILE, CONFIG_FILE, PROJECT_ROOT
from .utils import USER_EDITABLE_PATHS, get_nested_value, set_nested_value
from .yaml_utils import load_main_config, parse_main_config, save_yaml_atomic


SETUP_COMMAND = "python -m dat_curator setup"
SETUP_GUIDANCE = (
    "dat-curator creates its own source-specific subfolders in the configured "
    "destination locations as required.\n\n"
    "Empty source-specific folders within DatRoot are strongly recommended "
    "for a new installation. Existing DATs that dat-curator does not own "
    "will not be overwritten, updated or removed. However, existing DATs "
    "may remain alongside newly acquired versions, creating duplicate or "
    "outdated DATs. Existing filename conflicts may prevent deployment.\n\n"
    "Only verified, previously owned DATs are eligible for updates and, "
    "where explicitly permitted, removal. Files delivered to ToSort are "
    "added without overwriting or removing existing content. Automatic "
    "DatRoot cleanup is disabled by default."
)


@dataclass
class ConfigurationState:
    """An inspection result and the original bytes, if safely readable."""

    data: dict
    original: bytes | None
    issues: list[str]
    repairable: bool = True

    @property
    def ready(self):
        return not self.issues


def _valid_value(path, value):
    key = path[-1]
    if key == "keep_versions":
        return type(value) is int and (value == -1 or value >= 1)
    if key == "size_units":
        return isinstance(value, str) and value in ("binary", "decimal")
    if key in ("enabled", "check_supplemental_dats", "allow_datroot_cleanup"):
        return type(value) is bool
    if key in ("romset_folder", "bios_folder"):
        try:
            validate_windows_parts(value)
        except PathSafetyError:
            return False
        return True
    return isinstance(value, str) and bool(value.strip())


def _overlap(first, second):
    return first.is_relative_to(second) or second.is_relative_to(first)


def _destination(value, label, project, cleanup):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} has not been configured.")
    if value != value.strip() or any(ord(char) < 32 for char in value):
        raise ValueError(f"{label} contains invalid whitespace.")
    if "path/to" in value.replace("\\", "/").casefold():
        raise ValueError(f"{label} still contains a placeholder path.")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{label} must be an absolute path without '..'.")
    if cleanup is True and path == path.parent:
        raise ValueError(f"{label} cannot be a drive root when cleanup is enabled.")
    for directory in (*reversed(path.parents), path):
        require_directory(directory)
    identity = path.resolve()
    for protected in (project / "data", project / "config"):
        if _overlap(identity, protected.resolve()):
            raise ValueError(f"{label} overlaps project data or config.")
    return identity


def validate_configuration(data, project=PROJECT_ROOT):
    """Return all global configuration problems, without changing the filesystem."""
    issues = []
    for key in sorted(USER_EDITABLE_PATHS):
        if key[:1] == ("romvault",):
            continue
        if not _valid_value(key, get_nested_value(data, key)):
            issues.append(f"Missing or invalid {'.'.join(key)}.")

    cleanup = get_nested_value(data, ("safety", "allow_datroot_cleanup"))
    roots = {}
    for key, label in (("datroot_parent", "DatRoot parent"), ("tosort", "ToSort")):
        try:
            roots[key] = _destination(
                get_nested_value(data, ("romvault", key)), label, project, cleanup,
            )
        except (ValueError, OSError, RuntimeError, DeploymentExecutionError) as error:
            issues.append(f"{label}: {error}")

    parent, tosort = roots.get("datroot_parent"), roots.get("tosort")
    if parent is not None and tosort is not None and _overlap(parent, tosort):
        issues.append("DatRoot parent and ToSort folders must not overlap.")

    # Reuse the deployment engine's directory and relative-path checks.
    if parent is not None:
        source_roots = []
        for source in ("redump", "nointro", "mame", "mameref", "hbmame", "nonmame", "teknoparrot"):
            folder = get_nested_value(data, ("sources", source, "romset_folder"))
            if not _valid_value(("romset_folder",), folder):
                continue
            try:
                root = validate_deployment_root(project, parent, folder).resolve()
                for previous_source, previous in source_roots:
                    if _overlap(root, previous):
                        issues.append(f"{source} and {previous_source} DatRoot folders overlap.")
                source_roots.append((source, root))
                if source == "redump":
                    bios = get_nested_value(data, ("sources", source, "bios_folder"))
                    if _valid_value(("bios_folder",), bios):
                        current = root
                        for part in validate_windows_parts(bios):
                            current /= part
                            try:
                                current.lstat()
                            except FileNotFoundError:
                                break
                            require_directory(current)
                if tosort is not None and source in ("redump", "teknoparrot"):
                    validate_handoff_root(project, parent, str(tosort), folder)
            except (ValueError, OSError, RuntimeError, DeploymentExecutionError) as error:
                issues.append(f"{source}: {error}")
    return issues


def _read_original(path):
    """Read ordinary config files only; do not replace links or special files."""
    try:
        path.parent.lstat()
    except FileNotFoundError:
        return None
    require_directory(path.parent)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("config.yaml is not an ordinary file.")
    return path.read_bytes()


def inspect_configuration(path=CONFIG_FILE, project=PROJECT_ROOT):
    """Inspect safely, distinguishing damaged YAML from inaccessible files."""
    try:
        original = _read_original(path)
    except (OSError, ValueError, DeploymentExecutionError) as error:
        return ConfigurationState({}, None, [f"Cannot read configuration: {error}"], False)
    if original is None:
        return ConfigurationState({}, None, ["config/config.yaml does not exist."])
    try:
        data = parse_main_config(original.decode("utf-8"))
    except (UnicodeError, ValueError, yaml.YAMLError) as error:
        return ConfigurationState({}, original, [f"Cannot parse config.yaml: {error}"])
    return ConfigurationState(data, original, validate_configuration(data, project))


def configuration_candidate(state):
    """Use template defaults, retaining valid editable settings from readable YAML."""
    candidate = load_main_config(CONFIG_EXAMPLE_FILE)
    reset = []
    for key in sorted(USER_EDITABLE_PATHS):
        value = get_nested_value(state.data, key)
        if _valid_value(key, value):
            set_nested_value(candidate, key, value)
        elif value is not None:
            reset.append(".".join(key))
    return candidate, reset


def save_configuration(state, candidate, path=CONFIG_FILE, project=PROJECT_ROOT):
    """Validate, preserve damaged original bytes, and atomically save on confirmation."""
    if not state.repairable:
        raise ValueError("Configuration is inaccessible; repair it manually first.")
    issues = validate_configuration(candidate, project)
    if issues:
        raise ValueError("\n".join(issues))
    if _read_original(path) != state.original:
        raise ValueError("config.yaml changed during setup; reopen setup.")
    path.parent.mkdir(parents=True, exist_ok=True)
    require_directory(path.parent)
    backup = None
    if state.original is not None and not state.ready:
        # Unique exclusive file; retain exact bytes, including malformed YAML.
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix="config.yaml.invalid-", suffix=".bak",
            dir=path.parent, delete=False,
        ) as file:
            backup = Path(file.name)
            file.write(state.original)
            file.flush()
            os.fsync(file.fileno())
    if _read_original(path) != state.original:
        raise ValueError("config.yaml changed during setup; reopen setup.")
    save_yaml_atomic(path, candidate)
    return backup


def configuration_required(issues, emit=print):
    emit("dat-curator requires configuration before sources can be run.")
    for issue in issues:
        emit(f"  - {issue}")
    emit(f"To configure dat-curator, run: {SETUP_COMMAND}")
    emit("No sources were started.")


def has_interactive_stdin():
    """Require a terminal; Windows NUL can also report isatty() == True."""
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False

        if os.name != "nt":
            return True

        import ctypes
        from ctypes import wintypes
        import msvcrt

        get_console_mode = ctypes.WinDLL("kernel32").GetConsoleMode
        get_console_mode.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        get_console_mode.restype = wintypes.BOOL

        mode = wintypes.DWORD()
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())

        return bool(get_console_mode(handle, ctypes.byref(mode)))

    except (OSError, ValueError):
        return False


def run_setup(path=CONFIG_FILE, project=PROJECT_ROOT, *, input_fn=None, emit=print):
    """Interactive setup; does not initialise sources or create destination folders."""
    if input_fn is None:
        if not has_interactive_stdin():
            emit("Setup requires an interactive terminal. No configuration was changed.")
            return False
        input_fn = input

    state = inspect_configuration(path, project)
    if not state.repairable:
        configuration_required(state.issues, emit)
        return False
    emit("dat-curator setup")
    for issue in state.issues:
        emit(f"  - {issue}")
    emit(SETUP_GUIDANCE)
    emit("Select existing DatRoot parent and ToSort folders. Ctrl+C cancels setup.")

    def ask(prompt, default=""):
        answer = input_fn(f"{prompt} [{default}]: ").strip()
        return answer or str(default)

    try:
        candidate, reset = configuration_candidate(state)
        for key in reset:
            emit(f"Invalid {key}: template default will be used unless replaced in setup.")
        if not state.data and state.original is not None:
            emit("The unreadable or empty configuration will be backed up if you save.")
        for key, label in (("datroot_parent", "DatRoot parent folder"), ("tosort", "ToSort folder")):
            candidate["romvault"][key] = ask(label, candidate["romvault"][key])
        while True:
            answer = ask("Archived versions to keep (-1 = all)", candidate["archive"]["keep_versions"])
            try:
                keep = int(answer)
                if keep == -1 or keep >= 1:
                    break
            except ValueError:
                pass
            emit("Enter -1 or a positive integer.")
        candidate["archive"]["keep_versions"] = keep
        while True:
            answer = ask(
                "Allow removal of verified obsolete owned DATs? (y/n)",
                "y" if candidate["safety"]["allow_datroot_cleanup"] else "n",
            ).lower()
            if answer in ("y", "n"):
                break
            emit("Enter y or n.")
        candidate["safety"]["allow_datroot_cleanup"] = answer == "y"
        while True:
            units = ask("Size units (binary/decimal)", candidate["display"]["size_units"]).lower()
            if units in ("binary", "decimal"):
                break
            emit("Enter binary or decimal.")
        candidate["display"]["size_units"] = units
        issues = validate_configuration(candidate, project)
        if issues:
            for issue in issues:
                emit(f"  - {issue}")
            emit("Settings are invalid. No configuration was changed.")
            return False
        emit("\nConfiguration summary:")
        emit(f"  DatRoot parent: {candidate['romvault']['datroot_parent']}")
        emit(f"  ToSort: {candidate['romvault']['tosort']}")
        emit(f"  Archive retention: {keep if keep != -1 else 'all versions'}")
        emit(f"  DatRoot cleanup: {'Enabled' if candidate['safety']['allow_datroot_cleanup'] else 'Disabled'}")
        emit(f"  Size units: {units}")
        if input_fn("Save configuration? [y/N]: ").strip().lower() != "y":
            emit("Setup cancelled. No configuration was changed.")
            return False
        backup = save_configuration(state, candidate, path, project)
        if backup is not None:
            emit(f"Previous configuration preserved: {backup}")
        emit("Settings saved. No sources were started.")
        emit("Enable sources in the GUI or in config/config.yaml when ready.")
        return True
    except (KeyboardInterrupt, EOFError):
        emit("\nSetup cancelled.")
    except (OSError, ValueError, yaml.YAMLError, DeploymentExecutionError) as error:
        emit(f"Setup failed: {error}")
    return False
