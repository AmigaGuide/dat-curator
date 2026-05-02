import json
import re
import time
import urllib.error
import urllib.request
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote


PRIMARY_URL = "http://redump.org/downloads/"
MIRROR_URL = "https://old.redump.info/downloads/"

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


def fetch_url(url, timeout=120):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "dat-curator/0.1"},
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace"), response.geturl()


def get_cached_or_fetch_html(cache_dir):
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

            print(f"Using cached Redump downloads page from: {base_url}")
            return cache_file.read_text(encoding="utf-8"), html_source, base_url

    for url_name, url in (("primary", PRIMARY_URL), ("mirror", MIRROR_URL)):
        try:
            html, final_url = fetch_url(url)
            cache_file.write_text(html, encoding="utf-8")

            cache_meta = {
                "html_source": final_url,
                "base_url": final_url,
                "source_type": url_name,
                "cached_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            cache_meta_file.write_text(
                json.dumps(cache_meta, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

            print(f"Using Redump {url_name}: {final_url}")
            return html, final_url, final_url

        except (urllib.error.URLError, TimeoutError) as error:
            print(f"Redump {url_name} failed ({url}): {error}")

    raise RuntimeError("Unable to fetch Redump downloads page from primary or mirror URL.")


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
        "mirror_url": MIRROR_URL,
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


def yaml_list(items, indent=2):
    if not items:
        return " []\n"

    lines = ["\n"]
    prefix = " " * indent

    for item in items:
        escaped = item.replace('"', '\\"')
        lines.append(f'{prefix}- "{escaped}"\n')

    return "".join(lines)


def write_first_run_redump_yaml(path, supported_platforms, unavailable_platforms):
    content = f"""# dat-curator Redump configuration
#
# This file was generated from the Redump downloads page.
#
# First-run instructions:
# - All available platforms have been placed in "skip" by default.
# - Move any platforms you want from "skip" to "download".
# - Selecting a platform means dat-curator will obtain all supported content
#   Redump offers for that platform.
#
# For Redump, supported content currently means:
# - Datfiles
# - BIOS Datfiles
# - Cuesheets
# - GDI files, where offered
#
# Subchannels and Disc Keys are intentionally ignored.

source:
  name: "Redump"
  primary_url: "{PRIMARY_URL}"
  mirror_url: "{MIRROR_URL}"

# Platforms listed here will be downloaded.
# On first run this section is empty. Move wanted platforms here from "skip".
download:{yaml_list([])}
# Platforms listed here are available from Redump but will not be downloaded.
# Move platforms from here to "download" if you want them.
skip:{yaml_list(supported_platforms)}
# Platforms listed here are shown on Redump but currently have no supported
# downloadable content for dat-curator to obtain.
unavailable:{yaml_list(unavailable_platforms)}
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


def parse_simple_yaml_list(path, section_name):
    items = []
    in_section = False

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()

        if not stripped or stripped.startswith("#"):
            continue

        if not raw_line.startswith(" ") and stripped.endswith(":"):
            in_section = stripped[:-1] == section_name
            continue

        if in_section and stripped.startswith("- "):
            value = stripped[2:].strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1].replace('\\"', '"')
            items.append(value)

    return items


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
        headers={"User-Agent": "dat-curator/0.1"},
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        filename = get_content_disposition_filename(response.headers)

        if not filename:
            filename = filename_from_url(response.geturl())

        return {
            "url": url,
            "status": response.status,
            "final_url": response.geturl(),
            "content_type": response.headers.get("Content-Type"),
            "content_length": response.headers.get("Content-Length"),
            "content_disposition": response.headers.get("Content-Disposition"),
            "filename": filename,
        }


def extract_version_from_filename(filename):
    if not filename:
        return None

    matches = re.findall(r"\((\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2})\)", filename)
    if not matches:
        return None

    return matches[-1]


def version_folder_name(version):
    return version.replace(" ", "_")


def safe_folder_name(name):
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip()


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


def process_selected_redump_platforms(redump_yaml, inventory, project_root):
    selected_platforms = parse_simple_yaml_list(redump_yaml, "download")

    if not selected_platforms:
        print("No Redump platforms selected for download.")
        print("Edit config/sources/redump.yaml and move platforms into the download section.")
        return

    archive_root = project_root / "data" / "archive" / "redump"
    archive_root.mkdir(parents=True, exist_ok=True)

    print("Loaded Redump configuration.")
    print(f"Selected platforms: {len(selected_platforms)}")

    for platform in selected_platforms:
        print()
        print(f"Checking Redump platform: {platform}")

        platform_info = inventory["platforms"].get(platform)
        if not platform_info:
            print("  Status: skipped - platform not found in Redump inventory")
            continue

        dat_url = get_single_url(platform_info, "datfile")

        if not dat_url:
            print("  DAT:")
            print("    Status: skipped - no DAT endpoint available")
            continue

        print("  DAT:")
        print(f"    URL: {dat_url}")

        try:
            dat_head = head_download_endpoint(dat_url)
        except (urllib.error.URLError, TimeoutError) as error:
            print(f"    Status: failed - {error}")
            continue

        dat_filename = dat_head["filename"]
        dat_version = extract_version_from_filename(dat_filename)

        print(f"    Filename: {dat_filename}")
        print(f"    Online version: {dat_version}")

        if not dat_filename or not dat_version:
            print("    Status: failed - unable to determine DAT filename/version")
            continue

        platform_folder = archive_root / safe_folder_name(platform)
        version_folder = platform_folder / version_folder_name(dat_version)

        dat_destination = version_folder / dat_filename

        if dat_destination.exists():
            print("    Status: skipped - already obtained")

            for artefact in get_all_related_artefacts(platform_info):
                if artefact["type"] == "datfile":
                    continue

                print(f"  {artefact['type']}:")
                print("    Status: skipped - DAT unchanged")

            continue

        version_folder.mkdir(parents=True, exist_ok=True)

        print("    Status: downloading")
        download_file(dat_url, dat_destination)
        print(f"    Saved to: {dat_destination}")

        for artefact in get_all_related_artefacts(platform_info):
            if artefact["type"] == "datfile":
                continue

            print(f"  {artefact['type']}:")
            print(f"    URL: {artefact['url']}")

            try:
                artefact_head = head_download_endpoint(artefact["url"])
            except (urllib.error.URLError, TimeoutError) as error:
                print(f"    Status: failed - {error}")
                continue

            artefact_filename = artefact_head["filename"]

            if not artefact_filename:
                print("    Status: failed - unable to determine filename")
                continue

            artefact_destination = version_folder / artefact_filename

            if artefact_destination.exists():
                print("    Status: skipped - already obtained")
                continue

            print("    Status: downloading")
            download_file(artefact["url"], artefact_destination)
            print(f"    Saved to: {artefact_destination}")


def find_duplicate_platform_entries(redump_yaml):
    sections = {
        "download": parse_simple_yaml_list(redump_yaml, "download"),
        "skip": parse_simple_yaml_list(redump_yaml, "skip"),
        "unavailable": parse_simple_yaml_list(redump_yaml, "unavailable"),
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


def initialise_redump_first_run(sources_dir, cache_dir, state_dir):
    project_root = sources_dir.parents[1]

    redump_yaml = sources_dir / REDUMP_YAML
    redump_changes = sources_dir / REDUMP_CHANGES_YAML
    redump_state = state_dir / REDUMP_STATE_JSON

    if redump_changes.exists():
        print("Redump changes gate detected.")
        print(f"Review and delete this file before running again: {redump_changes}")
        return

    if not redump_yaml.exists():
        print("Fetching Redump downloads page...")
        
        html, html_source, base_url = get_cached_or_fetch_html(cache_dir)
        print(f"Redump source used: {html_source}")

        print("Parsing Redump platform inventory...")
        inventory = parse_redump_inventory(html, base_url)        
        
        supported_platforms, unavailable_platforms = split_platforms(inventory)

        write_first_run_redump_yaml(
            redump_yaml,
            supported_platforms=supported_platforms,
            unavailable_platforms=unavailable_platforms,
        )

        write_first_run_changes_yaml(redump_changes)
        write_inventory_state(redump_state, inventory, html_source)

        print("Redump first-run setup complete.")
        print(f"Created: {redump_yaml}")
        print(f"Created: {redump_changes}")
        print(f"Created: {redump_state}")
        print()
        print("Next step:")
        print("  Edit config/sources/redump.yaml")
        print("  Move wanted platforms from skip to download")
        print("  Delete config/sources/redump_changes.yaml")
        print("  Run dat-curator again")
        return

    duplicates = find_duplicate_platform_entries(redump_yaml)

    if duplicates:
        write_redump_yaml_validation_gate(redump_changes, duplicates)

        print("Redump YAML validation failed.")
        print("Duplicate platform entries were found in redump.yaml.")
        print(f"Details written to: {redump_changes}")
        print()
        print("Fix redump.yaml, delete redump_changes.yaml, then run dat-curator again.")
        return

    if not redump_state.exists():
        print("Redump state missing. Rebuilding from downloads page...")
        html, html_source, base_url = get_cached_or_fetch_html(cache_dir)
        inventory = parse_redump_inventory(html, base_url)
        write_inventory_state(redump_state, inventory, html_source)
    else:
        old_inventory = load_inventory_state(redump_state)

        print("Checking Redump downloads inventory for changes...")
        html, html_source, base_url = get_cached_or_fetch_html(cache_dir)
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
            return

        inventory = new_inventory
        write_inventory_state(redump_state, inventory, html_source)

    process_selected_redump_platforms(
        redump_yaml=redump_yaml,
        inventory=inventory,
        project_root=project_root,
    )