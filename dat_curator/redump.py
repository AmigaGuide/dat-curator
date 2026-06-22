import json
import re
import time
import urllib.error
import urllib.request
import threading
import yaml
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote
from dat_curator import __version__

from .redump_deploy import DeploymentError, deploy_selected_redump_platforms
from .utils import redump_archive_folder_name
from .result import (
    RESULT_COMPLETED,
    RESULT_CONFIG_FAILURE,
    RESULT_DEPLOYMENT_FAILURE,
    RESULT_METADATA_FAILURE,
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)


PRIMARY_URL = "http://redump.org/downloads/"
MIRROR_URL = None

CACHE_MAX_AGE_SECONDS = 24 * 60 * 60

REDUMP_YAML = "redump.yaml"
REDUMP_CHANGES_YAML = "redump_changes.yaml"
REDUMP_CACHE_HTML = "redump_downloads.html"
REDUMP_CACHE_META_JSON = "redump_downloads_cache.json"
REDUMP_STATE_JSON = "redump_inventory.json"

SUPPORTED_COLUMNS = {
    "Cuesheets": "content",
    "Datfiles": "datfile",
    "BIOS Datfiles": "bios_datfile",
}

IGNORED_COLUMNS = {
    "Subchannels",
    "Disc Keys",
}


class RedumpDownloadsParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_statistics_table = False
        self.in_cell = False
        self.in_header = False

        self.current_row = []
        self.current_cell_text = []
        self.current_cell_links = []

        self.headers = []
        self.rows = []

        self._table_depth = 0
        self._current_link = None
        self._current_link_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag == "table" and attrs.get("class") == "statistics":
            self.in_statistics_table = True
            self._table_depth = 1
            return

        if not self.in_statistics_table:
            return

        if tag == "table":
            self._table_depth += 1

        elif tag == "tr":
            self.current_row = []

        elif tag == "td":
            self.in_cell = True
            self.in_header = False
            self.current_cell_text = []
            self.current_cell_links = []

        elif tag == "th":
            self.in_cell = True
            self.in_header = True
            self.current_cell_text = []
            self.current_cell_links = []

        elif tag == "a" and self.in_cell:
            self._current_link = attrs.get("href")
            self._current_link_text = []

    def handle_data(self, data):
        if self.in_cell:
            self.current_cell_text.append(data)

        if self._current_link is not None:
            self._current_link_text.append(data)

    def handle_endtag(self, tag):
        if not self.in_statistics_table:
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
                    "links": self.current_cell_links,
                    "is_header": self.in_header,
                }
            )

            self.in_cell = False
            self.in_header = False
            self.current_cell_text = []
            self.current_cell_links = []

        elif tag == "tr":
            if self.current_row:
                if all(cell["is_header"] for cell in self.current_row):
                    self.headers = [cell["text"] for cell in self.current_row]
                else:
                    self.rows.append(self.current_row)

            self.current_row = []

        elif tag == "table":
            self._table_depth -= 1
            if self._table_depth <= 0:
                self.in_statistics_table = False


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
            PRIMARY_URL.replace("/downloads/", "/"),
            headers={"User-Agent": "dat-curator/0.1"},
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
        headers={"User-Agent": "dat-curator/0.1"},
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace"), response.geturl()


def get_cached_or_fetch_html(cache_dir, logger):
    cache_file = cache_dir / REDUMP_CACHE_HTML
    cache_meta_file = cache_dir / REDUMP_CACHE_META_JSON

    if cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        if age < CACHE_MAX_AGE_SECONDS:
            html_source = "cache"
            base_url = PRIMARY_URL

            if cache_meta_file.exists():
                try:
                    cache_meta = json.loads(cache_meta_file.read_text(encoding="utf-8"))
                    html_source = cache_meta.get("html_source", "cache")
                    base_url = cache_meta.get("base_url", PRIMARY_URL)
                except json.JSONDecodeError:
                    pass

            logger.log(f"Using cached Redump downloads page from: {base_url}")
            return cache_file.read_text(encoding="utf-8"), html_source, base_url

    if not check_redump_homepage(logger):
        raise RuntimeError(
            "Redump homepage is not reachable. Please try again later."
        )

    html, final_url = fetch_with_progress(
        PRIMARY_URL,
        logger,
        timeout_seconds=600,
    )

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


