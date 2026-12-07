"""Streaming DAT parsing and independent, manifest-based statistics caching.

Counts declared records, not unique ROM hashes or files on disk.
The caller can compare the streamed file identity to an ownership record.
"""

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from xml.parsers import expat

from .deployment_execute import validate_deployment_root
from .deployment_journal import find_project_recovery_blockers
from .deployment_manifest import (
    SOURCES, load_manifest, new_manifest, normalise_root, validate_manifest,
)
from .deployment_plan import file_location
from .deployment_transaction import deployment_lock, require_transaction_directory
from .yaml_utils import load_yaml
from .logger import FileProgress, ByteProgress


class DatStatisticsError(ValueError):
    """A DAT cannot be reliably interpreted by this statistics parser."""


def parse_dat_statistics(stream, *, on_bytes=None):
    """Parse a binary DAT stream without materialising a full document.

    Supports Logiqx datafile, MAME machine and MAME software-list XML,
    and the whitespace-delimited ClrMamePro text format.
    Counts named ROM/disk records in their expected structural context.
    MAME software-list loading directives contribute to the corresponding
    file length where appropriate, never to the ROM count. Other unnamed
    entries are reported separately. Sizes are decimal, or hexadecimal
    in software lists; unknown sizes are counted,
    not treated as known zero. Disk sizes are never mixed into ROM totals.
    Returns a JSON-compatible dict only after successful complete parsing.
    """
    result = {
        "format": None,
        "version": None,
        "date": None,
        "rom_count": 0,
        "rom_size_bytes": 0,
        "rom_unknown_size_count": 0,
        "rom_unnamed_count": 0,
        "rom_outside_count": 0,
        "rom_directive_count": 0,
        "rom_orphan_directive_count": 0,
        "disk_count": 0,
        "disk_size_bytes": 0,
        "disk_unknown_size_count": 0,
        "disk_unnamed_count": 0,
        "disk_outside_count": 0,
        "size": 0,
        "sha256": None,
    }
    digest = hashlib.sha256()
    stack = []
    field = None
    pieces = []
    text_length = 0
    software_rom = None

    # Parse as bytes so Expat honours the XML declaration / BOM. External
    # DTDs are never fetched. Reject custom entities rather than expanding
    # them, including entities in an internal DTD subset.
    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def reject_entity(*_args):
        raise DatStatisticsError("Custom XML entities are not supported.")

    parser.EntityDeclHandler = reject_entity
    parser.ExternalEntityRefHandler = reject_entity
    parser.SkippedEntityHandler = reject_entity

    def declared_size(attrs, *, software=False):
        size = attrs.get("size", "").strip()
        if software and re.fullmatch(r"0[xX][0-9a-fA-F]{1,16}", size):
            return int(size, 16)
        # Cap digit length to avoid pathological integers on older Python.
        if size and len(size) <= 20 and size.isascii() and size.isdecimal():
            return int(size)
        return None

    def add_size(tag, size):
        result[f"{tag}_count"] += 1
        if size is None:
            result[f"{tag}_unknown_size_count"] += 1
        else:
            result[f"{tag}_size_bytes"] += size

    def count(tag, attrs):
        if not attrs.get("name", "").strip():
            result[f"{tag}_unnamed_count"] += 1
            return
        add_size(tag, declared_size(attrs))

    def blocks():
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                return
            result["size"] += len(block)
            digest.update(block)
            yield block
            # The consumer has now processed this block, not merely read it.
            if on_bytes is not None:
                on_bytes(len(block))

    # Retain the initial bytes, including any BOM, for the selected parser.
    # A short read is not necessarily EOF.
    remaining = blocks()
    first = next(remaining, b"")
    while len(first) < 32:
        block = next(remaining, b"")
        if not block:
            break
        first += block
    input_blocks = chain((first,), remaining)
    prefix = first.removeprefix(b"\xef\xbb\xbf").lstrip()
    if re.match(rb"clrmamepro(?:\s|\()", prefix):
        _parse_clrmamepro(input_blocks, result, count)
        result["sha256"] = digest.hexdigest()
        return result

    def finish_software_rom():
        nonlocal software_rom
        if software_rom is not None:
            current, largest, complete = software_rom
            add_size("rom", max(current, largest) if complete else None)
            software_rom = None

    def count_software_rom(attrs):
        nonlocal software_rom
        flag = attrs.get("loadflag", "")
        size = declared_size(attrs, software=True)
        if flag in ("continue", "ignore", "reload", "reload_plain", "fill"):
            result["rom_directive_count"] += 1
            if flag == "fill":
                # A fill writes generated bytes, not bytes from a ROM file.
                finish_software_rom()
            elif software_rom is None:
                result["rom_orphan_directive_count"] += 1
            else:
                current, largest, complete = software_rom
                # MAME expects the maximum input length across reload
                # sequences. Continue/ignore consume additional file bytes.
                if flag in ("reload", "reload_plain"):
                    largest = max(largest, current)
                    current = 0
                software_rom = (current + (size or 0), largest,
                                complete and size is not None)
            return
        finish_software_rom()
        if not attrs.get("name", "").strip():
            result["rom_unnamed_count"] += 1
            return
        software_rom = (size or 0, 0, size is not None)

    def start(name, attrs):
        nonlocal field, text_length
        tag = name.rsplit("}", 1)[-1]
        stack.append(tag)
        if len(stack) > 128:
            raise DatStatisticsError("DAT XML nesting exceeds the supported depth.")
        if len(stack) == 1:
            if tag not in ("datafile", "mame", "softwarelist", "softwarelists"):
                raise DatStatisticsError(f"Unsupported DAT XML root: {tag}")
            result["format"] = tag
            if tag == "mame":
                result["version"] = attrs.get("build") or None
            return

        if stack in (["datafile", "header", "version"], ["datafile", "header", "date"]):
            field = tag
            pieces.clear()
            text_length = 0

        if tag not in ("rom", "disk"):
            return
        root = stack[0]
        if (
            root in ("datafile", "mame")
            and len(stack) == 3
            and stack[1] in ("game", "machine")
        ):
            count(tag, attrs)
            return
        elif root in ("softwarelist", "softwarelists"):
            prefix = ["softwarelist"] if root == "softwarelist" else ["softwarelists", "softwarelist"]
            area = "dataarea" if tag == "rom" else "diskarea"
            if stack == prefix + ["software", "part", area, tag]:
                if tag == "rom":
                    count_software_rom(attrs)
                elif attrs.get("name", "").strip():
                    add_size(tag, declared_size(attrs, software=True))
                else:
                    result["disk_unnamed_count"] += 1
                return
        result[f"{tag}_outside_count"] += 1

    def characters(value):
        nonlocal text_length
        if field is not None:
            text_length += len(value)
            if text_length > 4096:
                raise DatStatisticsError("DAT header field is too long.")
            pieces.append(value)

    def end(_name):
        nonlocal field
        if field is not None and stack == ["datafile", "header", field]:
            value = "".join(pieces).strip() or None
            if result[field] is None:
                result[field] = value
            field = None
            pieces.clear()
        if stack[-1] == "dataarea" and stack[0] in ("softwarelist", "softwarelists"):
            finish_software_rom()
        stack.pop()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters

    try:
        for block in input_blocks:
            parser.Parse(block, False)
        parser.Parse(b"", True)
    except expat.ExpatError as exc:
        raise DatStatisticsError(f"Invalid or unsupported DAT XML: {exc}") from exc

    result["sha256"] = digest.hexdigest()
    return result


