import json
import os
import re
import time
import urllib.error
import urllib.request
import threading
import yaml
import shutil
import stat
import tempfile
import zipfile
from datetime import datetime
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote
from dat_curator import __version__

from .redump_deploy import (
    DeploymentError, deploy_selected_redump_entries, classify_redump_file,
)
from .archive_inspection import zip_deployment_members, ArchiveInspectionError
from .path_safety import validate_windows_parts
from .utils import redump_archive_folder_name
from .redump_options import DEFAULTS as REDUMP_OPTION_DEFAULTS, read_redump_options
from .yaml_utils import load_yaml, save_yaml_atomic
from .result import (
    RESULT_COMPLETED,
    RESULT_CONFIG_FAILURE,
    RESULT_DEPLOYMENT_FAILURE,
    RESULT_METADATA_FAILURE,
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)


PRIMARY_URL = "https://redump.info/downloads"

REDUMP_YAML = "redump.yaml"
REDUMP_CHANGES_YAML = "redump_changes.yaml"
REDUMP_CACHE_HTML = "redump_downloads.html"
REDUMP_CACHE_META_JSON = "redump_downloads_cache.json"
REDUMP_STATE_JSON = "redump_inventory.json"
REDUMP_PENDING_STATE_JSON = "redump_inventory_pending.json"

IGNORED_DOWNLOAD_TYPES = set()
INDEPENDENT_DAT_TYPES = {
    "Extras Datfile": "Extras",
    "Decrypted Datfile": "Decrypted",
}


class RedumpDownloadsParser(HTMLParser):
    def __init__(self):
        super().__init__()

        self.current_section = "systems"

        self.in_table = False
        self.in_row = False
        self.in_cell = False
        self.in_heading = False

        self.current_row = []
        self.current_cell_text = []
        self.current_cell_links = []

        self.tables = {
            "systems": [],
            "bios": [],
        }

        self._current_link = None
        self._current_link_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.in_heading = True
            self.current_cell_text = []
            return

        if tag == "table":
            self.in_table = True
            return

        if not self.in_table:
            return

        if tag == "tr":
            self.in_row = True
            self.current_row = []

        elif tag in ("td", "th"):
            self.in_cell = True
            self.current_cell_text = []
            self.current_cell_links = []

        elif tag == "a" and self.in_cell:
            self._current_link = attrs.get("href")
            self._current_link_text = []

    def handle_data(self, data):
        if self.in_heading:
            self.current_cell_text.append(data)

        if self.in_cell:
            self.current_cell_text.append(data)

        if self._current_link is not None:
            self._current_link_text.append(data)

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6") and self.in_heading:
            heading = " ".join("".join(self.current_cell_text).split())

            if heading.casefold() == "bios":
                self.current_section = "bios"

            self.in_heading = False
            self.current_cell_text = []
            return

        if not self.in_table:
            return

        if tag == "a":
            if self._current_link and self.in_cell:
                self.current_cell_links.append(
                    {
                        "text": " ".join("".join(self._current_link_text).split()),
                        "href": self._current_link,
                    }
                )

            self._current_link = None
            self._current_link_text = []

        elif tag in ("td", "th"):
            text = " ".join("".join(self.current_cell_text).split())

            self.current_row.append(
                {
                    "text": text,
                    "links": list(self.current_cell_links),
                }
            )

            self.in_cell = False
            self.current_cell_text = []
            self.current_cell_links = []

        elif tag == "tr":
            if self.current_row:
                self.tables[self.current_section].append(self.current_row)

            self.current_row = []
            self.in_row = False

        elif tag == "table":
            self.in_table = False


def fetch_with_progress(url, logger, timeout_seconds=600):
    result = {"html": None, "final_url": None, "error": None}
    completed = threading.Event()

    def worker():
        try:
            html, final_url = fetch_url(url, timeout=timeout_seconds)
            result["html"] = html
            result["final_url"] = final_url
        except Exception as error:
            result["error"] = error
        finally:
            completed.set()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    start_time = time.time()

    logger.progress("Redump: fetching downloads page...")
    logger.progress("Redump: this page can take several minutes to generate.")

    while not completed.wait(timeout=60):
        elapsed = int(time.time() - start_time)

        if elapsed >= timeout_seconds:
            raise TimeoutError("Redump downloads page timed out after 10 minutes.")

        logger.progress(
            f"Redump: still waiting for downloads page... ({elapsed}s elapsed)"
        )

    if result["error"]:
        raise RuntimeError(result["error"])

    logger.progress("Redump: downloads page received.")

    return result["html"], result["final_url"]


def check_redump_homepage(logger):
    logger.progress("Redump: checking website availability...")

    try:
        request = urllib.request.Request(
            "https://redump.info/",
            headers={"User-Agent": f"dat-curator/{__version__}"},
        )

        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status == 200:
                logger.progress("Redump: website is reachable.")
                return True

    except Exception as error:
        logger.progress("Redump: website check failed.")
        logger.log(f"Redump homepage check failed: {error}")
        return False

    return False


def fetch_url(url, timeout=120):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace"), response.geturl()