def parse_redump_inventory(html, base_url):
    parser = RedumpDownloadsParser()
    parser.feed(html)

    inventory = {
        "source": "Redump",
        "primary_url": PRIMARY_URL,
        "base_url": base_url,
        "supported_columns": sorted(SUPPORTED_COLUMNS.values()),
        "ignored_columns": sorted(IGNORED_COLUMNS),
        "platforms": {},
    }

    headers = parser.headers

    for row in parser.rows:
        if not row:
            continue

        platform = row[0]["text"]
        if not platform:
            continue

        platform_info = {
            "available": {},
            "unsupported": {},
        }

        for index, cell in enumerate(row[1:], start=1):
            if index >= len(headers):
                continue

            column_name = headers[index]

            if not cell["links"]:
                continue

            links = [
                {
                    "text": link["text"],
                    "url": urljoin(base_url, link["href"]),
                }
                for link in cell["links"]
            ]

            if column_name == "Cuesheets":
                for link in links:
                    artefact_type = classify_content_link(link)
                    platform_info["available"].setdefault(artefact_type, []).append(link)

            elif column_name in SUPPORTED_COLUMNS:
                platform_info["available"][SUPPORTED_COLUMNS[column_name]] = links

            else:
                platform_info["unsupported"][column_name] = links

        inventory["platforms"][platform] = platform_info

    return inventory


def split_platforms(inventory):
    supported = []
    unavailable = []

    for platform, info in inventory["platforms"].items():
        if info["available"]:
            supported.append(platform)
        else:
            unavailable.append(platform)

    return sorted(supported), sorted(unavailable)


def yaml_list(items, indent=4):
    """Return YAML list entries."""
    if not items:
        return " " * indent + "[]"

    return "\n".join(
        f'{" " * indent}- "{item}"'
        for item in items
    )


def write_first_run_redump_yaml(path, supported_platforms, unavailable_platforms):
    content = f"""# dat-curator Redump configuration

source:
  name: "Redump"
  primary_url: "{PRIMARY_URL}"

  guidance_notes: >
    Redump provides optical disc preservation DAT files.

    This file is created during the first Redump run. All available
    platforms are placed in the skip section by default. Move any
    platforms you want dat-curator to obtain into the download section.

    Selecting a platform means dat-curator will obtain all supported
    Redump content for that platform.

  supported_content: >
    dat-curator currently supports Redump Datfiles, BIOS Datfiles,
    Cuesheets, and GDI files where Redump offers them.

  ignored_content: >
    Redump Subchannels and Disc Keys are intentionally ignored.

download:
  guidance_notes: >
    Platforms listed here will be downloaded and deployed.
    On first run this section is empty. Move wanted platforms here
    from the skip section.

  platforms:
{yaml_list([], indent=4)}

skip:
  guidance_notes: >
    Platforms listed here are available from Redump but will not be
    downloaded. Move platforms from here to download if you want them.

  platforms:
{yaml_list(supported_platforms, indent=4)}

unavailable:
  guidance_notes: >
    Platforms listed here are shown on Redump but currently have no
    supported downloadable content for dat-curator to obtain.

  platforms:
{yaml_list(unavailable_platforms, indent=4)}
"""

    path.write_text(content, encoding="utf-8")


def write_first_run_changes_yaml(path):
    content = """# dat-curator Redump first-run review gate
#
# dat-curator stops while this file exists.

status: "first_run_setup_required"

message: >
  Redump has been scanned for the first time and redump.yaml has been created.
  All available platforms have been placed in the skip section by default.
  Move any platforms you want into the download section, save redump.yaml,
  then delete this file and run dat-curator again.

required_action:
  - "Review config/sources/redump.yaml"
  - "Move wanted platforms from skip to download"
  - "Save config/sources/redump.yaml"
  - "Delete config/sources/redump_changes.yaml"
  - "Run dat-curator again"
"""

    path.write_text(content, encoding="utf-8")


def write_inventory_state(path, inventory, html_source):
    state = {
        "source": "Redump",
        "html_source": html_source,
        "platform_count": len(inventory["platforms"]),
        "inventory": inventory,
    }

    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def load_inventory_state(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)["inventory"]


def parse_redump_platform_list(path, section_name):
    """Return platform list from a Redump YAML section."""
    if not path.exists():
        return []

    with path.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}

    section = config.get(section_name, {})

    return section.get("platforms", [])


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
                if " BIOS Datfile " in filename:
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


def download_file(url, destination, timeout=300):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "dat-curator/0.1"},
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        destination.write_bytes(response.read())


def get_single_url(platform_info, artefact_type):
    links = platform_info["available"].get(artefact_type, [])
    if not links:
        return None

    return links[0]["url"]


def get_all_related_artefacts(platform_info):
    artefacts = []

    for artefact_type in ("datfile", "bios_datfile", "cuesheets", "gdi"):
        for link in platform_info["available"].get(artefact_type, []):
            artefacts.append(
                {
                    "type": artefact_type,
                    "url": link["url"],
                }
            )

    return artefacts