def _clrmamepro_tokens(blocks):
    """Yield whitespace-delimited tokens, preserving parentheses in names.

    Structural parentheses in this DAT format are standalone tokens.
    Quoted strings may contain spaces, parentheses and literal backslashes.
    Refuse unterminated quotes and exceptionally long lines.
    """
    pattern = re.compile(rb'"[^"\r\n]*"|[^\s"]+')
    tail = b""
    first_line = True

    def tokens(line):
        if re.search(rb"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f]", line):
            raise DatStatisticsError("Invalid control character in ClrMamePro DAT.")
        previous = 0
        for match in pattern.finditer(line):
            gap = line[previous:match.start()]
            if (gap and not gap.isspace()) or (previous and not gap):
                raise DatStatisticsError("Invalid ClrMamePro token boundary.")
            previous = match.end()
            token = match.group()
            yield token
        if line[previous:].strip():
            raise DatStatisticsError("Invalid or unterminated ClrMamePro token.")

    for block in blocks:
        lines = (tail + block).split(b"\n")
        tail = lines.pop()
        for line in lines:
            if len(line) > 1024 * 1024:
                raise DatStatisticsError("ClrMamePro line exceeds supported length.")
            if first_line:
                line = line.removeprefix(b"\xef\xbb\xbf")
                first_line = False
            yield from tokens(line)
        if len(tail) > 1024 * 1024:
            raise DatStatisticsError("ClrMamePro line exceeds supported length.")
    if first_line:
        tail = tail.removeprefix(b"\xef\xbb\xbf")
    yield from tokens(tail)