def get_cached_or_fetch_html(cache_dir, logger):
    cache_file = cache_dir / REDUMP_CACHE_HTML
    cache_meta_file = cache_dir / REDUMP_CACHE_META_JSON

    # The live Version column is now authoritative for each run.
    # Keep the last fetched page for diagnostics, never for freshness decisions.
    html, final_url = fetch_with_progress(
        PRIMARY_URL,
        logger,
        timeout_seconds=600,
    )

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(html, encoding="utf-8")

    cache_meta = {
        "html_source": final_url,
        "base_url": final_url,
        "source_type": "primary",
        "cached_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    cache_meta_file.write_text(
        json.dumps(cache_meta, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    logger.log(f"Using Redump live site: {final_url}")
    return html, final_url, final_url


def classify_content_link(link):
    href = link.get("href", "")
    url = link.get("url", "")

    if "/cues/" in href or "/cues/" in url:
        return "cuesheets"

    if "/gdi/" in href or "/gdi/" in url:
        return "gdi"

    return "content"


def normalise_published_version(value, *, bios=False):
    """Return the existing archive filename version spelling, or None."""
    value = value.strip()
    pattern = r"\d{4}-\d{2}-\d{2}" if bios else r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"
    if not re.fullmatch(pattern, value):
        return None
    fmt = "%Y-%m-%d" if bios else "%Y-%m-%d %H:%M:%S"
    try:
        datetime.strptime(value, fmt)
    except ValueError:
        return None
    return value.replace(":", "-")


def add_independent_redump_entry(inventory, system, link_text, link):
    """Represent a standalone DAT offering as a separately selectable System."""
    name = f"{system} - {INDEPENDENT_DAT_TYPES[link_text]}"
    if name in inventory["systems"]:
        raise ValueError(f"Redump independent DAT name conflicts with System {name}")
    inventory["systems"][name] = {
        # One matching parent timestamp does not establish an independent
        # publication schedule. Discover this offering's actual filename.
        "published_version": None,
        "parent_published_version": inventory["systems"][system]["published_version"],
        "available": {"datfile": link},
        "unsupported": {},
    }


def parse_redump_inventory(html, base_url):
    parser = RedumpDownloadsParser()
    parser.feed(html)

    inventory = {
        "source": "Redump",
        "primary_url": PRIMARY_URL,
        "base_url": base_url,
        "ignored_download_types": sorted(IGNORED_DOWNLOAD_TYPES),
        "systems": {},
        "bios": {},
    }

    system_version_column = any(
        len(row) >= 3 and row[0]["text"].casefold() == "system"
        and row[1]["text"].casefold() == "version"
        for row in parser.tables["systems"]
    )
    bios_version_column = any(
        len(row) >= 3 and row[0]["text"].casefold() == "system"
        and row[1]["text"].casefold() == "version"
        for row in parser.tables["bios"]
    )

    for row in parser.tables["systems"]:
        if len(row) < 3:
            continue

        system = row[0]["text"]

        if not system or system.casefold() == "system":
            continue

        if system in inventory["systems"]:
            raise ValueError(f"Duplicate Redump System: {system}")
        system_info = {
            "published_version": normalise_published_version(row[1]["text"])
            if system_version_column else None,
            "available": {},
            "unsupported": {},
        }
        independent_datfiles = {}

        for link in row[2]["links"]:
            link_text = link["text"].strip()
            link_url = urljoin(base_url, link["href"])

            if link_text == "Datfile":
                if "datfile" in system_info["available"]:
                    raise ValueError(f"Duplicate Redump DAT link: {system}")
                system_info["available"]["datfile"] = {
                    "text": link_text,
                    "url": link_url,
                }

            elif link_text == "Cuesheets":
                system_info["available"].setdefault(
                    "cuesheets",
                    [],
                ).append(
                    {
                        "text": link_text,
                        "url": link_url,
                    }
                )

            elif link_text == "SBI":
                system_info["available"].setdefault("sbi", []).append(
                    {"text": link_text, "url": link_url}
                )

            elif link_text in INDEPENDENT_DAT_TYPES:
                if link_text in independent_datfiles:
                    raise ValueError(f"Redump has duplicate {link_text} links for {system}")
                independent_datfiles[link_text] = {
                    "text": link_text,
                    "url": link_url,
                }

            elif link_text in IGNORED_DOWNLOAD_TYPES:
                continue

            else:
                system_info["unsupported"].setdefault(
                    link_text,
                    [],
                ).append(
                    {
                        "text": link_text,
                        "url": link_url,
                    }
                )

        inventory["systems"][system] = system_info

        for link_text, link in independent_datfiles.items():
            add_independent_redump_entry(inventory, system, link_text, link)

    for row in parser.tables["bios"]:
        if len(row) < 3:
            continue

        bios = row[0]["text"]

        if not bios or bios.casefold() == "system":
            continue

        if bios in inventory["bios"]:
            raise ValueError(f"Duplicate Redump BIOS: {bios}")
        bios_info = {
            "published_version": normalise_published_version(row[1]["text"], bios=True)
            if bios_version_column else None,
            "available": {},
            "unsupported": {},
        }

        for link in row[2]["links"]:
            link_text = link["text"].strip()
            link_url = urljoin(base_url, link["href"])

            if link_text == "Datfile":
                if "bios_datfile" in bios_info["available"]:
                    raise ValueError(f"Duplicate Redump BIOS DAT link: {bios}")
                bios_info["available"]["bios_datfile"] = {
                    "text": link_text,
                    "url": link_url,
                }

            else:
                bios_info["unsupported"].setdefault(
                    link_text,
                    [],
                ).append(
                    {
                        "text": link_text,
                        "url": link_url,
                    }
                )

        inventory["bios"][bios] = bios_info

    return inventory


def validate_redump_inventory(inventory):
    """Reject a Redump inventory with missing or unusable download data."""
    systems = inventory.get("systems", {})
    bios = inventory.get("bios", {})

    system_dat_count = sum(
        bool(info.get("available", {}).get("datfile"))
        for info in systems.values()
    )

    bios_dat_count = sum(
        bool(info.get("available", {}).get("bios_datfile"))
        for info in bios.values()
    )

    if not systems:
        raise ValueError(
            "Redump inventory validation failed: no Systems were discovered."
        )

    if not bios:
        raise ValueError(
            "Redump inventory validation failed: no BIOS entries were discovered."
        )

    if system_dat_count == 0:
        raise ValueError(
            "Redump inventory validation failed: no System DAT links were found."
        )

    if bios_dat_count == 0:
        raise ValueError(
            "Redump inventory validation failed: no BIOS DAT links were found."
        )

    return True


def validate_redump_inventory_changes(old_inventory, new_inventory):
    """Reject suspiciously large losses of previously available DAT links."""
    for group_name, dat_type in (
        ("systems", "datfile"),
        ("bios", "bios_datfile"),
    ):
        old_entries = old_inventory.get(group_name, {})
        new_entries = new_inventory.get(group_name, {})

        previously_available = {
            name
            for name, info in old_entries.items()
            if info.get("available", {}).get(dat_type)
        }

        if not previously_available:
            continue

        still_available = {
            name
            for name in previously_available
            if new_entries.get(name, {}).get("available", {}).get(dat_type)
        }

        lost_count = len(previously_available - still_available)
        previous_count = len(previously_available)
        loss_percentage = (lost_count / previous_count) * 100

        if group_name == "systems":
            suspicious = lost_count >= 10 and loss_percentage >= 20
        else:
            suspicious = lost_count >= 3 and loss_percentage >= 50

        if suspicious:
            raise ValueError(
                "Redump inventory validation failed: "
                f"{group_name} lost {lost_count} of {previous_count} "
                f"previously available DAT links ({loss_percentage:.1f}%). "
                "Possible downloads page parsing failure."
            )

    return True


def split_redump_entries(inventory):
    supported_systems = []
    unavailable_systems = []
    supported_bios = []
    unavailable_bios = []

    for system, info in inventory["systems"].items():
        if info.get("available", {}).get("datfile"):
            supported_systems.append(system)
        else:
            unavailable_systems.append(system)

    for bios, info in inventory["bios"].items():
        if info.get("available", {}).get("bios_datfile"):
            supported_bios.append(bios)
        else:
            unavailable_bios.append(bios)

    return (
        sorted(supported_systems, key=str.casefold),
        sorted(unavailable_systems, key=str.casefold),
        sorted(supported_bios, key=str.casefold),
        sorted(unavailable_bios, key=str.casefold),
    )


def yaml_list(items, indent=4):
    """Return YAML list entries."""
    if not items:
        return " " * indent + "[]"

    return "\n".join(
        f'{" " * indent}- "{item}"'
        for item in items
    )


def write_first_run_redump_yaml(
    path,
    supported_systems,
    unavailable_systems,
    supported_bios,
    unavailable_bios,
):
    data = {
        "source": {
            "name": "Redump",
            "primary_url": PRIMARY_URL,
            "generated_from": "live Redump downloads inventory",
            "review_required": True,
        },
        "guidance": {
            "first_run": (
                "Move wanted Systems and BIOS entries from skip to download. "
                "Then delete redump_changes.yaml and run dat-curator again."
            ),
            "supported_content": (
                "Redump System DAT files, BIOS DAT files, "
                "and optional CUE/SBI ZIP archives."
            ),
            "companion_downloads": (
                "Set download_cuesheets and download_sbi in settings "
                "to true or false to choose which available companion "
                "ZIP archives to acquire for selected Systems."
            ),
        },
        "settings": dict(REDUMP_OPTION_DEFAULTS),
        "download": {
            "systems": [],
            "bios": [],
        },
        "skip": {
            "systems": supported_systems,
            "bios": supported_bios,
        },
        "unavailable": {
            "systems": unavailable_systems,
            "bios": unavailable_bios,
        },
        "romvault": {
            "romset_folder": "Redump",
            "bios_folder": "BIOS",
        },
    }

    with open(path, "w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, sort_keys=False, allow_unicode=True)


def write_first_run_changes_yaml(path):
    content = """# dat-curator Redump first-run review gate
#
# dat-curator stops while this file exists.

status: "first_run_setup_required"

message: >
  Redump has been scanned for the first time and redump.yaml has been created.
  All available platforms have been placed in the skip section by default.
  Move any platforms you want into the download section and review the
  CUE/SBI preferences under settings. Save redump.yaml, then delete this
  file and run dat-curator again.

required_action:
  - "Review config/sources/redump.yaml"
  - "Move wanted platforms from skip to download"
  - "Review settings.download_cuesheets and settings.download_sbi"
  - "Save config/sources/redump.yaml"
  - "Delete config/sources/redump_changes.yaml"
  - "Run dat-curator again"
"""

    path.write_text(content, encoding="utf-8")


def write_inventory_state(path, inventory, html_source):
    state = {
        "source": "Redump",
        "html_source": html_source,
        "system_count": len(inventory.get("systems", {})),
        "bios_count": len(inventory.get("bios", {})),
        "inventory": inventory,
    }

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".redump-inventory-", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(state, handle, indent=2, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_inventory_state(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)["inventory"]


def approved_retirements(inventory):
    """Names explicitly retired through completed review; never current entries."""
    raw = inventory.get("approved_retirements", {})
    if not isinstance(raw, dict) or set(raw) - {"systems", "bios"}:
        raise ValueError("Invalid Redump approved retirement metadata.")
    result = {}
    for group in ("systems", "bios"):
        entries = raw.get(group, [])
        if (not isinstance(entries, list) or any(not isinstance(n, str) for n in entries)
                or len(set(entries)) != len(entries) or set(entries) & set(normalise_redump_inventory_groups(inventory)[group])):
            raise ValueError("Invalid Redump approved retirement entries.")
        result[group] = set(entries)
    return result


def carry_redump_retirements(old, new, changes=None):
    """Carry approval only while absent; add new approvals only after review."""
    previous = approved_retirements(old)
    new["approved_retirements"] = {
        group: sorted((previous[group] | set((changes or {}).get(group, {}).get("removed", [])))
                      - set(new[group]), key=str.casefold)
        for group in ("systems", "bios")
    }


def parse_redump_entry_list(path, section_name, group_name):
    """Return entries from a Redump YAML section and group."""
    if not path.exists():
        return []

    with path.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    section = config.get(section_name, {})

    return section.get(group_name, [])


def get_content_disposition_filename(headers):
    content_disposition = headers.get("Content-Disposition")
    if not content_disposition:
        return None

    message = Message()
    message["Content-Disposition"] = content_disposition

    return message.get_filename()


def filename_from_url(url):
    if not url:
        return None

    parsed = urlparse(url)
    filename = Path(unquote(parsed.path)).name

    if not filename:
        return None

    return filename


def head_download_endpoint(url, timeout=120):
    request = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final_url = response.geturl()

            filename = get_content_disposition_filename(response.headers)

            if not filename:
                filename = Path(unquote(urlparse(final_url).path)).name

            return {
                "filename": filename,
                "size": response.headers.get("Content-Length"),
                "last_modified": response.headers.get("Last-Modified"),
                "etag": response.headers.get("ETag"),
                "error": None,
            }

    except (
        OSError,
        urllib.error.URLError,
        urllib.error.HTTPError,
        TimeoutError,
        ConnectionResetError,
    ) as error:
        return {
            "filename": None,
            "size": None,
            "last_modified": None,
            "etag": None,
            "error": str(error),
        }


def latest_local_dat_file(platform_folder, artefact_type, logger=None):
    if not platform_folder.exists():
        if logger:
            logger.log("    Archive lookup: folder does not exist")
        return None, None

    version_folders = [
        folder for folder in platform_folder.iterdir()
        if folder.is_dir()
    ]

    version_folders.sort(key=lambda folder: folder.name, reverse=True)

    for folder in version_folders:
        for file_path in sorted(folder.iterdir()):
            if not file_path.is_file():
                continue

            filename = file_path.name

            if artefact_type == "datfile":
                if " Datfile " in filename and " BIOS Datfile " not in filename:
                    return filename, extract_version_from_filename(filename)

            elif artefact_type == "bios_datfile":
                if (
                    " BIOS Datfile " in filename
                    or " BIOS Images " in filename
                ):
                    return filename, extract_version_from_filename(filename)

    return None, None


def extract_version_from_filename(filename):
    if not filename:
        return None

    # Full timestamp, e.g. (2026-05-10 09-53-06)
    matches = re.findall(r"\((\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2})\)", filename)
    if matches:
        return matches[-1]

    # Date-only version, e.g. (2010-09-13)
    matches = re.findall(r"\((\d{4}-\d{2}-\d{2})\)", filename)
    if matches:
        return matches[-1]

    return None


def version_folder_name(version):
    return version.replace(" ", "_")


def archive_kind(artefact_type):
    return {"datfile": "dat", "bios_datfile": "bios_dat"}.get(artefact_type, artefact_type)


def require_safe_archive_path(path):
    """Reject links, reparse points and non-directory parent objects."""
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Unsafe archive directory: {parent}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Unsafe archive file: {path}")
    return True


def valid_archive_file(path, artefact_type, *, filename=None):
    """Check the existing archive without downloading, never follow unsafe objects."""
    if not require_safe_archive_path(path):
        return False
    filename = filename or path.name
    suffix = Path(filename).suffix.casefold()
    kind = archive_kind(artefact_type)
    if classify_redump_file(filename) != kind:
        return False
    try:
        if path.stat().st_size == 0:
            return False
        if suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                if kind in ("dat", "bios_dat"):
                    members = zip_deployment_members(archive)
                    dats = [m for relative, m in members
                            if Path(relative).suffix.casefold() in (".dat", ".xml")]
                    if len(dats) != 1 or dats[0].file_size == 0:
                        return False
                return archive.testzip() is None
        if kind in ("dat", "bios_dat") and suffix in (".dat", ".xml"):
            with path.open("rb") as stream:
                prefix = stream.read(1024).lstrip().lower()
            return bool(prefix) and not prefix.startswith((b"<html", b"<!doctype html"))
    except (OSError, zipfile.BadZipFile, ArchiveInspectionError, RuntimeError, EOFError):
        return False
    return False


def version_matches(published, actual, artefact_type):
    if not published or not actual:
        return False
    if artefact_type == "bios_datfile":
        return actual[:10] == published
    return actual == published


def cached_dat_for_version(platform_folder, published, artefact_type):
    """Find an unambiguous existing DAT for exactly the published version."""
    if not published:
        return None
    # A missing archive parent is normal; a link or non-directory is not.
    require_safe_archive_path(platform_folder / "placeholder")
    if not platform_folder.exists():
        return None
    matches = []
    for folder in platform_folder.iterdir():
        if not (folder.name == version_folder_name(published)
                or (artefact_type == "bios_datfile" and folder.name.startswith(published + "_"))):
            continue
        require_safe_archive_path(folder / "placeholder")
        if not folder.is_dir():
            raise ValueError(f"Invalid archive version directory: {folder}")
        for path in folder.iterdir():
            if (classify_redump_file(path.name) == archive_kind(artefact_type)
                    and version_matches(published, extract_version_from_filename(path.name), artefact_type)):
                if valid_archive_file(path, artefact_type):
                    matches.append(path)
    if len(matches) > 1:
        raise ValueError(f"Ambiguous cached DAT version: {platform_folder} / {published}")
    return matches[0] if matches else None


def download_file(url, destination, timeout=300, *, artefact_type):
    """Publish only a complete, validated download; retain an old file on failure."""
    validate_windows_parts(destination.name)
    require_safe_archive_path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    request = urllib.request.Request(
        url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            filename = get_content_disposition_filename(response.headers)
            if filename and filename != destination.name:
                raise ValueError("Redump filename changed between metadata and download.")
            length = response.headers.get("Content-Length")
            with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".part", delete=False) as out:
                temporary = Path(out.name)
                shutil.copyfileobj(response, out, length=1024*1024)
            if length is not None and temporary.stat().st_size != int(length):
                raise OSError("Incomplete Redump download.")
        if not valid_archive_file(temporary, artefact_type, filename=destination.name):
            raise ValueError(f"Invalid downloaded Redump archive: {destination.name}")
        require_safe_archive_path(destination)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def get_single_url(platform_info, artefact_type):
    """Return the URL for a single Redump download offering."""
    link = platform_info.get("available", {}).get(artefact_type)

    if not link:
        return None

    return link.get("url")


def get_all_related_artefacts(platform_info, enabled_types=("cuesheets",)):
    artefacts = []

    for artefact_type in enabled_types:
        for link in platform_info["available"].get(artefact_type, []):
            artefacts.append(
                {
                    "type": artefact_type,
                    "url": link["url"],
                }
            )

    return artefacts


def redump_dat_variant_matches(platform_info, filename):
    """Keep decrypted archives separate from ordinary and Extras DATs."""
    is_decrypted = (
        platform_info.get("available", {}).get("datfile", {}).get("text")
        == "Decrypted Datfile"
    )
    filename_is_decrypted = " - decrypted - datfile " in filename.casefold()
    return is_decrypted == filename_is_decrypted


def process_redump_dat_type(
    platform, platform_info, archive_root, artefact_type, label, logger,
):
    """Return the verified DAT archive path, download flag and error outcome."""
    url = get_single_url(platform_info, artefact_type)
    if not url:
        return None, False, RESULT_METADATA_FAILURE
    logger.progress(f"Redump: checking {platform} {label}.")
    logger.log(f"  {label}:")
    logger.log(f"    URL: {url}")
    published = platform_info.get("published_version")
    if not isinstance(published, str) or not published:
        published = None
    folder_name = redump_archive_folder_name(platform, artefact_type)
    try:
        if len(validate_windows_parts(folder_name)) != 1:
            raise ValueError(f"Unsafe archive folder: {folder_name}")
        platform_folder = archive_root / folder_name
        cached = cached_dat_for_version(platform_folder, published, artefact_type)
        if cached is not None:
            if not redump_dat_variant_matches(platform_info, cached.name):
                raise ValueError(f"Unexpected Redump DAT variant: {cached.name}")
            logger.log(f"    Published version: {published}")
            logger.log(f"    Status: skipped - verified cached archive: {cached.name}")
            return cached, False, None

        head = head_download_endpoint(url)
        if head.get("error"):
            logger.log(f"    Status: failed - metadata check failed: {head['error']}")
            return None, False, RESULT_METADATA_FAILURE
        filename = head["filename"]
        version = extract_version_from_filename(filename)
        if not filename or not version or len(validate_windows_parts(filename)) != 1:
            raise ValueError("Unable to determine safe DAT filename/version.")
        if classify_redump_file(filename) != archive_kind(artefact_type):
            raise ValueError(f"Unexpected Redump DAT filename: {filename}")
        if not redump_dat_variant_matches(platform_info, filename):
            raise ValueError(f"Unexpected Redump DAT variant: {filename}")
        if published and not version_matches(published, version, artefact_type):
            raise ValueError(
                f"Published version {published} differs from endpoint version {version}; "
                "retry after the Downloads page and archive agree."
            )
        destination = platform_folder / version_folder_name(version) / filename
        # Validate the derived directory as well as the filename itself.
        validate_windows_parts(version_folder_name(version))
        logger.log(f"    Online filename: {filename}")
        logger.log(f"    Online version: {version}")
        if valid_archive_file(destination, artefact_type):
            logger.log("    Status: skipped - verified existing archive")
            return destination, False, None
        logger.progress(f"Redump: downloading {platform} {label}.")
        download_file(url, destination, artefact_type=artefact_type)
        logger.log(f"    Saved to: {destination}")
        return destination, True, None
    except (OSError, TimeoutError) as error:
        logger.log(f"    Status: failed - {error}")
        return None, False, RESULT_NETWORK_FAILURE
    except (ValueError, ArchiveInspectionError) as error:
        logger.log(f"    Status: failed - {error}")
        return None, False, RESULT_METADATA_FAILURE


def obtain_redump_companions(platform, info, version_folder, enabled_types, logger):
    """Reuse valid companions from this DAT version; retry missing enabled ones."""
    errors = []
    acquired = []
    for artefact in get_all_related_artefacts(info, enabled_types):
        kind = artefact["type"]
        try:
            candidates = [
                path for path in version_folder.iterdir()
                if classify_redump_file(path.name) == kind
                and valid_archive_file(path, kind)
            ]
            # One advertised link and one matching file in the same DAT-version
            # directory are sufficient; multiple offerings require filename discovery.
            if len(info["available"].get(kind, [])) == 1 and len(candidates) == 1:
                logger.log(f"    {kind}: skipped - verified cached archive: {candidates[0].name}")
                acquired.append(candidates[0])
                continue
            head = head_download_endpoint(artefact["url"])
            filename = head.get("filename")
            if head.get("error") or not filename or len(validate_windows_parts(filename)) != 1:
                raise ValueError(f"Unable to determine {kind} filename: {head.get('error')}")
            if classify_redump_file(filename) != kind:
                raise ValueError(f"Unexpected {kind} filename: {filename}")
            destination = version_folder / filename
            if not valid_archive_file(destination, kind):
                logger.progress(f"Redump: downloading {platform} {kind}.")
                download_file(artefact["url"], destination, artefact_type=kind)
                logger.log(f"    Saved to: {destination}")
            if destination in acquired:
                raise ValueError(f"Duplicate companion destination: {destination}")
            acquired.append(destination)
        except (OSError, TimeoutError) as error:
            logger.log(f"    Status: failed - {error}")
            errors.append(RESULT_NETWORK_FAILURE)
        except (ValueError, ArchiveInspectionError) as error:
            logger.log(f"    Status: failed - {error}")
            errors.append(RESULT_METADATA_FAILURE)
    return acquired, errors


def process_selected_redump_entries(redump_yaml, inventory, project_root, logger):
    selection = load_yaml(redump_yaml)
    preferences = read_redump_options(redump_yaml)
    companion_types = tuple(
        artefact_type
        for option, artefact_type in (("download_cuesheets", "cuesheets"), ("download_sbi", "sbi"))
        if preferences[option]
    )
    logger.log(
        "Redump companion downloads: "
        f"CUE={preferences['download_cuesheets']}, SBI={preferences['download_sbi']}"
    )
    selected_systems = parse_redump_entry_list(
        redump_yaml,
        "download",
        "systems",
    )
    selected_bios = parse_redump_entry_list(
        redump_yaml,
        "download",
        "bios",
    )

    if not selected_systems and not selected_bios:
        logger.log("No Redump Systems or BIOS entries selected for download.")
        print(
            "Edit config/sources/redump.yaml and move wanted Systems "
            "or BIOS entries into the download section."
        )
        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=RESULT_COMPLETED,
            message="No Redump Systems or BIOS entries selected for download.",
        )

    archive_root = project_root / "data" / "archive" / "redump"
    try:
        folders = [
            redump_archive_folder_name(name, kind)
            for entries, kind in ((selected_systems, "datfile"), (selected_bios, "bios_datfile"))
            for name in entries
        ]
        if len(folders) != len({name.casefold() for name in folders}):
            raise ValueError("Selected Redump entries collide in the archive.")
        for name in folders:
            if len(validate_windows_parts(name)) != 1:
                raise ValueError(f"Unsafe archive folder: {name}")
        require_safe_archive_path(archive_root / "placeholder")
        archive_root.mkdir(parents=True, exist_ok=True)
    except (ValueError, OSError) as error:
        return SourceResult(
            "redump", "Redump", RESULT_METADATA_FAILURE,
            "Redump archive configuration could not be trusted.", [str(error)]
        )

    error_outcomes = []
    acquired_files = {}

    sorted_systems = sorted(selected_systems, key=str.casefold)
    sorted_bios = sorted(selected_bios, key=str.casefold)
    total_entries = len(sorted_systems) + len(sorted_bios)

    logger.report_progress(
        source="redump",
        phase="checking_entries",
        current=0,
        total=total_entries,
        message=(
            f"Preparing to check {len(sorted_systems)} Systems "
            f"and {len(sorted_bios)} BIOS entries..."
        ),
    )

    logger.log("Loaded Redump configuration.")
    logger.progress(
        f"Redump: {len(sorted_systems)} Systems and "
        f"{len(sorted_bios)} BIOS entries selected."
    )

    for index, system in enumerate(sorted_systems, start=1):
        print()

        logger.report_progress(
            source="redump",
            phase="checking_systems",
            current=index - 1,
            total=total_entries,
            item=system,

            message=(
                f"Checking entry {index}/{total_entries} "
                f"(System): {system}"
            ),
        )

        logger.log(f"Checking Redump System: {system}")

        system_info = inventory["systems"].get(system)

        if not system_info:
            logger.log(
                "  Status: skipped - System not found in Redump inventory"
            )
            error_outcomes.append(RESULT_METADATA_FAILURE)
            continue

        main_dat, _, main_dat_error = (
            process_redump_dat_type(
                platform=system,
                platform_info=system_info,
                archive_root=archive_root,
                artefact_type="datfile",
                label="DAT",
                logger=logger,
            )
        )

        if main_dat_error or main_dat is None:
            error_outcomes.append(
                main_dat_error or RESULT_METADATA_FAILURE
            )
            continue

        companions, companion_errors = obtain_redump_companions(
            system, system_info, main_dat.parent, companion_types, logger,
        )
        acquired_files[("systems", system)] = [main_dat, *companions]
        error_outcomes.extend(companion_errors)

    for index, bios in enumerate(sorted_bios, start=1):
        print()

        logger.report_progress(
            source="redump",
            phase="checking_bios",
            current=len(sorted_systems) + index - 1,
            total=total_entries,
            item=bios,
            message=(
                f"Checking entry {len(sorted_systems) + index}/{total_entries} "
                f"(BIOS): {bios}"
            ),
        )

        logger.log(f"Checking Redump BIOS: {bios}")

        bios_info = inventory["bios"].get(bios)

        if not bios_info:
            logger.log(
                "  Status: skipped - BIOS not found in Redump inventory"
            )
            error_outcomes.append(RESULT_METADATA_FAILURE)
            continue

        bios_dat, _, bios_error = process_redump_dat_type(
            platform=bios,
            platform_info=bios_info,
            archive_root=archive_root,
            artefact_type="bios_datfile",
            label="BIOS DAT",
            logger=logger,
        )

        if bios_error or bios_dat is None:
            error_outcomes.append(bios_error or RESULT_METADATA_FAILURE)
        else:
            acquired_files[("bios", bios)] = [bios_dat]

    logger.report_progress(
        source="redump",
        phase="checking_complete",
        current=total_entries,
        total=total_entries,
        message="Finished checking selected Redump entries.",
    )

    if error_outcomes:
        print()
        logger.log("Redump processing completed with errors.")
        logger.log(
            "Deployment skipped to avoid updating the DAT destination "
            "from a partial source run."
        )

        if RESULT_METADATA_FAILURE in error_outcomes:
            outcome = RESULT_METADATA_FAILURE
            message = (
                "Redump metadata could not be trusted for one or more "
                "selected entries."
            )
        elif RESULT_NETWORK_FAILURE in error_outcomes:
            outcome = RESULT_NETWORK_FAILURE
            message = (
                "Redump failed because one or more online resources "
                "were unavailable."
            )
        else:
            outcome = RESULT_METADATA_FAILURE
            message = (
                "Redump failed due to one or more source processing errors."
            )

        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=outcome,
            message=message,
            details=[
                "Deployment was skipped to avoid updating the DAT destination "
                "from a partial source run."
            ],
        )

    logger.report_progress(
        source="redump",
        phase="deploying",
        message="Deploying selected Redump DATs to the configured destination...",
    )

    try:
        deploy_selected_redump_entries(
            project_root=project_root,
            selected_systems=sorted_systems,
            selected_bios=sorted_bios,
            logger=logger,
            acquired_files=acquired_files,
            inventory=inventory,
            selection=selection,
        )

    except DeploymentError as error:
        print()
        logger.log(f"Deployment failed: {error}")
        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=RESULT_DEPLOYMENT_FAILURE,
            message="Redump deployment failed.",
            details=[str(error)],
        )

    return SourceResult(
        source_name="redump",
        source_label="Redump",
        outcome=RESULT_COMPLETED,
        message="Redump completed successfully.",
    )


def find_duplicate_redump_entries(redump_yaml):
    duplicates = {}

    for group_name in ("systems", "bios"):
        sections = {
            "download": parse_redump_entry_list(
                redump_yaml,
                "download",
                group_name,
            ),
            "skip": parse_redump_entry_list(
                redump_yaml,
                "skip",
                group_name,
            ),
            "unavailable": parse_redump_entry_list(
                redump_yaml,
                "unavailable",
                group_name,
            ),
        }

        entry_sections = {}

        for section, entries in sections.items():
            for entry in entries:
                entry_sections.setdefault(entry, []).append(section)

        group_duplicates = {
            entry: found_sections
            for entry, found_sections in entry_sections.items()
            if len(found_sections) > 1
        }

        if group_duplicates:
            duplicates[group_name] = group_duplicates

    return duplicates


def write_redump_yaml_validation_gate(path, duplicates):
    lines = [
        "# dat-curator Redump YAML validation gate\n",
        "#\n",
        "# dat-curator stops while this file exists.\n",
        "\n",
        'status: "redump_yaml_validation_failed"\n',
        "\n",
        "message: >\n",
        "  Duplicate entries were found in redump.yaml.\n",
        "  Each entry must appear in only one section within its group:\n",
        "  download, skip, or unavailable.\n",
        "  Fix redump.yaml, then delete this file and run dat-curator again.\n",
        "\n",
        "duplicates:\n",
    ]

    for group_name, entries in sorted(duplicates.items()):
        lines.append(f"  {group_name}:\n")

        for entry, sections in sorted(entries.items(), key=lambda item: item[0].casefold()):
            escaped_entry = entry.replace('"', '\\"')
            lines.append(f'    - entry: "{escaped_entry}"\n')
            lines.append("      sections:\n")

            for section in sections:
                lines.append(f'        - "{section}"\n')

    path.write_text("".join(lines), encoding="utf-8")


def platform_has_supported_content(info):
    return bool(info.get("available"))


def redump_entry_availability(info):
    if info is None:
        return "missing"

    if platform_has_supported_content(info):
        return "available"

    return "unavailable"


def platform_supported_download_types(info):
    """Return the supported Redump download types offered for a platform."""
    available = info.get("available", {})

    return set(available) - {"sbi"}


def platform_unsupported_download_types(info):
    """Return unsupported types, excluding the now-supported Extras DAT link.

    Historic inventories stored Extras Datfile under the parent System's
    unsupported types. It is now represented as a separate System instead.
    This avoids an unrelated download-type review gate during the transition.
    """
    return set(info.get("unsupported", {})) - {"Extras Datfile"}


def normalise_redump_inventory_groups(inventory):
    """Return Redump inventory as independent Systems and BIOS groups."""
    if "systems" in inventory and "bios" in inventory:
        return {
            "systems": inventory["systems"],
            "bios": inventory["bios"],
        }

    systems = {}
    bios = {}

    for name, info in inventory.get("platforms", {}).items():
        available = dict(info.get("available", {}))
        unsupported = dict(info.get("unsupported", {}))

        bios_datfiles = available.pop("bios_datfile", None)

        systems[name] = {
            "available": available,
            "unsupported": unsupported,
        }

        if bios_datfiles:
            bios[name] = {
                "available": {
                    "bios_datfile": bios_datfiles,
                },
                "unsupported": {},
            }

    return {
        "systems": systems,
        "bios": bios,
    }


def compare_redump_inventories(old_inventory, new_inventory):
    old_groups = normalise_redump_inventory_groups(old_inventory)
    new_groups = normalise_redump_inventory_groups(new_inventory)

    changes = {}

    for group_name in ("systems", "bios"):
        old_entries = old_groups[group_name]
        new_entries = new_groups[group_name]

        old_names = set(old_entries)
        new_names = set(new_entries)

        added = sorted(new_names - old_names, key=str.casefold)
        removed = sorted(old_names - new_names, key=str.casefold)

        availability_changed = []
        download_types_changed = []

        for entry in sorted(old_names & new_names, key=str.casefold):
            old_info = old_entries[entry]
            new_info = new_entries[entry]

            old_status = redump_entry_availability(old_info)
            new_status = redump_entry_availability(new_info)

            if old_status != new_status:
                availability_changed.append(
                    {
                        "entry": entry,
                        "from": old_status,
                        "to": new_status,
                    }
                )

            old_supported = platform_supported_download_types(old_info)
            new_supported = platform_supported_download_types(new_info)

            old_unsupported = platform_unsupported_download_types(old_info)
            new_unsupported = platform_unsupported_download_types(new_info)

            supported_added = sorted(new_supported - old_supported)
            supported_removed = sorted(old_supported - new_supported)

            unsupported_added = sorted(new_unsupported - old_unsupported)
            unsupported_removed = sorted(old_unsupported - new_unsupported)

            if (
                supported_added
                or supported_removed
                or unsupported_added
                or unsupported_removed
            ):
                download_types_changed.append(
                    {
                        "entry": entry,
                        "supported_added": supported_added,
                        "supported_removed": supported_removed,
                        "unsupported_added": unsupported_added,
                        "unsupported_removed": unsupported_removed,
                    }
                )

        changes[group_name] = {
            "added": added,
            "removed": removed,
            "availability_changed": availability_changed,
            "download_types_changed": download_types_changed,
        }

    return changes


def redump_inventory_has_changes(changes):
    for group_name in ("systems", "bios"):
        group_changes = changes[group_name]

        if (
            group_changes["added"]
            or group_changes["removed"]
            or group_changes["availability_changed"]
            or group_changes["download_types_changed"]
        ):
            return True

    return False


def write_redump_inventory_changes_gate(path, changes):
    lines = [
        "# dat-curator Redump inventory changes gate\n",
        "#\n",
        "# dat-curator stops while this file exists.\n",
        "\n",
        'status: "redump_inventory_changes_detected"\n',
        "\n",
        "message: >\n",
        "  Changes were detected in the Redump downloads inventory.\n",
        "  Review these changes before continuing.\n",
        "\n",
        "changes:\n",
    ]

    for group_name in ("systems", "bios"):
        group_changes = changes[group_name]

        lines.append(f"  {group_name}:\n")

        lines.append("    added:\n")
        if group_changes["added"]:
            for entry in group_changes["added"]:
                escaped = entry.replace('"', '\\"')
                lines.append(f'      - "{escaped}"\n')
        else:
            lines.append("      []\n")

        lines.append("    removed:\n")
        if group_changes["removed"]:
            for entry in group_changes["removed"]:
                escaped = entry.replace('"', '\\"')
                lines.append(f'      - "{escaped}"\n')
        else:
            lines.append("      []\n")

        lines.append("    availability_changed:\n")
        if group_changes["availability_changed"]:
            for item in group_changes["availability_changed"]:
                escaped_entry = item["entry"].replace('"', '\\"')
                lines.append(f'      - entry: "{escaped_entry}"\n')
                lines.append(f'        from: "{item["from"]}"\n')
                lines.append(f'        to: "{item["to"]}"\n')
        else:
            lines.append("      []\n")

        lines.append("    download_types_changed:\n")
        if group_changes["download_types_changed"]:
            for item in group_changes["download_types_changed"]:
                escaped_entry = item["entry"].replace('"', '\\"')
                lines.append(f'      - entry: "{escaped_entry}"\n')

                for field in (
                    "supported_added",
                    "supported_removed",
                    "unsupported_added",
                    "unsupported_removed",
                ):
                    lines.append(f"        {field}:\n")

                    if item[field]:
                        for download_type in item[field]:
                            escaped_type = download_type.replace('"', '\\"')
                            lines.append(f'          - "{escaped_type}"\n')
                    else:
                        lines.append("          []\n")
        else:
            lines.append("      []\n")

    lines.append("\nrequired_action:\n")
    lines.append('  - "Review config/sources/redump_changes.yaml"\n')
    lines.append(
        '  - "Run python -m dat_curator review redump or use the GUI"\n'
    )
    lines.append('  - "Do not delete this later review gate manually"\n')
    lines.append('  - "Run dat-curator again"\n')

    path.write_text("".join(lines), encoding="utf-8")


def migrate_legacy_redump_yaml(redump_yaml, inventory):
    """Migrate legacy Redump platform lists to Systems and BIOS groups."""
    if not redump_yaml.exists():
        return False

    with redump_yaml.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    sections = ("download", "skip", "unavailable")

    uses_legacy_schema = any(
        "platforms" in config.get(section_name, {})
        for section_name in sections
    )

    if not uses_legacy_schema:
        return False

    guidance = config.setdefault("guidance", {})

    guidance["first_run"] = (
        "Move wanted Systems and BIOS entries from skip to download. "
        "Then delete redump_changes.yaml and run dat-curator again."
    )

    guidance["supported_content"] = (
        "Redump System DAT files, BIOS DAT files, and Cuesheets."
    )

    for section_name in sections:
        section = config.setdefault(section_name, {})

        legacy_platforms = section.pop("platforms", [])
        section["systems"] = legacy_platforms

    if "bios" in inventory:
        bios_entries = sorted(
            (
                bios
                for bios, info in inventory["bios"].items()
                if info.get("available", {}).get("bios_datfile")
            ),
            key=str.casefold,
        )
    else:
        bios_entries = sorted(
            (
                system
                for system, info in inventory.get("platforms", {}).items()
                if info.get("available", {}).get("bios_datfile")
            ),
            key=str.casefold,
        )

    config["download"]["bios"] = []
    config["skip"]["bios"] = bios_entries
    config["unavailable"]["bios"] = []

    with redump_yaml.open("w", encoding="utf-8") as file:
        yaml.safe_dump(
            config,
            file,
            sort_keys=False,
            allow_unicode=True,
        )

    return True


def redump_graveyard_destination(graveyard_root, archive_folder_name):
    """Return a non-conflicting graveyard destination folder."""
    destination = graveyard_root / archive_folder_name

    if not destination.exists() and not destination.is_symlink():
        return destination

    timestamp = time.strftime("%Y%m%d_%H%M%S")
    destination = graveyard_root / f"{archive_folder_name}__{timestamp}"

    counter = 2

    while destination.exists() or destination.is_symlink():
        destination = graveyard_root / (
            f"{archive_folder_name}__{timestamp}_{counter}"
        )
        counter += 1

    return destination


def reconcile_redump_added_entries(
    redump_yaml,
    redump_changes,
    selected_additions=None,
    unavailable_additions=None,
):
    """Reconcile new entries into download, skip or unavailable."""
    if not redump_yaml.exists() or not redump_changes.exists():
        return False

    selected_additions = selected_additions or {}
    unavailable_additions = unavailable_additions or {}

    with redump_changes.open("r", encoding="utf-8") as file:
        gate = yaml.safe_load(file) or {}

    if gate.get("status") != "redump_inventory_changes_detected":
        return False

    changes = gate.get("changes", {})

    with redump_yaml.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    changed = False

    for group_name in ("systems", "bios"):
        added_entries = (
            changes.get(group_name, {}).get("added", []) or []
        )

        if not added_entries:
            continue

        download = config.setdefault("download", {}).setdefault(
            group_name,
            [],
        )
        skip = config.setdefault("skip", {}).setdefault(
            group_name,
            [],
        )
        unavailable = config.setdefault("unavailable", {}).setdefault(
            group_name,
            [],
        )

        selected = set(selected_additions.get(group_name, []))
        existing_entries = set(download) | set(skip) | set(unavailable)

        for entry in added_entries:
            if entry in existing_entries:
                continue

            if entry in unavailable_additions.get(group_name, ()):
                unavailable.append(entry)
            elif entry in selected:
                download.append(entry)
            else:
                skip.append(entry)

            existing_entries.add(entry)
            changed = True

        download.sort(key=str.casefold)
        skip.sort(key=str.casefold)
        unavailable.sort(key=str.casefold)

    if not changed:
        return False

    save_yaml_atomic(redump_yaml, config)

    return True


def reconcile_redump_removed_entries(
    project_root,
    redump_yaml,
    redump_changes,
):
    """Remove retired Redump entries and move archived content to the graveyard."""
    if not redump_yaml.exists() or not redump_changes.exists():
        return False

    with redump_changes.open("r", encoding="utf-8") as file:
        gate = yaml.safe_load(file) or {}

    if gate.get("status") != "redump_inventory_changes_detected":
        return False

    changes = gate.get("changes", {})

    with redump_yaml.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    archive_root = project_root / "data" / "archive" / "redump"
    graveyard_root = (
        project_root
        / "data"
        / "archive"
        / "dat_graveyard"
        / "redump"
    )

    changed = False

    for group_name, artefact_type in (
        ("systems", "datfile"),
        ("bios", "bios_datfile"),
    ):
        removed_entries = (
            changes.get(group_name, {}).get("removed", []) or []
        )

        for entry in removed_entries:
            for section_name in ("download", "skip", "unavailable"):
                section = config.setdefault(
                    section_name,
                    {},
                ).setdefault(
                    group_name,
                    [],
                )

                if entry in section:
                    section.remove(entry)
                    changed = True

            archive_folder_name = redump_archive_folder_name(
                entry,
                artefact_type,
            )

            source_folder = archive_root / archive_folder_name

            if source_folder.exists():
                graveyard_root.mkdir(
                    parents=True,
                    exist_ok=True,
                )

                destination = redump_graveyard_destination(
                    graveyard_root,
                    archive_folder_name,
                )

                shutil.move(
                    str(source_folder),
                    str(destination),
                )

                changed = True

    if not changed:
        return False

    for section_name in ("download", "skip", "unavailable"):
        for group_name in ("systems", "bios"):
            entries = (
                config
                .setdefault(section_name, {})
                .setdefault(group_name, [])
            )
            entries.sort(key=str.casefold)

    save_yaml_atomic(redump_yaml, config)

    return True


def complete_redump_review(
    project_root,
    redump_yaml,
    redump_changes,
    selected_additions=None,
):
    """Reconcile supported Redump changes and clear the review gate."""
    if not redump_changes.exists():
        return False

    state_dir = project_root / "data" / "state"
    redump_state = state_dir / REDUMP_STATE_JSON
    redump_pending_state = state_dir / REDUMP_PENDING_STATE_JSON

    if not redump_state.exists() or not redump_pending_state.exists():
        return False

    with redump_changes.open("r", encoding="utf-8") as file:
        gate = yaml.safe_load(file) or {}

    if gate.get("status") != "redump_inventory_changes_detected":
        return False

    changes = gate.get("changes", {})

    try:
        accepted_inventory = load_inventory_state(redump_state)
        pending_inventory = load_inventory_state(redump_pending_state)

        validate_redump_inventory(pending_inventory)
        validate_redump_inventory_changes(
            accepted_inventory,
            pending_inventory,
        )

        expected_changes = compare_redump_inventories(
            accepted_inventory,
            pending_inventory,
        )
        approved_retirements(accepted_inventory)

    except (OSError, ValueError, KeyError, TypeError):
        return False

    if changes != expected_changes:
        return False

    for group_name in ("systems", "bios"):
        group_changes = changes.get(group_name, {})

        if group_changes.get("availability_changed"):
            return False

        if group_changes.get("download_types_changed"):
            return False

    unavailable_additions = {
        group: {
            name for name in expected_changes[group]["added"]
            if not pending_inventory[group][name].get("available", {}).get(kind, {}).get("url")
        }
        for group, kind in (("systems", "datfile"), ("bios", "bios_datfile"))
    }
    reconcile_redump_added_entries(
        redump_yaml,
        redump_changes,
        selected_additions=selected_additions,
        unavailable_additions=unavailable_additions,
    )

    reconcile_redump_removed_entries(
        project_root,
        redump_yaml,
        redump_changes,
    )

    carry_redump_retirements(accepted_inventory, pending_inventory, expected_changes)
    with redump_pending_state.open("r", encoding="utf-8") as file:
        html_source = json.load(file)["html_source"]
    write_inventory_state(redump_pending_state, pending_inventory, html_source)
    redump_pending_state.replace(redump_state)
    redump_changes.unlink()

    return True


def migrate_legacy_redump_changes_gate(path):
    """Migrate an existing Redump review gate to Systems/BIOS format."""
    if not path.exists():
        return False

    with path.open("r", encoding="utf-8") as file:
        gate = yaml.safe_load(file) or {}

    if gate.get("status") != "redump_inventory_changes_detected":
        return False

    if "changes" in gate:
        return False

    legacy_keys = {
        "added_platforms",
        "removed_platforms",
        "availability_changed",
        "download_types_changed",
    }

    if not any(key in gate for key in legacy_keys):
        return False

    system_changes = {
        "added": gate.get("added_platforms", []) or [],
        "removed": gate.get("removed_platforms", []) or [],
        "availability_changed": [],
        "download_types_changed": [],
    }

    for item in gate.get("availability_changed", []) or []:
        system_changes["availability_changed"].append(
            {
                "entry": item.get("platform"),
                "from": item.get("from"),
                "to": item.get("to"),
            }
        )

    for item in gate.get("download_types_changed", []) or []:
        system_changes["download_types_changed"].append(
            {
                "entry": item.get("platform"),
                "supported_added": item.get("supported_added", []) or [],
                "supported_removed": item.get("supported_removed", []) or [],
                "unsupported_added": item.get("unsupported_added", []) or [],
                "unsupported_removed": item.get("unsupported_removed", []) or [],
            }
        )

    changes = {
        "systems": system_changes,
        "bios": {
            "added": [],
            "removed": [],
            "availability_changed": [],
            "download_types_changed": [],
        },
    }

    write_redump_inventory_changes_gate(path, changes)
    return True


def initialise_redump_first_run(sources_dir, cache_dir, state_dir, logger):
    project_root = sources_dir.parents[1]

    redump_yaml = sources_dir / REDUMP_YAML
    redump_changes = sources_dir / REDUMP_CHANGES_YAML
    redump_state = state_dir / REDUMP_STATE_JSON
    redump_pending_state = state_dir / REDUMP_PENDING_STATE_JSON

    if redump_yaml.exists() and redump_state.exists():
        saved_inventory = load_inventory_state(redump_state)

        migrated = migrate_legacy_redump_yaml(
            redump_yaml,
            saved_inventory,
        )

        if migrated:
            logger.log(
                "Migrated Redump configuration from platforms "
                "to Systems and BIOS groups."
            )

    if redump_changes.exists():
        migrated_gate = migrate_legacy_redump_changes_gate(
            redump_changes,
        )

        if migrated_gate:
            logger.log(
                "Migrated Redump review gate to Systems and BIOS groups."
            )

    if redump_changes.exists():
        logger.log("Redump changes gate detected.")
        if redump_pending_state.exists():
            logger.log("Run python -m dat_curator review redump or use the GUI.")
            logger.log("Do not delete this later review gate manually.")
        else:
            logger.log(f"Review and delete this file before running again: {redump_changes}")
        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Redump review gate is present.",
            details=[str(redump_changes)],
        )

    duplicates = find_duplicate_redump_entries(redump_yaml)

    if duplicates:
        write_redump_yaml_validation_gate(redump_changes, duplicates)

        print("Redump YAML validation failed.")
        print("Duplicate entries were found in redump.yaml.")
        print(f"Details written to: {redump_changes}")
        print()
        print("Fix redump.yaml, delete redump_changes.yaml, then run dat-curator again.")
        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=RESULT_CONFIG_FAILURE,
            message="Redump YAML validation failed.",
            details=[str(redump_changes)],
        )

    try:
        html, html_source, base_url = get_cached_or_fetch_html(cache_dir, logger)
    except (OSError, RuntimeError) as error:
        logger.log(f"Redump live downloads page failed: {error}")
        return SourceResult(
            source_name="redump", source_label="Redump",
            outcome=RESULT_NETWORK_FAILURE,
            message="Unable to obtain the current Redump downloads page.",
            details=[str(error)],
        )

    if not redump_yaml.exists():
        logger.log(f"Redump source used: {html_source}")

        logger.log("Parsing Redump platform inventory...")
        try:
            inventory = parse_redump_inventory(html, base_url)
            validate_redump_inventory(inventory)

        except ValueError as error:
            logger.log(f"Redump inventory validation failed: {error}")

            return SourceResult(
                source_name="redump",
                source_label="Redump",
                outcome=RESULT_METADATA_FAILURE,
                message="Redump downloads inventory could not be trusted.",
                details=[str(error)],
            )

        (
            supported_systems,
            unavailable_systems,
            supported_bios,
            unavailable_bios,
        ) = split_redump_entries(inventory)

        write_first_run_redump_yaml(
            redump_yaml,
            supported_systems=supported_systems,
            unavailable_systems=unavailable_systems,
            supported_bios=supported_bios,
            unavailable_bios=unavailable_bios,
        )

        write_first_run_changes_yaml(redump_changes)
        write_inventory_state(redump_state, inventory, html_source)

        logger.log("Redump first-run setup complete.")
        logger.log(f"Created: {redump_yaml}")
        logger.log(f"Created: {redump_changes}")
        logger.log(f"Created: {redump_state}")
        print()
        print("Next step:")
        print("  Edit config/sources/redump.yaml")
        print("  Move wanted Systems or BIOS entries from skip to download")
        print("  Review settings.download_cuesheets and settings.download_sbi")
        print("  Delete config/sources/redump_changes.yaml")
        print("  Run dat-curator again")
        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Redump first-run setup was created and requires review.",
            details=[
                str(redump_yaml),
                str(redump_changes),
                str(redump_state),
            ],
        )

    if not redump_state.exists():
        logger.log("Redump state missing. Rebuilding from downloads page...")
        try:
            inventory = parse_redump_inventory(html, base_url)
            validate_redump_inventory(inventory)

        except ValueError as error:
            logger.log(f"Redump inventory validation failed: {error}")

            return SourceResult(
                source_name="redump",
                source_label="Redump",
                outcome=RESULT_METADATA_FAILURE,
                message="Redump downloads inventory could not be trusted.",
                details=[str(error)],
            )

        write_inventory_state(redump_state, inventory, html_source)
    else:
        old_inventory = load_inventory_state(redump_state)

        logger.log("Checking Redump downloads inventory for changes...")
        try:
            new_inventory = parse_redump_inventory(html, base_url)
            validate_redump_inventory(new_inventory)
            validate_redump_inventory_changes(old_inventory, new_inventory)

        except ValueError as error:
            logger.log(f"Redump inventory validation failed: {error}")

            return SourceResult(
                source_name="redump",
                source_label="Redump",
                outcome=RESULT_METADATA_FAILURE,
                message="Redump downloads inventory could not be trusted.",
                details=[str(error)],
            )

        changes = compare_redump_inventories(old_inventory, new_inventory)

        if redump_inventory_has_changes(changes):
            write_redump_inventory_changes_gate(redump_changes, changes)
            write_inventory_state(redump_pending_state, new_inventory, html_source)

            print("Redump inventory changes detected.")
            print(f"Details written to: {redump_changes}")
            print()
            print("Run python -m dat_curator review redump or use the GUI.")
            print("Do not delete this later review gate manually.")
            return SourceResult(
                source_name="redump",
                source_label="Redump",
                outcome=RESULT_REVIEW_REQUIRED,
                message="Redump inventory changes require review.",
                details=[str(redump_changes),
                         "Run python -m dat_curator review redump or use the GUI."],
            )

        inventory = new_inventory
        carry_redump_retirements(old_inventory, inventory)
        write_inventory_state(redump_state, inventory, html_source)

    return process_selected_redump_entries(
        redump_yaml=redump_yaml,
        inventory=inventory,
        project_root=project_root,
        logger=logger,
    )