def process_redump_dat_type(
    platform,
    platform_info,
    archive_root,
    artefact_type,
    label,
    logger,
):
    url = get_single_url(platform_info, artefact_type)

    if not url:
        return None, False, False

    logger.progress(f"Redump: checking {platform} {label}.")
    logger.log(f"  {label}:")
    logger.log(f"    URL: {url}")

    head = head_download_endpoint(url)

    if head.get("error"):        
        logger.progress(f"Redump: {platform} {label} metadata check failed.")                
        logger.log(
            f"    Status: skipped - metadata check failed: {head['error']}"
        )
        return None, False, RESULT_METADATA_FAILURE

    online_filename = head["filename"]
    online_version = extract_version_from_filename(online_filename)

    platform_folder = archive_root / redump_archive_folder_name(platform, artefact_type)

    local_filename, local_version = latest_local_dat_file(
        platform_folder,
        artefact_type,
        logger=logger,
    )

    if local_filename:
        logger.log(f"    Local filename: {local_filename}")
        logger.log(f"    Local version: {local_version}")
    else:
        logger.log("    Local filename: none")
        logger.log("    Local version: none")

    logger.log(f"    Online filename: {online_filename}")
    logger.log(f"    Online version: {online_version}")

    if not online_filename or not online_version:
        logger.log("    Status: failed - unable to determine filename/version")
        return None, False, RESULT_METADATA_FAILURE

    version_folder = platform_folder / version_folder_name(online_version)
    destination = version_folder / online_filename

    if destination.exists():
        logger.progress(f"Redump: {platform} {label} already obtained.")        
        logger.log("    Status: skipped - already obtained")
        return version_folder, False, None

    version_folder.mkdir(parents=True, exist_ok=True)

    logger.progress(f"Redump: downloading {platform} {label}.")
    logger.log("    Status: downloading")

    try:
        download_file(url, destination)
    except (urllib.error.URLError, TimeoutError) as error:
        logger.progress(f"Redump: {platform} {label} download failed.")
        logger.log(f"    Status: failed - {error}")
        return None, False, RESULT_NETWORK_FAILURE

    logger.progress(f"Redump: downloaded {platform} {label}.")
    logger.log(f"    Saved to: {destination}")

    return version_folder, True, None