def _parse_clrmamepro(blocks, result, count):
    """Read the header and game/machine records of a legacy text DAT.

    Only the recognised flat record grammar is accepted. Unknown or
    malformed structures fail instead of returning partial statistics.
    """
    tokens = iter(_clrmamepro_tokens(blocks))

    def take():
        token = next(tokens, None)
        if token is None:
            raise DatStatisticsError("Unexpected end of ClrMamePro DAT.")
        return token

    def expect(value):
        if take() != value:
            raise DatStatisticsError(f"Expected ClrMamePro token {value!r}.")

    def value(token):
        if token in (b"(", b")"):
            raise DatStatisticsError("Missing ClrMamePro field value.")
        if token.startswith(b'"'):
            token = token[1:-1]
        try:
            return token.decode("utf-8")
        except UnicodeDecodeError:
            # Legacy text DATs may use a Windows single-byte encoding.
            return token.decode("cp1252", errors="replace")

    def field_name(token):
        if not re.fullmatch(rb"[A-Za-z_][A-Za-z0-9_-]*", token):
            raise DatStatisticsError("Invalid ClrMamePro field name.")
        return token.decode("ascii")

    def fields(wanted):
        attrs = {}
        while True:
            token = take()
            if token == b")":
                return attrs
            key = field_name(token)
            raw = take()
            if key in wanted:
                if key in attrs:
                    raise DatStatisticsError(f"Duplicate ClrMamePro field: {key}")
                attrs[key] = value(raw)
            elif raw in (b"(", b")"):
                raise DatStatisticsError("Unexpected ClrMamePro field block.")

    expect(b"clrmamepro")
    expect(b"(")
    header = fields({"version", "date"})
    result["format"] = "clrmamepro"
    for key in ("version", "date"):
        metadata = header.get(key, "").strip()
        if len(metadata) > 4096:
            raise DatStatisticsError("DAT header field is too long.")
        result[key] = metadata or None

    for token in tokens:
        if token not in (b"game", b"machine"):
            raise DatStatisticsError("Unexpected ClrMamePro top-level block.")
        expect(b"(")
        while True:
            token = take()
            if token == b")":
                break
            key = field_name(token)
            raw = take()
            if key in ("rom", "disk"):
                if raw != b"(":
                    raise DatStatisticsError("Expected ClrMamePro record block.")
                count(key, fields({"name", "size"}))
            elif raw in (b"(", b")"):
                raise DatStatisticsError("Unexpected ClrMamePro game field block.")


# Cache schema versions describe the parser's statistical interpretation as
# well as the storage format. Incompatible interpretations must not be reused.
STATISTICS_SCHEMA = "dat-curator.statistics.v1"
_COUNT_KEYS = (
    "rom_count", "rom_size_bytes", "rom_unknown_size_count",
    "rom_unnamed_count", "rom_outside_count", "rom_directive_count",
    "rom_orphan_directive_count", "disk_count", "disk_size_bytes",
    "disk_unknown_size_count", "disk_unnamed_count", "disk_outside_count",
)
_FORMATS = {"datafile", "mame", "softwarelist", "softwarelists", "clrmamepro"}


def _cache_relative(source):
    if source not in SOURCES:
        raise DatStatisticsError(f"Unsupported statistics source: {source}")
    return f"data/state/statistics/{source}.json"


def _empty_cache(source, root):
    return {
        "schema": STATISTICS_SCHEMA,
        "source": source,
        "destination_root": normalise_root(root),
        "collections": {},
    }


def _identity(record):
    return record["sha256"].lower(), record["size"]


def _content_index(cache):
    """Index previously verified statistics by content, not filename."""
    index = {}
    for collection in cache["collections"].values():
        for entry in collection["files"]:
            stats = entry["statistics"]
            identity = _identity(stats)
            if identity in index and index[identity] != stats:
                raise DatStatisticsError("Conflicting cached statistics for identical DAT content.")
            index[identity] = stats
    return index


def _validate_cache(cache, source, root):
    expected = _empty_cache(source, root)
    if (not isinstance(cache, dict) or set(cache) != set(expected)
            or any(cache.get(key) != expected[key]
                   for key in ("schema", "source", "destination_root"))
            or not isinstance(cache.get("collections"), dict)):
        raise DatStatisticsError("Invalid or incompatible DAT statistics cache.")

    for identifier, collection in cache["collections"].items():
        if (not isinstance(collection, dict) or set(collection) != {"version", "files"}
                or not isinstance(collection["files"], list) or not collection["files"]):
            raise DatStatisticsError("Invalid cached collection.")
        # Validate paths, content identities and version using the same
        # rules as ownership. Historical collections may share old paths.
        check = new_manifest(source, root)
        records = []
        for entry in collection["files"]:
            if not isinstance(entry, dict) or set(entry) != {"path", "statistics"}:
                raise DatStatisticsError("Invalid cached DAT entry.")
            stats = entry["statistics"]
            if (not isinstance(stats, dict)
                    or set(stats) != set(_COUNT_KEYS) | {"format", "version", "date", "size", "sha256"}
                    or stats["format"] not in _FORMATS
                    or any(type(stats[key]) is not int or stats[key] < 0 for key in _COUNT_KEYS)
                    or any(stats[key] is not None and not isinstance(stats[key], str)
                           for key in ("version", "date"))
                    or stats["rom_unknown_size_count"] > stats["rom_count"]
                    or stats["disk_unknown_size_count"] > stats["disk_count"]
                    or stats["rom_orphan_directive_count"] > stats["rom_directive_count"]):
                raise DatStatisticsError("Invalid cached DAT statistics.")
            records.append({"path": entry["path"], "size": stats["size"], "sha256": stats["sha256"]})
        check["collections"][identifier] = {"version": collection["version"], "files": records}
        validate_manifest(check, source, root)
    _content_index(cache)
    return cache


def load_statistics_cache(project, source, root):
    """Read a validated cache, or return an empty snapshot without writing."""
    location, path = file_location(project, _cache_relative(source))
    if location == "missing":
        return _empty_cache(source, root)
    if location != "file":
        raise DatStatisticsError(f"Unsafe statistics cache: {path}")
    with path.open("r", encoding="utf-8") as stream:
        return _validate_cache(json.load(stream), source, root)


def _owned_manifest(project, source, root):
    location, path = file_location(project, f"data/state/deployment/{source}.json")
    if location != "file":
        raise DatStatisticsError(f"Missing or unsafe ownership manifest: {path}")
    return load_manifest(project, source, root)


def _collection_identity(collection, *, cached=False):
    entries = ((entry["path"], *_identity(entry["statistics"] if cached else entry))
               for entry in collection["files"])
    return collection["version"], sorted(entries)


def collection_statistics_status(cache, manifest, identifier):
    """Describe cached content relative to ownership, not current disk state."""
    cached = cache["collections"].get(identifier)
    owned = manifest["collections"].get(identifier)
    if cached is None:
        return "unavailable"
    if owned is not None and _collection_identity(cached, cached=True) == _collection_identity(owned):
        return "current"
    return "last_known"


def _save_statistics_cache(project, source, root, previous, cache):
    """Atomically publish only changed cache content, under the deployment lock."""
    if cache == previous:
        return False
    path = Path(project) / _cache_relative(source)
    current = require_transaction_directory(project)
    for part in ("data", "state", "statistics"):
        current = current / part
        current.mkdir(exist_ok=True)
        require_transaction_directory(current)

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=current,
                                         prefix=f".{source}-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(cache, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if load_statistics_cache(project, source, root) != previous:
            raise DatStatisticsError("Statistics cache changed during refresh.")
        os.replace(temporary, path)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _configured_root(project, source):
    location, path = file_location(project, "config/config.yaml")
    if location != "file":
        raise DatStatisticsError("Missing or unsafe configuration.")
    config = load_yaml(path)
    return validate_deployment_root(
        project, Path(config["romvault"]["datroot_parent"]),
        config["sources"][source]["romset_folder"],
    )