def process_selected_redump_platforms(redump_yaml, inventory, project_root, logger):
    selected_platforms = parse_redump_platform_list(redump_yaml, "download")

    if not selected_platforms:
        logger.log("No Redump platforms selected for download.")
        print("Edit config/sources/redump.yaml and move platforms into the download section.")
        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=RESULT_COMPLETED,
            message="No Redump platforms selected for download.",
        )

    archive_root = project_root / "data" / "archive" / "redump"
    archive_root.mkdir(parents=True, exist_ok=True)

    changed_platforms = set()
    error_outcomes = []

    logger.log("Loaded Redump configuration.")
    logger.progress(f"Redump: {len(selected_platforms)} platforms selected.")

    sorted_platforms = sorted(selected_platforms, key=str.casefold)

    for index, platform in enumerate(sorted_platforms, start=1):
        print()        
        logger.progress(
            f"Redump: {index}/{len(sorted_platforms)} {platform}"
        )                
        logger.log(f"Checking Redump platform: {platform}")

        platform_info = inventory["platforms"].get(platform)
        if not platform_info:
            logger.log("  Status: skipped - platform not found in Redump inventory")
            error_outcomes.append(RESULT_METADATA_FAILURE)
            continue

        main_version_folder, main_dat_changed, main_dat_error = process_redump_dat_type(
            platform=platform,
            platform_info=platform_info,
            archive_root=archive_root,
            artefact_type="datfile",
            label="DAT",
            logger=logger,
        )

        if main_dat_error or main_version_folder is None:
            error_outcomes.append(main_dat_error or RESULT_METADATA_FAILURE)
            continue

        if main_dat_changed:
            changed_platforms.add(platform)

        _, bios_dat_changed, bios_dat_error = process_redump_dat_type(
            platform=platform,
            platform_info=platform_info,
            archive_root=archive_root,
            artefact_type="bios_datfile",
            label="bios_datfile",
            logger=logger,
        )

        if bios_dat_error:
            error_outcomes.append(bios_dat_error)
            continue

        if bios_dat_changed:
            changed_platforms.add(platform)

        if not main_dat_changed:
            logger.progress(
                f"Redump: {platform} artefacts skipped because DAT is unchanged."
            )                
            for artefact in get_all_related_artefacts(platform_info):
                if artefact["type"] in ("datfile", "bios_datfile"):
                    continue

                logger.log(f"  {artefact['type']}:")
                logger.log("    Status: skipped - DAT unchanged")

            continue

        version_folder = main_version_folder

        for artefact in get_all_related_artefacts(platform_info):
            if artefact["type"] in ("datfile", "bios_datfile"):
                continue

            logger.log(f"  {artefact['type']}:")
            logger.log(f"    URL: {artefact['url']}")
            logger.progress(
                f"Redump: checking {platform} {artefact['type']}."
            )

            try:
                artefact_head = head_download_endpoint(artefact["url"])
            except (urllib.error.URLError, TimeoutError) as error:
                logger.log(f"    Status: failed - {error}")
                error_outcomes.append(RESULT_NETWORK_FAILURE)
                continue

            artefact_filename = artefact_head["filename"]

            if not artefact_filename:
                logger.log("    Status: failed - unable to determine filename")
                error_outcomes.append(RESULT_METADATA_FAILURE)
                continue

            artefact_destination = version_folder / artefact_filename

            if artefact_destination.exists():
                logger.log("    Status: skipped - already obtained")
                continue

            logger.progress(f"Redump: downloading {platform} {artefact['type']}.")
            logger.log("    Status: downloading")

            try:
                download_file(artefact["url"], artefact_destination)
            except (urllib.error.URLError, TimeoutError) as error:
                logger.log(f"    Status: failed - {error}")
                error_outcomes.append(RESULT_NETWORK_FAILURE)
                continue

            logger.progress(f"Redump: downloaded {platform} {artefact['type']}.")
            logger.log(f"    Saved to: {artefact_destination}")

    if error_outcomes:
        print()
        logger.log("Redump processing completed with errors.")
        logger.log("Deployment skipped to avoid updating RomVault from a partial source run.")

        if RESULT_METADATA_FAILURE in error_outcomes:
            outcome = RESULT_METADATA_FAILURE
            message = "Redump metadata could not be trusted for one or more selected platforms."
        elif RESULT_NETWORK_FAILURE in error_outcomes:
            outcome = RESULT_NETWORK_FAILURE
            message = "Redump failed because one or more online resources were unavailable."
        else:
            outcome = RESULT_METADATA_FAILURE
            message = "Redump failed due to one or more source processing errors."

        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=outcome,
            message=message,
            details=[
                "Deployment was skipped to avoid updating RomVault from a partial source run."
            ],
        )

    try:
        deploy_selected_redump_platforms(
            project_root=project_root,
            selected_platforms=sorted_platforms,
            logger=logger,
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


def find_duplicate_platform_entries(redump_yaml):
    sections = {
        "download": parse_redump_platform_list(redump_yaml, "download"),
        "skip": parse_redump_platform_list(redump_yaml, "skip"),
        "unavailable": parse_redump_platform_list(redump_yaml, "unavailable"),
    }

    platform_sections = {}

    for section, platforms in sections.items():
        for platform in platforms:
            platform_sections.setdefault(platform, []).append(section)

    duplicates = {
        platform: found_sections
        for platform, found_sections in platform_sections.items()
        if len(found_sections) > 1
    }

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
        "  Duplicate platform entries were found in redump.yaml.\n",
        "  Each platform must appear in only one section: download, skip, or unavailable.\n",
        "  Fix redump.yaml, then delete this file and run dat-curator again.\n",
        "\n",
        "duplicates:\n",
    ]

    for platform, sections in sorted(duplicates.items()):
        escaped_platform = platform.replace('"', '\\"')
        lines.append(f'  - platform: "{escaped_platform}"\n')
        lines.append("    sections:\n")
        for section in sections:
            lines.append(f'      - "{section}"\n')

    path.write_text("".join(lines), encoding="utf-8")


def platform_has_supported_content(info):
    return bool(info.get("available"))


def platform_availability(inventory, platform):
    info = inventory["platforms"].get(platform)

    if info is None:
        return "missing"

    if platform_has_supported_content(info):
        return "available"

    return "unavailable"


def compare_redump_inventories(old_inventory, new_inventory):
    old_platforms = set(old_inventory["platforms"])
    new_platforms = set(new_inventory["platforms"])

    added = sorted(new_platforms - old_platforms)
    removed = sorted(old_platforms - new_platforms)

    availability_changed = []

    for platform in sorted(old_platforms & new_platforms):
        old_status = platform_availability(old_inventory, platform)
        new_status = platform_availability(new_inventory, platform)

        if old_status != new_status:
            availability_changed.append(
                {
                    "platform": platform,
                    "from": old_status,
                    "to": new_status,
                }
            )

    return {
        "added": added,
        "removed": removed,
        "availability_changed": availability_changed,
    }


def redump_inventory_has_changes(changes):
    return bool(
        changes["added"]
        or changes["removed"]
        or changes["availability_changed"]
    )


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
        "  Review these changes, update redump.yaml if required, then delete this file\n",
        "  and run dat-curator again.\n",
        "\n",
    ]

    lines.append("added_platforms:\n")
    if changes["added"]:
        for platform in changes["added"]:
            escaped = platform.replace('"', '\\"')
            lines.append(f'  - "{escaped}"\n')
    else:
        lines.append("  []\n")

    lines.append("\nremoved_platforms:\n")
    if changes["removed"]:
        for platform in changes["removed"]:
            escaped = platform.replace('"', '\\"')
            lines.append(f'  - "{escaped}"\n')
    else:
        lines.append("  []\n")

    lines.append("\navailability_changed:\n")
    if changes["availability_changed"]:
        for item in changes["availability_changed"]:
            escaped_platform = item["platform"].replace('"', '\\"')
            lines.append(f'  - platform: "{escaped_platform}"\n')
            lines.append(f'    from: "{item["from"]}"\n')
            lines.append(f'    to: "{item["to"]}"\n')
    else:
        lines.append("  []\n")

    lines.append("\nrequired_action:\n")
    lines.append('  - "Review config/sources/redump_changes.yaml"\n')
    lines.append('  - "Edit config/sources/redump.yaml if required"\n')
    lines.append('  - "Delete config/sources/redump_changes.yaml"\n')
    lines.append('  - "Run dat-curator again"\n')

    path.write_text("".join(lines), encoding="utf-8")


def initialise_redump_first_run(sources_dir, cache_dir, state_dir, logger):
    project_root = sources_dir.parents[1]

    redump_yaml = sources_dir / REDUMP_YAML
    redump_changes = sources_dir / REDUMP_CHANGES_YAML
    redump_state = state_dir / REDUMP_STATE_JSON

    if redump_changes.exists():
        logger.log("Redump changes gate detected.")
        logger.log(f"Review and delete this file before running again: {redump_changes}")
        return SourceResult(
            source_name="redump",
            source_label="Redump",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Redump review gate is present.",
            details=[str(redump_changes)],
        )

    if not redump_yaml.exists():
        html, html_source, base_url = get_cached_or_fetch_html(cache_dir, logger)
        logger.log(f"Redump source used: {html_source}")

        logger.log("Parsing Redump platform inventory...")
        inventory = parse_redump_inventory(html, base_url)

        supported_platforms, unavailable_platforms = split_platforms(inventory)

        write_first_run_redump_yaml(
            redump_yaml,
            supported_platforms=supported_platforms,
            unavailable_platforms=unavailable_platforms,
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
        print("  Move wanted platforms from skip to download")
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

    duplicates = find_duplicate_platform_entries(redump_yaml)

    if duplicates:
        write_redump_yaml_validation_gate(redump_changes, duplicates)

        print("Redump YAML validation failed.")
        print("Duplicate platform entries were found in redump.yaml.")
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

    if not redump_state.exists():
        logger.log("Redump state missing. Rebuilding from downloads page...")
        html, html_source, base_url = get_cached_or_fetch_html(cache_dir, logger)
        inventory = parse_redump_inventory(html, base_url)
        write_inventory_state(redump_state, inventory, html_source)
    else:
        old_inventory = load_inventory_state(redump_state)

        logger.log("Checking Redump downloads inventory for changes...")
        html, html_source, base_url = get_cached_or_fetch_html(cache_dir, logger)
        new_inventory = parse_redump_inventory(html, base_url)

        changes = compare_redump_inventories(old_inventory, new_inventory)

        if redump_inventory_has_changes(changes):
            write_redump_inventory_changes_gate(redump_changes, changes)
            write_inventory_state(redump_state, new_inventory, html_source)

            print("Redump inventory changes detected.")
            print(f"Details written to: {redump_changes}")
            print()
            print("Review redump_changes.yaml, update redump.yaml if needed,")
            print("delete redump_changes.yaml, then run dat-curator again.")
            return SourceResult(
                source_name="redump",
                source_label="Redump",
                outcome=RESULT_REVIEW_REQUIRED,
                message="Redump inventory changes require review.",
                details=[str(redump_changes)],
            )

        inventory = new_inventory
        write_inventory_state(redump_state, inventory, html_source)

    return process_selected_redump_platforms(
        redump_yaml=redump_yaml,
        inventory=inventory,
        project_root=project_root,
        logger=logger,
    )