def refresh_source_statistics(project, source, emit=print):
    """Explicit offline refresh; never modify ownership or deployed DATs.

    Reuse statistics for content verified previously and identified by the
    trusted ownership manifest. This is not a fresh integrity check of
    unchanged DATs. New content must match size and SHA-256 after parsing.
    A failed collection retains its last complete snapshot, if any.
    """
    project = Path(project).absolute()
    _cache_relative(source)
    if find_project_recovery_blockers(project):
        raise DatStatisticsError("Unfinished or unsafe deployment state; statistics deferred.")
    location, _ = file_location(project, f"data/state/deployment/{source}.json")
    report = {"parsed": 0, "reused": 0, "failed": 0, "current": 0,
              "last_known": 0, "written": False}
    if location == "missing":
        emit(f"{source}: no ownership manifest; skipped.")
        return report
    if location != "file":
        raise DatStatisticsError("Unsafe ownership manifest.")
    root = _configured_root(project, source)

    with deployment_lock(project, root):
        if find_project_recovery_blockers(project):
            raise DatStatisticsError("Unfinished or unsafe deployment state; statistics deferred.")
        manifest = _owned_manifest(project, source, root)
        previous = load_statistics_cache(project, source, root)
        cache = {**previous, "collections": dict(previous["collections"])}
        index = _content_index(previous)
        progress = FileProgress(emit, f"{source}: Refreshing DAT statistics",
                                sum(len(c["files"]) for c in manifest["collections"].values()))
        for identifier, collection in manifest["collections"].items():
            if not collection["files"]:
                continue
            entries = []
            for record in collection["files"]:
                try:
                    identity = _identity(record)
                    if identity in index:
                        stats = index[identity]
                        report["reused"] += 1
                    else:
                        location, path = file_location(root, record["path"])
                        if location != "file":
                            raise DatStatisticsError(f"Owned DAT is {location}.")
                        if path.stat().st_size != record["size"]:
                            raise DatStatisticsError("Owned DAT size differs from manifest.")
                        byte_progress = ByteProgress(
                            emit, f"{source}: Parsing DAT statistics ({path.name})",
                            record["size"], announce=True,
                        )
                        with path.open("rb") as stream:
                            stats = parse_dat_statistics(stream, on_bytes=byte_progress.advance)
                        if _identity(stats) != identity:
                            raise DatStatisticsError("Owned DAT content differs from manifest.")
                        index[identity] = stats
                        report["parsed"] += 1
                    entries.append({"path": record["path"], "statistics": stats})
                except (OSError, ValueError) as error:
                    report["failed"] += 1
                    emit(f"{source}: statistics unavailable for {record['path']}: {error}")
                progress.advance()

            if len(entries) == len(collection["files"]):
                cache["collections"][identifier] = {
                    "version": collection["version"],
                    "files": sorted(entries, key=lambda item: item["path"]),
                }

        if (_configured_root(project, source) != root
                or _owned_manifest(project, source, root) != manifest):
            raise DatStatisticsError("Configuration or ownership changed during statistics refresh.")
        _validate_cache(cache, source, root)
        report["written"] = _save_statistics_cache(project, source, root, previous, cache)
        for identifier in cache["collections"]:
            status = collection_statistics_status(cache, manifest, identifier)
            report[status] += 1
    emit(f"{source}: parsed {report['parsed']:,}; reused {report['reused']:,}; "
         f"failed {report['failed']:,}; current collections {report['current']:,}; "
         f"last-known collections {report['last_known']:,}; "
         f"cache {'updated' if report['written'] else 'unchanged'}.")
    return report


def run_statistics_refresh(project, source=None, emit=print):
    """Refresh selected or all sources without acquisition or deployment."""
    success = True
    emit("DAT statistics refresh (manifest-recorded content, not a live integrity audit)")
    for source_name in (sorted(SOURCES) if source is None else (source,)):
        try:
            report = refresh_source_statistics(project, source_name, emit)
            success = success and not report["failed"]
        except Exception as error:
            emit(f"{source_name}: statistics refresh stopped: {error}")
            success = False
    return success


BASELINE_SCHEMA = "dat-curator.statistics.baseline.v1"
BASELINE_RELATIVE = "dat_curator/templates/dat_statistics_baseline.json"
_BASELINE_TOTALS = (
    "rom_count", "rom_size_bytes", "rom_unknown_size_count",
    "disk_count", "disk_size_bytes", "disk_unknown_size_count",
)


def baseline_collection_id(source, identifier, collection_version=None):
    """Use public collection identities rather than configured destinations.

    Most ownership IDs are already stable. HBMAME currently keys ownership
    by the original YAML selection, which may contain an old release.
    Normal sets use their versionless name; update ranges remain exact.
    """
    if source == "hbmame":
        name = collection_version if collection_version is not None else identifier
        if name.startswith("HBMAME - Update "):
            return name
        return re.sub(r"\b0\.\d+(?:\.\d+)?\s+", "", name).strip()
    return identifier


def summarise_collection_statistics(collection):
    """Summarise one complete cache snapshot, without paths or file identities."""
    stats = [entry["statistics"] for entry in collection["files"]]
    return {
        "collection_version": collection["version"],
        "dat_count": len(stats),
        "header_versions": sorted({item["version"] for item in stats if item["version"]}),
        "header_dates": sorted({item["date"] for item in stats if item["date"]}),
        **{key: sum(item[key] for item in stats) for key in _BASELINE_TOTALS},
    }


def _add_chd_reference_sizes(source, collections):
    """Attach a reference only for the exact matching dir2dat CHD variant.

    Logical disk entries and physical CHD files may have different counts.
    Do not substitute counts or change the declared statistics themselves.
    """
    if source not in {"mame", "mameref", "hbmame"}:
        return 0
    suffix = " (dir2dat)"
    count = 0
    for identifier, entry in collections.items():
        if source == "mame":
            category, name = json.loads(identifier)
            companion_id = json.dumps([category, name + suffix], ensure_ascii=False)
        else:
            name = identifier
            companion_id = name + suffix
        if (not re.search(r"\bCHDs\b", name)
                or name.endswith(suffix)
                or not entry["disk_count"] or entry["rom_count"]
                or entry["disk_unknown_size_count"] != entry["disk_count"]):
            continue
        companion = collections.get(companion_id)
        if (companion is None
                or companion["collection_version"] != entry["collection_version"] + suffix
                or not companion["rom_count"] or companion["disk_count"]
                or companion["rom_unknown_size_count"]):
            continue
        entry["reference_size"] = {
            "bytes": companion["rom_size_bytes"],
            "collection": companion_id,
            "collection_version": companion["collection_version"],
        }
        count += 1
    return count


def _write_baseline(project, baseline):
    """Publish an explicit developer export atomically; keep an identical file."""
    parent = require_transaction_directory(project)
    for part in ("dat_curator", "templates"):
        parent = require_transaction_directory(parent / part)
    status, path = file_location(project, BASELINE_RELATIVE)
    if status not in {"file", "missing"}:
        raise DatStatisticsError("Unsafe baseline destination.")
    payload = (json.dumps(baseline, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    if status == "file" and path.read_bytes() == payload:
        return False
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=parent, prefix=".statistics-",
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        location, _ = file_location(project, BASELINE_RELATIVE)
        if location not in {"file", "missing"}:
            raise DatStatisticsError("Unsafe baseline destination.")
        os.replace(temporary, path)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def export_statistics_baseline(project, emit=print):
    """Export complete, current manifest-matching *cached* statistics.

    This developer operation never reads DAT content, requests archives,
    or copies private paths, hashes, configuration or ownership records
    into the distributable file. Stale snapshots are not exported.
    """
    project = Path(project).absolute()
    if find_project_recovery_blockers(project):
        raise DatStatisticsError("Unfinished or unsafe deployment state; export deferred.")

    roots = {}
    for source in sorted(SOURCES):
        location, _ = file_location(project, f"data/state/deployment/{source}.json")
        if location == "missing":
            emit(f"{source}: no ownership manifest; omitted from baseline.")
            continue
        if location != "file":
            raise DatStatisticsError(f"{source}: unsafe ownership manifest.")
        roots[source] = _configured_root(project, source)
    if not roots:
        raise DatStatisticsError("No ownership manifests available to export.")

    baseline = {
        "schema": BASELINE_SCHEMA,
        "exported_on": datetime.now(timezone.utc).date().isoformat(),
        "sources": {},
    }
    with deployment_lock(project, next(iter(roots.values()))):
        if find_project_recovery_blockers(project):
            raise DatStatisticsError("Unfinished or unsafe deployment state; export deferred.")
        for source, root in roots.items():
            if _configured_root(project, source) != root:
                raise DatStatisticsError(f"{source}: configuration changed before export.")
            manifest = _owned_manifest(project, source, root)
            cache = load_statistics_cache(project, source, root)
            collections = {}
            for identifier, owned in manifest["collections"].items():
                if not owned["files"]:
                    continue
                if collection_statistics_status(cache, manifest, identifier) != "current":
                    raise DatStatisticsError(
                        f"{source}: statistics missing or stale for {identifier!r}. "
                        "Refresh statistics before exporting."
                    )
                key = baseline_collection_id(source, identifier, owned["version"])
                if key in collections:
                    raise DatStatisticsError(f"{source}: ambiguous baseline collection {key!r}.")
                collections[key] = summarise_collection_statistics(cache["collections"][identifier])
            if collections:
                references = _add_chd_reference_sizes(source, collections)
                baseline["sources"][source] = collections
                emit(f"{source}: {len(collections):,} collections; "
                     f"{references:,} corresponding dir2dat size references.")
            else:
                emit(f"{source}: no current owned DAT collections; omitted from baseline.")
        if not baseline["sources"]:
            raise DatStatisticsError("No current collection statistics to export.")
        written = _write_baseline(project, baseline)

    total = sum(len(collections) for collections in baseline["sources"].values())
    emit(f"Baseline: {total:,} collections across {len(baseline['sources'])} sources; "
         f"{'written' if written else 'unchanged'}: {BASELINE_RELATIVE}")
    return baseline


def run_statistics_export(project, emit=print):
    """Explicit offline developer command, with no source runs."""
    try:
        export_statistics_baseline(project, emit)
        return True
    except Exception as error:
        emit(f"Statistics export stopped: {error}")
        return False


def load_statistics_baseline(project, source):
    """Read portable statistics for one source; reject malformed summaries."""
    status, path = file_location(project, BASELINE_RELATIVE)
    if status == "missing":
        return None, {}
    if status != "file":
        raise DatStatisticsError("Unsafe bundled statistics.")
    with path.open(encoding="utf-8") as stream:
        baseline = json.load(stream)
    if (not isinstance(baseline, dict) or baseline.get("schema") != BASELINE_SCHEMA
            or not isinstance(baseline.get("sources"), dict)):
        raise DatStatisticsError("Incompatible bundled statistics.")
    exported = baseline.get("exported_on")
    if not isinstance(exported, str):
        raise DatStatisticsError("Missing baseline date.")
    datetime.strptime(exported, "%Y-%m-%d")
    collections = baseline["sources"].get(source, {})
    if not isinstance(collections, dict):
        raise DatStatisticsError("Invalid bundled collection mapping.")
    required = set(_BASELINE_TOTALS) | {
        "collection_version", "dat_count", "header_versions", "header_dates",
    }
    for identifier, row in collections.items():
        if (not identifier or not isinstance(row, dict)
                or not required <= row.keys()
                or row.keys() - required - {"reference_size"}
                or not isinstance(row["collection_version"], str)
                or type(row["dat_count"]) is not int or row["dat_count"] < 1
                or any(type(row[key]) is not int or row[key] < 0 for key in _BASELINE_TOTALS)
                or any(row[f"{kind}_unknown_size_count"] > row[f"{kind}_count"]
                       for kind in ("rom", "disk"))
                or any(not isinstance(row[key], list)
                       or any(not isinstance(value, str) for value in row[key])
                       for key in ("header_versions", "header_dates"))):
            raise DatStatisticsError("Invalid bundled collection statistics.")
    # Re-derive CHD references using the exporter rules rather than trusting
    # a free-standing estimate, even when loading an older shipped baseline.
    verified = {key: {k: v for k, v in row.items() if k != "reference_size"}
                for key, row in collections.items()}
    _add_chd_reference_sizes(source, verified)
    if verified != collections:
        raise DatStatisticsError("Invalid bundled CHD size reference.")
    return exported, collections


def selection_statistics_id(source, labels):
    """Translate selection-tree labels to the deployment's collection identity."""
    category, name = labels[0], labels[-1]
    if source == "redump" and len(labels) == 2:
        from .redump_deploy import collection_id
        return collection_id(category, name)
    if source == "nointro" and len(labels) in (2, 3):
        from .nointro_deploy import collection_id, normalise_name
        subcategory = labels[1] if len(labels) == 3 else ""
        return collection_id(tuple(normalise_name(v) for v in (category, subcategory, name)))
    if source == "mame" and len(labels) in (2, 3):
        from .mame_deploy import mame_collection_id
        return mame_collection_id(category, name)
    if source == "nonmame" and len(labels) == 2:
        from .nonmame_deploy import nonmame_collection_id
        return nonmame_collection_id(category, name)
    if source in {"mameref", "hbmame", "teknoparrot"} and len(labels) >= 2:
        return name
    return None


def load_selection_statistics(project, source, tree):
    """Resolve one source page's leaf statistics using read-only metadata.

    The manifest is authoritative about acquisition, not current disk integrity.
    A missing/invalid local snapshot must never masquerade as first-run data.
    If local state is unreadable, suppress bundled fallback for that source.
    """
    if source not in SOURCES:
        return {}
    manifest = {"collections": {}}
    cache = {"collections": {}}
    local_known = True
    try:
        ownership_status, _ = file_location(project, f"data/state/deployment/{source}.json")
        cache_status, _ = file_location(project, _cache_relative(source))
        if ownership_status != "missing" or cache_status != "missing":
            root = _configured_root(project, source)
            if ownership_status != "missing":
                manifest = _owned_manifest(project, source, root)
            cache = load_statistics_cache(project, source, root)
    except Exception:
        local_known = False

    try:
        exported, baseline = load_statistics_baseline(project, source)
    except Exception:
        exported, baseline = None, {}

    owned = manifest["collections"]
    cached = cache["collections"]
    result = {}

    def visit(nodes, parents=()):
        for node in nodes:
            labels = (*parents, node["label"])
            if node["type"] == "category":
                visit(node["children"], labels)
                continue
            identifier = selection_statistics_id(source, labels)
            if identifier is None:
                continue
            baseline_id = baseline_collection_id(source, identifier)
            candidate = identifier
            # HBMAME retains the original YAML key; recognise a uniquely
            # re-keyed ordinary set, but never guess an update range.
            if source == "hbmame" and identifier not in owned:
                # Prefer unambiguous current ownership over an old cached
                # alias. Historical aliases are useful only if no owner exists.
                matches = {key for key in owned
                           if baseline_collection_id(source, key) == baseline_id}
                if not matches and identifier not in cached:
                    matches = {key for key in cached
                               if baseline_collection_id(source, key) == baseline_id}
                if len(matches) > 1:
                    continue
                if matches:
                    candidate = matches.pop()

            if candidate in cached:
                entry = summarise_collection_statistics(cached[candidate])
                provenance = (collection_statistics_status(cache, manifest, candidate)
                              if local_known else "last_known")
                result[labels] = (provenance, entry, None)
            elif local_known and candidate not in owned and baseline_id in baseline:
                result[labels] = ("bundled", baseline[baseline_id], exported)

    visit(tree)
    return result


def format_declared_size(size, units="binary"):
    """Format an exact byte count using IEC or SI units."""
    step = 1000 if units == "decimal" else 1024
    suffixes = ("B", "kB", "MB", "GB", "TB", "PB", "EB") if step == 1000 else (
        "B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB")
    power = 0
    while power + 1 < len(suffixes) and size >= step ** (power + 1):
        power += 1
    return (f"{size:,} B" if not power else
            f"{size / step ** power:,.2f} {suffixes[power]}")


def _display_release(value):
    """Recognise compact dates without treating ordinary versions as dates."""
    value = value.strip()
    if not value or re.fullmatch(r"-?insert (?:version|date)-?", value, re.I):
        return None
    candidate = value.strip("()")
    for pattern, shape in (
        ("%Y%m%d-%H%M%S", r"\d{8}-\d{6}"),
        ("%Y%m%d", r"\d{8}"),
        ("%Y-%m-%d_%H-%M-%S", r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}"),
        ("%Y-%m-%d %H-%M-%S", r"\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}"),
    ):
        if not re.fullmatch(shape, candidate):
            continue
        try:
            date = datetime.strptime(candidate, pattern)
        except ValueError:
            continue
        return date.isoformat(sep=" ", timespec="seconds") if "%H" in pattern else date.date().isoformat()
    return value


def format_selection_statistics(snapshot, units="binary"):
    """Return concise display text and a provenance/size explanation."""
    if snapshot is None:
        return "Statistics not available", "No usable statistics for this collection."
    provenance, entry, exported = snapshot
    count = entry["rom_count"] + entry["disk_count"]
    size = entry["rom_size_bytes"] + entry["disk_size_bytes"]
    unknown = entry["rom_unknown_size_count"] + entry["disk_unknown_size_count"]
    reference = entry.get("reference_size") if provenance == "bundled" else None
    if reference is not None:
        size_text = "~" + format_declared_size(reference["bytes"], units) + " (reference)"
        size_help = (f"DAT sizes are unknown. First-run reference: {reference['bytes']:,} bytes "
                     f"from {reference['collection_version']}. Not a declared size of this DAT.")
    elif unknown and unknown == count:
        size_text = "Unknown"
        size_help = "Size information is not provided by this DAT."
    else:
        size_text = format_declared_size(size, units)
        if unknown:
            size_text += " + unknown"
        size_help = f"Declared size: {size:,} bytes."

        if unknown:
            size_help += f"\n{unknown:,} records have no declared size."

    versions = list(dict.fromkeys(value for raw in entry["header_versions"]
                                  if (value := _display_release(raw))))
    dates = list(dict.fromkeys(value for raw in entry["header_dates"]
                               if (value := _display_release(raw))))
    release = " / ".join(dict.fromkeys(versions + dates))
    if not release:
        release = _display_release(entry["collection_version"]) or "Unknown"
    elif len(versions) > 1 or len(dates) > 1:
        release = "Multiple releases"
    if len(release) > 65:
        release = release[:62] + "..."
    origin = {"current": "Current snapshot", "last_known": "Last known",
              "bundled": f"Bundled ({exported})"}[provenance]
    lines = [
        f"ROMs: {entry['rom_count']:,} | CHDs: {entry['disk_count']:,}",
        size_help,
    ]

    if entry["dat_count"] > 1:
        lines.insert(0, f"DAT files: {entry['dat_count']:,}")

    if provenance == "last_known":
        lines.append("Previously acquired statistics.")

    elif provenance == "bundled":
        lines.append(f"Bundled statistics: {exported}")

    if len(versions) > 1 or len(dates) > 1:
        lines.append("Contains multiple DAT releases.")

    help_text = "\n".join(lines)
    return (
        f"Declared files: {count:,}   |   Declared size: {size_text}   |   Release: {release}   |   {origin}",
        help_text,
    )
