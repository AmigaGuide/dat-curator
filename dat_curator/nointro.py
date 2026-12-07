import json
import re
import urllib.request
import zipfile
import tempfile
import time
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse
from pathlib import Path
from datetime import datetime

from .result import (
    RESULT_METADATA_FAILURE,
    RESULT_DEPLOYMENT_FAILURE,
    RESULT_REVIEW_REQUIRED,
    REVIEW_REASON_TERMS_ACCEPTANCE,
    SourceResult,
    RESULT_ARCHIVE_FAILURE,
    RESULT_COMPLETED,
)
from .nointro_deploy import (
    deploy_selected_nointro_platforms, load_nointro_config, NointroDeploymentError,
)
from .nointro_review import (
    carry_nointro_retirements, write_inventory_atomically, validate_inventory_membership,
    approved_retirements,
)
from .archive_inspection import ArchiveInspectionError, zip_deployment_members
from .yaml_utils import yaml_quote, load_yaml, load_main_config
from .nointro_archive import (
    NointroArchiveError,
    find_archived_love_packs,
    find_archived_supplemental,
    ingest_love_pack,
    ensure_nointro_incoming_folder,
    require_archive_path,
    prune_archived_love_packs,
    plan_supplemental_pruning,
    prune_archived_supplementals,
    plan_love_pack_pruning,
)
from .nointro_session import (
    DATOMATIC_TERMS_URL,
    NointroSession,
    NointroTermsRequired,
)


NOINTRO_DAILY_URL = "https://datomatic.no-intro.org/index.php?page=download&s=64&op=daily"
NOINTRO_DOWNLOAD_URL = "https://datomatic.no-intro.org/index.php?page=download&s=64"
SPECIAL_DATABASE_SECTION = "DATs not part of the database"
LOVE_PACK_PATTERN = "No-Intro Love Pack*.zip"
LOVE_PACK_FILENAME_PATTERN = re.compile(
    r"No-Intro Love Pack "
    r"(?:\(Standard\)|\(DAT\)(?: \(Aftermarket\))?)"
    r" \((\d{4}-\d{2}-\d{2})\)\.zip$",
    re.IGNORECASE,
)
SPECIAL_TO_LOVE_PACK_CATEGORY = {
    "Old discontinued DATs": "Old discontinued DATs",
    "Redump Custom DATs": "Redump Custom",
    "Redump BIOS DATs": "Redump BIOS",
}


class NointroDownloadParser(HTMLParser):
    def __init__(self):
        super().__init__()

        self.entries = []
        self.current_section = None
        self.current_subcategory = None

        self.in_row = False
        self.current_row = None

        self.in_td = False
        self.current_cell = -1
        self.current_td_colspan = None

        self.in_bold = False
        self.bold_text = []
        self.cell_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag == "tr":
            class_name = attrs.get("class", "")

            if class_name == "table-title":
                self.in_row = False
                self.current_row = None
                return

            if class_name == "titlef":
                self.in_row = False
                self.current_row = None
                return

            if class_name in ("discussion_section", "table-title section-title"):
                self.in_row = True
                self.current_row = {"heading_candidate": True, "text": []}
                return

            if (
                class_name in (
                    "alternate1",
                    "alternate2",
                    "grey",
                    "row-alt-1",
                    "row-alt-2",
                    "row-selected",
                )
                or self.current_section == SPECIAL_DATABASE_SECTION
            ):
                self.in_row = True
                self.current_row = {
                    "section": self.current_section,
                    "subcategory": self.current_subcategory,
                    "dat_url": None,
                    "system_name": None,
                    "details_text": "",
                }
                self.current_cell = -1
                return

        if self.in_row and tag == "td":
            self.in_td = True
            self.current_cell += 1
            self.current_td_colspan = attrs.get("colspan")
            self.cell_text = []

        if self.in_row and tag == "a":
            href = attrs.get("href")
            if href:
                full_url = urljoin(NOINTRO_DOWNLOAD_URL, href)
                parsed = urlparse(full_url)
                query = parse_qs(parsed.query)

                is_standard_dat = query.get("op", [""])[0] == "dat"
                is_direct_datset = "/datset/" in parsed.path

                if is_standard_dat or is_direct_datset:
                    if self.current_row is not None and "dat_url" in self.current_row:
                        self.current_row["dat_url"] = full_url

        if self.in_row and tag == "b":
            self.in_bold = True
            self.bold_text = []

    def handle_endtag(self, tag):
        if tag == "b" and self.in_bold:
            self.in_bold = False
            if self.current_row is not None and "system_name" in self.current_row:
                self.current_row["system_name"] = clean_text("".join(self.bold_text))

        if self.in_row and tag == "td":
            text = clean_text("".join(self.cell_text))

            if self.current_row is not None and self.current_row.get("heading_candidate"):
                if text:
                    if self.current_section == SPECIAL_DATABASE_SECTION:
                        self.current_subcategory = text
                    else:
                        self.current_section = text
                        self.current_subcategory = None

            elif self.current_row is not None:
                if (
                    self.current_section == SPECIAL_DATABASE_SECTION
                    and self.current_td_colspan == "4"
                    and text
                    and not self.current_row.get("dat_url")
                ):
                    self.current_subcategory = text
                    self.current_row["subcategory_heading_only"] = True

                elif self.current_cell >= 1:
                    if text:
                        existing = self.current_row.get("details_text", "")
                        self.current_row["details_text"] = clean_text(f"{existing} {text}")

                        if self.current_section == SPECIAL_DATABASE_SECTION:
                            self.current_row["system_name"] = text
                        elif not self.current_row.get("system_name"):
                            self.current_row["system_name"] = text

            self.in_td = False
            self.current_td_colspan = None
            self.cell_text = []

        if tag == "tr" and self.in_row:
            if self.current_row is not None:
                if self.current_row.get("heading_candidate"):
                    pass
                elif self.current_row.get("subcategory_heading_only"):
                    pass
                elif self.current_row.get("system_name"):
                    enrich_entry(self.current_row)
                    self.entries.append(self.current_row)

            self.in_row = False
            self.current_row = None
            self.current_cell = -1

    def handle_data(self, data):
        if self.in_row and self.current_row is not None:
            if self.current_row.get("heading_candidate"):
                self.current_row["text"].append(data)

            if self.in_td:
                self.cell_text.append(data)

            if self.in_bold:
                self.bold_text.append(data)


class NointroArchiveSelectionError(Exception):
    """Raised when a Love Pack cannot be selected unambiguously."""
    pass


def extract_love_pack_date(path):
    """Return the validated date from a recognised Love Pack filename."""
    match = LOVE_PACK_FILENAME_PATTERN.fullmatch(path.name)

    if not match:
        return None

    date_text = match.group(1)

    try:
        parsed_date = datetime.strptime(date_text, "%Y-%m-%d")
    except ValueError:
        return None

    if parsed_date.strftime("%Y-%m-%d") != date_text:
        return None

    return date_text


def write_nointro_first_run_changes_yaml(changes_yaml, love_pack_name, entries):
    lines = [
        "# dat-curator No-Intro first-run review gate",
        "#",
        "# The initial No-Intro inventory has been generated.",
        "# Review config/sources/nointro.yaml, move wanted platforms",
        "# from skip to download, then delete this file and run dat-curator again.",
        "",
        "love_pack:",
        f"  {yaml_quote(love_pack_name or 'none')}",
        "",
        "dat_count:",
        f"  {len(entries)}",
        "",
    ]

    write_grouped_yaml_list(
        lines,
        "available_platforms",
        grouped_change_entries(entries),
    )

    lines.append("")
    changes_yaml.write_text("\n".join(lines), encoding="utf-8")


def nointro_membership_key(entry):
    return (
        entry.get("section") or "",
        entry.get("subcategory") or "",
        entry.get("system_name") or "",
    )


def grouped_change_entries(entries):
    grouped = {}

    for entry in entries:
        section = entry.get("section") or "Unknown"
        subcategory = entry.get("subcategory")
        name = entry.get("system_name")

        if subcategory:
            grouped.setdefault(section, {}).setdefault(subcategory, []).append(name)
        else:
            grouped.setdefault(section, []).append(name)

    return sort_grouped_sections(grouped)


def inventory_summary(entries, love_pack_name):
    return {
        "love_pack": love_pack_name,
        "dat_count": len(entries),
        "membership": sorted(
            [
                {
                    "section": section,
                    "subcategory": subcategory,
                    "system_name": system_name,
                }
                for section, subcategory, system_name in {
                    nointro_membership_key(entry) for entry in entries
                }
            ],
            key=lambda item: (
                item["section"].casefold(),
                (item["subcategory"] or "").casefold(),
                item["system_name"].casefold(),
            ),
        ),
    }


def write_nointro_changes_yaml(changes_yaml, previous_summary, current_summary):
    previous_items = {
        (item["section"], item["subcategory"], item["system_name"])
        for item in previous_summary.get("membership", [])
    }

    current_items = {
        (item["section"], item["subcategory"], item["system_name"])
        for item in current_summary.get("membership", [])
    }

    added_keys = current_items - previous_items
    removed_keys = previous_items - current_items

    added_entries = [
        {
            "section": section,
            "subcategory": subcategory,
            "system_name": system_name,
        }
        for section, subcategory, system_name in added_keys
    ]

    removed_entries = [
        {
            "section": section,
            "subcategory": subcategory,
            "system_name": system_name,
        }
        for section, subcategory, system_name in removed_keys
    ]

    lines = [
        "# dat-curator No-Intro change review",
        "#",
        "# The combined No-Intro inventory has changed.",
        "# DAT counts include both Love Pack and supplemental DATs.",
        "# The Love Pack filename may be the same if supplemental DATs changed.",
        "# Review these changes with python -m dat_curator review nointro",
        "# or the GUI. Do not manually delete this later review gate.",
        "# The review command updates selections and records retirement approvals.",
        "# Run No-Intro again after successful reconciliation.",
        "",
        "previous_love_pack:",
        f"  {yaml_quote(previous_summary.get('love_pack') or 'none')}",
        "",
        "current_love_pack:",
        f"  {yaml_quote(current_summary.get('love_pack') or 'none')}",
        "",
        "previous_dat_count:",
        f"  {previous_summary.get('dat_count', 0)}",
        "",
        "current_dat_count:",
        f"  {current_summary.get('dat_count', 0)}",
        "",
    ]

    write_grouped_yaml_list(lines, "added_platforms", grouped_change_entries(added_entries))
    lines.append("")
    write_grouped_yaml_list(lines, "removed_platforms", grouped_change_entries(removed_entries))
    lines.append("")

    changes_yaml.write_text("\n".join(lines), encoding="utf-8")

    return len(added_entries), len(removed_entries)


def write_destinations_yaml(lines, destinations):
    if not destinations:
        lines.append("  []")
        return

    for section, value in destinations.items():
        if isinstance(value, dict):
            lines.append(f"  {yaml_quote(section)}:")

            if value:
                for subcategory, destination in value.items():
                    lines.append(
                        f"    {yaml_quote(subcategory)}: {yaml_quote(destination)}"
                    )
            else:
                lines.append("    []")
        else:
            lines.append(f"  {yaml_quote(section)}: {yaml_quote(value)}")


def destination_template_from_grouped(grouped):
    destinations = {}

    for section, value in grouped.items():
        if isinstance(value, dict):
            destinations[section] = {}
            for subcategory in value:
                destinations[section][subcategory] = subcategory
        else:
            destinations[section] = section

    return destinations


def normalise_nointro_name(value):
    value = clean_text(value)

    # Remove trailing ROM/count bracket, e.g. (9), (103), (2002), (3776).
    value = re.sub(r"\s*\(\d+\)\s*$", "", value)

    return " ".join(value.casefold().split())


def comparable_nointro_category(entry):
    """Return a comparable category for Love Pack and DAT-o-MATIC entries."""
    section = entry.get("section")
    subcategory = entry.get("subcategory")

    if section == SPECIAL_DATABASE_SECTION and subcategory:
        for special_category, love_pack_category in (
            SPECIAL_TO_LOVE_PACK_CATEGORY.items()
        ):
            if subcategory.casefold() == special_category.casefold():
                return love_pack_category

        return subcategory

    return section


def comparable_nointro_key(entry):
    return (
        normalise_nointro_name(comparable_nointro_category(entry) or ""),
        normalise_nointro_name(entry.get("system_name", "")),
    )


def filter_special_entries_not_in_love_pack(special_entries, love_pack_entries):
    love_pack_keys = {
        comparable_nointro_key(entry)
        for entry in love_pack_entries
    }

    return [
        entry
        for entry in special_entries
        if comparable_nointro_key(entry) not in love_pack_keys
    ]


def find_latest_love_pack(archive_root):
    """Find the newest archived Love Pack, rejecting ambiguous dates."""
    love_packs = find_archived_love_packs(archive_root)

    if not love_packs:
        return None

    latest_date = extract_love_pack_date(love_packs[0])

    latest_packs = [
        path
        for path in love_packs
        if extract_love_pack_date(path) == latest_date
    ]

    if len(latest_packs) > 1:
        filenames = "\n".join(
            f"  {path.name}"
            for path in sorted(latest_packs)
        )

        raise NointroArchiveSelectionError(
            f"Multiple No-Intro Love Packs share the latest date "
            f"({latest_date}):\n{filenames}\n"
            "Please resolve the ambiguity in the Love Pack archive "
            "before continuing."
        )

    return latest_packs[0]


def extract_version_from_love_pack_filename(filename):
    name = filename.removesuffix(".dat")

    match = re.search(
        r"\((\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2})\)$",
        name,
    )
    if match:
        return match.group(1)

    match = re.search(r"\((\d{8}-\d{6})\)$", name)
    if match:
        return match.group(1)

    match = re.search(r"\((\d{8})\)$", name)
    if match:
        return match.group(1)

    match = re.search(r"\((\d{4}-\d{2}-\d{2})\)$", name)
    if match:
        return match.group(1)

    return None


def clean_love_pack_system_name(filename):
    name = filename.removesuffix(".dat")

    name = re.sub(
        r"\s*\((\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}|\d{8}-\d{6}|\d{8}|\d{4}-\d{2}-\d{2})\)$",
        "",
        name,
    )

    return name.strip()


def parse_love_pack_zip(love_pack_path):
    entries = []

    with zipfile.ZipFile(love_pack_path, "r") as archive:

        members = sorted(
            archive.infolist(),
            key=lambda item: item.filename.casefold(),
        )

        for member in members:
            if member.is_dir():
                continue

            member_path = Path(member.filename)

            if member_path.name.lower() == "index.txt":
                continue

            if member_path.suffix.lower() != ".dat":
                continue

            parts = member_path.parts

            if len(parts) < 2:
                category = "Unknown"
            else:
                category = " - ".join(parts[:-1])

            filename = member_path.name
            display_name = filename.removesuffix(".dat")
            system_name = clean_love_pack_system_name(filename)
            version = extract_version_from_love_pack_filename(filename)

            entries.append(
                {
                    "source": "love_pack",
                    "section": category,
                    "subcategory": None,
                    "system_name": system_name,
                    "display_name": display_name,
                    "version": version,
                    "timestamp": version,
                    "dat_url": None,
                    "zip_member": member.filename,
                    "love_pack": love_pack_path.name,
                }
            )

    return entries


def datomatic_special_entries(entries):
    return [
        entry
        for entry in entries
        if entry.get("section") == SPECIAL_DATABASE_SECTION
    ]


def clean_text(value):
    return " ".join(value.split())


def clean_special_section_system_name(system_name):
    cleaned = system_name.strip()

    # Remove final version/date bracket.
    cleaned = re.sub(
        r"\s*\((\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}|\d{4}-\d{2}-\d{2}|\d{8})\)\s*$",
        "",
        cleaned,
    )

    # Remove trailing ROM count bracket, e.g. (9), (103), (2002).
    cleaned = re.sub(r"\s*\(\d+\)\s*$", "", cleaned)

    # Remove known attribution-style suffixes.
    cleaned = re.sub(r"\s*\(SolidSnake\)\s*$", "", cleaned)

    return cleaned.strip()


def extract_special_section_version(system_name):
    bracket_values = re.findall(r"\(([^()]*)\)", system_name)

    for value in reversed(bracket_values):
        value = value.strip()

        if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}", value):
            return value

        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return value

        if re.fullmatch(r"\d{8}", value):
            return value

    return None


def enrich_entry(entry):
    details = entry.get("details_text", "")

    match = re.search(
        r"#([^~]+)~\s*([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2})",
        details,
    )

    if match:
        entry["dat_number_raw"] = match.group(1).strip()
        entry["timestamp"] = match.group(2).strip()
    else:
        entry["dat_number_raw"] = None
        entry["timestamp"] = None

    pc_match = re.search(r"P/C:\s*#(.+)$", details)
    entry["pc_number_raw"] = pc_match.group(1).strip() if pc_match else None

    if entry.get("dat_url"):
        parsed = urlparse(entry["dat_url"])
        query = parse_qs(parsed.query)
        entry["system_id"] = query.get("s", [None])[0]
    else:
        entry["system_id"] = None

    if entry.get("section") == SPECIAL_DATABASE_SECTION:
        original_name = entry.get("system_name", "")
        entry["display_name"] = original_name
        entry["version"] = extract_special_section_version(original_name)
        entry["system_name"] = clean_special_section_system_name(original_name)
    else:
        entry["display_name"] = entry.get("system_name")
        entry["version"] = entry.get("timestamp")


def fetch_nointro_download_page_cached(
    session,
    cache_path: Path,
    max_age_seconds: int = 86400,
) -> tuple[str, bool]:
    """Retrieve a validated Downloads page, using a fresh cache.

    Returns (html, cache_hit).
    An invalid response is never written to the cache.
    """
    now = time.time()

    if cache_path.is_file():
        try:
            age = now - cache_path.stat().st_mtime

            if 0 <= age < max_age_seconds:
                cached_html = cache_path.read_text(
                    encoding="utf-8"
                )

                entries = parse_nointro_inventory(cached_html)

                if datomatic_special_entries(entries):
                    return cached_html, True

        except (OSError, UnicodeError):
            # Unreadable cache: attempt a fresh request.
            pass

    # A fresh request may raise NointroTermsRequired.
    # Do not hide that exception or accept Terms here.
    html = session.get_html(NOINTRO_DOWNLOAD_URL)

    entries = parse_nointro_inventory(html)

    if not datomatic_special_entries(entries):
        # Let the caller's existing inventory validation
        # report the problem. Never cache this response.
        return html, False

    cache_path.parent.mkdir(parents=True, exist_ok=True)

    temporary = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".tmp",
            prefix=".downloads-",
            dir=cache_path.parent,
            delete=False,
        ) as target:
            temporary = Path(target.name)
            target.write(html)

        # Replace the old cache only after the new file
        # has been written successfully.
        temporary.replace(cache_path)
        temporary = None

    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    return html, False


def fetch_nointro_download_page():
    request = urllib.request.Request(
        NOINTRO_DOWNLOAD_URL,
        headers={"User-Agent": "dat-curator/0.1"},
    )

    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def parse_nointro_inventory(html):
    parser = NointroDownloadParser()
    parser.feed(html)
    return parser.entries


def grouped_sections(entries, include_available):
    grouped = {}

    for entry in entries:
        has_dat = bool(entry.get("dat_url") or entry.get("zip_member"))

        if include_available and not has_dat:
            continue

        if not include_available and has_dat:
            continue

        section = entry.get("section") or "Unknown"
        subcategory = entry.get("subcategory")
        name = entry.get("system_name")

        if subcategory:
            grouped.setdefault(section, {}).setdefault(subcategory, []).append(name)
        else:
            grouped.setdefault(section, []).append(name)

    return grouped


def sort_grouped_sections(grouped):
    sorted_grouped = {}

    for section, value in grouped.items():
        if isinstance(value, dict):
            sorted_grouped[section] = {}

            for subcategory, names in value.items():
                if section == SPECIAL_DATABASE_SECTION:
                    sorted_grouped[section][subcategory] = names
                else:
                    sorted_grouped[section][subcategory] = sorted(names, key=str.casefold)

        else:
            if section == SPECIAL_DATABASE_SECTION:
                sorted_grouped[section] = value
            else:
                sorted_grouped[section] = sorted(value, key=str.casefold)

    return sorted_grouped


def empty_grouped_template(grouped):
    template = {}

    for section, value in grouped.items():
        if isinstance(value, dict):
            template[section] = {}

            for subcategory in value:
                template[section][subcategory] = []
        else:
            template[section] = []

    return template


def write_grouped_yaml_list(lines, heading, grouped, write_heading=True):
    if write_heading:
        lines.append(f"{heading}:")

    if not grouped:
        return

    for section, value in grouped.items():
        lines.append(f"  {yaml_quote(section)}:")

        if isinstance(value, dict):
            for subcategory, names in value.items():
                lines.append(f"    {yaml_quote(subcategory)}:")
                if names:
                    for name in names:
                        lines.append(f"      - {yaml_quote(name)}")
                else:
                    lines[-1] += " []"
        else:
            if value:
                for name in value:
                    lines.append(f"    - {yaml_quote(name)}")
            else:
                lines[-1] += " []"


def ensure_supplemental_placeholders(download, skip, destinations):
    """Keep known supplemental categories available for manual YAML editing."""
    for mapping in (download, skip):
        supplemental = mapping.setdefault(SPECIAL_DATABASE_SECTION, {})
        for category in SPECIAL_TO_LOVE_PACK_CATEGORY:
            supplemental.setdefault(category, [])

    supplemental = destinations.setdefault(SPECIAL_DATABASE_SECTION, {})
    for category in SPECIAL_TO_LOVE_PACK_CATEGORY:
        supplemental.setdefault(category, category)


def write_first_run_nointro_yaml(nointro_yaml, entries):
    available = sort_grouped_sections(
        grouped_sections(entries, include_available=True)
    )
    unavailable = sort_grouped_sections(
        grouped_sections(entries, include_available=False)
    )

    download_template = empty_grouped_template(available)
    destination_template = destination_template_from_grouped(available)
    ensure_supplemental_placeholders(download_template, available, destination_template)

    lines = [
        "# dat-curator No-Intro configuration",
        "",
        "source:",
        '  name: "No-Intro"',
        f"  download_url: {yaml_quote(NOINTRO_DOWNLOAD_URL)}",
        "  guidance_notes: >",
        "    This file was generated from the No-Intro Love Pack ZIP",
        "    and the No-Intro DAT-o-MATIC downloads page.",
        "",
        "    All available platforms are placed in skip by default.",
        "    Move any platforms you want from skip to download.",
        "",
        "    Categories and subcategories are preserved to match",
        "    DAT-o-MATIC and Love Pack organisation.",
        "",
        "  supported_content: >",
        "    dat-curator supports DAT files from the selected Love Pack",
        "    and supplemental DATs available through DAT-o-MATIC.",
        "",
        "  content_selection: >",
        "    The DATs available for selection depend on the options",
        "    chosen when generating the Love Pack.",
        "    Only platforms listed under download will be deployed.",
        "",
        "  warning: >",
        "    Platforms under 'DATs not part of the database' may use",
        "    non-standard version naming compared to normal DAT-o-MATIC",
        "    entries.",
        "",
    ]

    lines.extend([
        "destinations:",
        "  guidance_notes: >",
        "    These values control where dat-curator deploys No-Intro DAT files.",
        "    Folder names are relative to the configured No-Intro destination.",
        "",
        "    The default structure mirrors the Love Pack ZIP folders.",
        "    For DAT-o-MATIC-only entries, subcategory names are used directly.",
        "    Edit these values if you prefer different destination folder names.",
        "",
    ])

    write_destinations_yaml(lines, destination_template)

    lines.extend([
        "",
        "download:",
        "  guidance_notes: >",
        "    Platforms listed here will be deployed to the configured destination.",
        "    Categories are provided as empty placeholders.",
        "    Empty categories are ignored during deployment.",
        "    Move wanted platforms from skip into the matching category.",
        "",
        "    Categories mirror the Love Pack ZIP structure where possible.",
        "    DAT-o-MATIC-only entries appear under their original",
        "    subcategory names. Known supplemental categories are included",
        "    even when supplemental checking is disabled.",
        "",
    ])

    write_grouped_yaml_list(lines, "download", download_template, write_heading=False)

    lines.append("")
    lines.extend([
        "",
        "skip:",
        "  guidance_notes: >",
        "    Platforms listed here are available from No-Intro but will",
        "    not be downloaded. Move platforms from here to download if",
        "    you want them.",
        "",
    ])
    write_grouped_yaml_list(lines, "skip", available, write_heading=False)

    lines.append("")
    lines.extend([
        "",
        "unavailable:",
        "  guidance_notes: >",
        "    Platforms listed here are shown on DAT-o-MATIC but currently",
        "    have no downloadable DAT available for dat-curator to obtain.",
        "",
    ])
    write_grouped_yaml_list(lines, "unavailable", unavailable, write_heading=False)

    lines.append("")

    nointro_yaml.write_text("\n".join(lines), encoding="utf-8")


def write_nointro_inventory_json(inventory_json, entries, love_pack_name, *, previous_inventory=None):
    data = {
        "source": {
            "name": "No-Intro",
            "download_url": NOINTRO_DOWNLOAD_URL,
            "daily_url": NOINTRO_DAILY_URL,
        },
        "summary": inventory_summary(entries, love_pack_name),
        "entries": entries,
    }

    validate_inventory_membership(data)
    carry_nointro_retirements(previous_inventory, data)
    write_inventory_atomically(inventory_json, data)


def print_nointro_inventory(entries, logger):
    current_section = None
    current_subcategory = None

    for entry in entries:
        section = entry.get("section") or "Unknown"
        subcategory = entry.get("subcategory")

        if section != current_section:
            logger.log("")
            logger.log(section)
            current_section = section
            current_subcategory = None

        if subcategory and subcategory != current_subcategory:
            logger.log(f"  {subcategory}")
            current_subcategory = subcategory

        timestamp = entry.get("timestamp") or "no timestamp"
        version = entry.get("version") or "no version"

        suffix = ""
        if not (entry.get("dat_url") or entry.get("zip_member")):
            suffix = " [unavailable]"

        if section == SPECIAL_DATABASE_SECTION:
            detail = f"[timestamp: {timestamp}] [version: {version}]{suffix}"
        else:
            detail = f"[{timestamp}]{suffix}"

        if subcategory:
            logger.log(f"    - {entry['system_name']} {detail}")
        else:
            logger.log(f"  - {entry['system_name']} {detail}")


def protected_love_pack_names(*inventory_paths):
    """Find Love Pack filenames referenced by inventory files."""
    protected = set()

    for inventory_path in inventory_paths:
        if not inventory_path.exists():
            continue

        inventory = json.loads(
            inventory_path.read_text(encoding="utf-8")
        )

        entries = inventory.get("entries")

        if not isinstance(entries, list):
            raise ValueError(
                f"Invalid No-Intro inventory entries: {inventory_path}"
            )

        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError(
                    f"Invalid No-Intro inventory entry: {inventory_path}"
                )

            if entry.get("source") != "love_pack":
                continue

            name = entry.get("love_pack")

            if not isinstance(name, str) or not name:
                raise ValueError(
                    f"Love Pack filename missing from: {inventory_path}"
                )

            protected.add(name)

    return protected


def protected_supplemental_paths(
    archive_root: Path,
    *inventory_paths: Path,
) -> set[Path]:
    """Find supplemental archives referenced by current or pending inventories.

    This function is read-only. Unrecognised inventory versions
    stop protection planning rather than risk unsafe pruning.
    """
    protected = set()

    for inventory_path in inventory_paths:
        if not inventory_path.exists():
            continue

        inventory = json.loads(
            inventory_path.read_text(encoding="utf-8")
        )

        for entry in inventory.get("entries", []):
            if entry.get("source") == "love_pack":
                continue

            try:
                archived_path = find_archived_supplemental(
                    archive_root,
                    entry,
                )
            except NointroArchiveError as error:
                raise NointroArchiveError(
                    "Cannot determine supplemental archive protection "
                    f"from {inventory_path.name}: {error}"
                ) from error

            if archived_path is not None:
                protected.add(archived_path)

    return protected


def nointro_terms_required_result(logger) -> SourceResult:
    """Report required DAT-o-MATIC consent without accepting it."""
    message = (
        "DAT-o-MATIC requires Terms and Conditions acceptance. "
        "No-Intro processing has stopped without proceeding to deployment."
    )

    logger.log(message)
    logger.log(f"Review the Terms at: {DATOMATIC_TERMS_URL}")
    logger.progress("No-Intro: DAT-o-MATIC Terms acceptance required.")

    return SourceResult(
        source_name="nointro",
        source_label="No-Intro",
        outcome=RESULT_REVIEW_REQUIRED,
        review_reason=REVIEW_REASON_TERMS_ACCEPTANCE,
        message=message,
        details=[
            f"Review the Terms: {DATOMATIC_TERMS_URL}",
            "Run: python -m dat_curator nointro-terms",
            "After accepting, run: python -m dat_curator nointro",
            "Acceptance must be explicitly confirmed by the user.",
            "No automatic acceptance was attempted.",
        ],
    )


def run_nointro(logger, sources_dir, state_dir, project_root):
    changes_yaml = sources_dir / "nointro_changes.yaml"
    nointro_yaml = sources_dir / "nointro.yaml"
    pending_inventory_json = state_dir / "nointro_pending_inventory.json"
    inventory_json = state_dir / "nointro_inventory.json"
    incoming_dir = ensure_nointro_incoming_folder(project_root)
    archive_root = (
        project_root / "data" / "archive" / "nointro" / "love-packs"
    )
    config_path = project_root / "config" / "config.yaml"
    config_data = load_main_config(config_path)

    check_supplemental_dats = config_data.get(
        "sources", {}
    ).get("nointro", {}).get(
        "check_supplemental_dats", False
    )

    if not isinstance(check_supplemental_dats, bool):
        raise ValueError(
            "sources.nointro.check_supplemental_dats must be true or false."
        )

    logger.log(
        "No-Intro supplemental DAT checking: "
        f"{'enabled' if check_supplemental_dats else 'disabled'}"
    )

    if changes_yaml.exists() or changes_yaml.is_symlink():
        if pending_inventory_json.exists():
            message = (
                f"Review required: {changes_yaml}. "
                "Run python -m dat_curator review nointro or use the GUI."
            )
        else:
            message = f"Review and delete this file before running again: {changes_yaml}"

        logger.log("No-Intro changes gate detected.")
        logger.log(message)

        return SourceResult(
            source_name="nointro",
            source_label="No-Intro",
            outcome=RESULT_REVIEW_REQUIRED,
            message=message,
        )

    if require_archive_path(pending_inventory_json, missing_ok=True):
        if not require_archive_path(inventory_json, missing_ok=True):
            return SourceResult("nointro", "No-Intro", RESULT_REVIEW_REQUIRED,
                                "Pending inventory lacks its previous approved inventory.")
        pending = json.loads(pending_inventory_json.read_text(encoding="utf-8"))
        current = json.loads(inventory_json.read_text(encoding="utf-8"))
        current_members = validate_inventory_membership(current)
        pending_members = validate_inventory_membership(pending)
        # A case/whitespace-only identity change is not a retirement.
        normalise_key = lambda key: tuple(" ".join(part.casefold().split()) for part in key)
        current_keys = {normalise_key(key) for key in current_members}
        pending_keys = {normalise_key(key) for key in pending_members}
        retired_keys = {normalise_key(key) for key in approved_retirements(pending)}
        if (current_keys - pending_keys) - retired_keys:
            # Deleting the gate manually is not evidence of explicit retirement.
            # Recreate it while the old approved inventory is still available.
            write_nointro_changes_yaml(changes_yaml, current["summary"], pending["summary"])
            return SourceResult("nointro", "No-Intro", RESULT_REVIEW_REQUIRED,
                                "Retired No-Intro entries require explicit review approval.",
                                [str(changes_yaml),
                                 "Run python -m dat_curator review nointro or use the GUI."])
        pending_inventory_json.replace(inventory_json)
        logger.log(f"Accepted pending No-Intro inventory: {inventory_json}")

    require_archive_path(inventory_json, missing_ok=True)
    require_archive_path(nointro_yaml, missing_ok=True)
    logger.report_progress(
        source="nointro",
        phase="checking_love_packs",
        message="Checking for new No-Intro Love Packs...",
    )

    incoming_love_packs = sorted(
        incoming_dir.glob(LOVE_PACK_PATTERN)
    )

    total_packs = len(incoming_love_packs)

    if total_packs:
        logger.report_progress(
            source="nointro",
            phase="ingesting_love_packs",
            current=0,
            total=total_packs,
            message=f"Preparing to ingest {total_packs} Love Pack archive(s)...",
        )

    for index, incoming_path in enumerate(incoming_love_packs, start=1):
        logger.report_progress(
            source="nointro",
            phase="ingesting_love_packs",
            current=index - 1,
            total=total_packs,
            item=incoming_path.name,
            message=f"Ingesting Love Pack {index}/{total_packs}: {incoming_path.name}",
        )

        logger.log(f"Ingesting No-Intro Love Pack: {incoming_path.name}")

        try:
            archived_path = ingest_love_pack(
                incoming_path,
                archive_root,
            )
        except NointroArchiveError as error:
            message = str(error)

            logger.log(f"No-Intro archive ingestion failed: {message}")
            logger.progress("No-Intro: archive review required.")

            return SourceResult(
                source_name="nointro",
                source_label="No-Intro",
                outcome=RESULT_REVIEW_REQUIRED,
                message=message,
            )

        logger.log(f"Archived No-Intro Love Pack: {archived_path}")

        logger.report_progress(
            source="nointro",
            phase="ingesting_love_packs",
            current=index,
            total=total_packs,
            item=incoming_path.name,
            message=f"Love Pack archived: {incoming_path.name}",
        )

    logger.report_progress(
        source="nointro",
        phase="selecting_love_pack",
        message="Selecting the latest archived No-Intro Love Pack...",
    )

    try:
        latest_love_pack = find_latest_love_pack(archive_root)
    except NointroArchiveSelectionError as error:
        message = str(error)

        logger.log("No-Intro archive selection requires review.")
        logger.log(message)
        logger.progress("No-Intro: review required.")

        return SourceResult(
            source_name="nointro",
            source_label="No-Intro",
            outcome=RESULT_REVIEW_REQUIRED,
            message=message,
        )

    if latest_love_pack:
        logger.log(f"Using No-Intro Love Pack: {latest_love_pack}")
        logger.report_progress(
            source="nointro",
            phase="parsing_love_pack",
            message=f"Parsing Love Pack: {latest_love_pack.name}",
            item=latest_love_pack.name,
        )
        try:
            require_archive_path(latest_love_pack)
            with zipfile.ZipFile(latest_love_pack) as archive:
                zip_deployment_members(archive)
            love_pack_entries = parse_love_pack_zip(latest_love_pack)
            if not love_pack_entries:
                raise NointroArchiveError("Love Pack contains no DAT entries.")
        except (ArchiveInspectionError, NointroArchiveError, OSError, zipfile.BadZipFile,
                RuntimeError) as error:
            return SourceResult("nointro", "No-Intro", RESULT_ARCHIVE_FAILURE,
                                "No-Intro Love Pack could not be validated.", [str(error)])

        logger.report_progress(
            source="nointro",
            phase="love_pack_parsed",
            message=f"Parsed {len(love_pack_entries)} DAT entries from the Love Pack.",
            item=latest_love_pack.name,
        )
    else:
        logger.progress("No-Intro: Love Pack not found.")
        logger.log("Error: No-Intro Love Pack ZIP archive not found.")
        logger.log("")
        logger.log("Expected location:")
        logger.log(f"  {incoming_dir}")
        logger.log("")
        logger.log("Download a current Love Pack archive from:")
        logger.log(f"  {NOINTRO_DAILY_URL}")
        logger.log("")
        logger.log("On the DAT-o-MATIC Daily page:")
        logger.log("- select the categories you want included")
        logger.log("- click Request")
        logger.log("- wait for the ZIP archive to be generated")
        logger.log("- click Download")
        logger.log("- place the downloaded ZIP file into the expected location above")
        logger.log("")
        logger.log("Then run:")
        logger.log("  python -m dat_curator nointro")
        return SourceResult(
            source_name="nointro",
            source_label="No-Intro",
            outcome=RESULT_ARCHIVE_FAILURE,
            message="No-Intro Love Pack archive not found.",
            details=[
                f"Expected incoming folder: {incoming_dir}",
                f"Love Pack download page: {NOINTRO_DAILY_URL}",
            ],
        )

    datomatic_entries = []
    special_entries = []
    missing_special_entries = []
    datomatic_session = None

    if check_supplemental_dats:
        cookie_path = (
            project_root
            / "data"
            / "cache"
            / "nointro"
            / "datomatic_cookies.txt"
        )

        datomatic_session = NointroSession(cookie_path)

        logger.report_progress(
            source="nointro",
            phase="fetching_datomatic_inventory",
            message="Fetching the DAT-o-MATIC supplemental inventory...",
        )
        logger.log("Fetching No-Intro DAT-o-MATIC download page...")
        cache_path = (
            project_root
            / "data"
            / "cache"
            / "nointro"
            / "downloads.html"
        )

        try:
            html, cache_hit = fetch_nointro_download_page_cached(
                datomatic_session,
                cache_path,
            )
        except NointroTermsRequired:
            return nointro_terms_required_result(logger)

        if cache_hit:
            logger.log(
                "Using cached DAT-o-MATIC Downloads page "
                "(less than 24 hours old)."
            )
        else:
            logger.log(
                "Retrieved fresh DAT-o-MATIC Downloads page."
            )

        logger.report_progress(
            source="nointro",
            phase="parsing_datomatic_inventory",
            message="Parsing the DAT-o-MATIC platform inventory...",
        )

        logger.log("Parsing No-Intro platform inventory...")
        datomatic_entries = parse_nointro_inventory(html)

        special_entries = datomatic_special_entries(datomatic_entries)

        if not special_entries:
            message = (
                "DAT-o-MATIC returned no supplemental DAT entries. "
                "The downloads page may be unavailable, require "
                "Terms and Conditions acceptance, or have changed format. "
                "No-Intro processing has been stopped to protect "
                "the existing inventory."
            )

            logger.log(f"Error: {message}")
            logger.progress("No-Intro: inventory validation failed.")

            return SourceResult(
                source_name="nointro",
                source_label="No-Intro",
                outcome=RESULT_METADATA_FAILURE,
                message="DAT-o-MATIC inventory validation failed.",
                details=[message],
            )

        logger.report_progress(
            source="nointro",
            phase="comparing_supplemental_inventory",
            message="Comparing DAT-o-MATIC supplemental entries with the Love Pack...",
        )
        missing_special_entries = filter_special_entries_not_in_love_pack(
            special_entries,
            love_pack_entries,
        )

    else:
        logger.log("No-Intro supplemental checking disabled.")
        logger.log("Skipping DAT-o-MATIC website request.")

        if inventory_json.exists():
            previous_inventory = json.loads(
                inventory_json.read_text(encoding="utf-8")
            )

            missing_special_entries = [
                entry
                for entry in previous_inventory.get("entries", [])
                if entry.get("section") == SPECIAL_DATABASE_SECTION
            ]

            if missing_special_entries:
                logger.log(
                    "Preserving previously recorded supplemental DATs: "
                    f"{len(missing_special_entries)}"
                )

    combined_entries = love_pack_entries + missing_special_entries
    love_pack_name = latest_love_pack.name

    logger.report_progress(
        source="nointro",
        phase="comparing_inventory",
        message="Comparing the current No-Intro inventory with saved state...",
    )

    current_summary = inventory_summary(combined_entries, love_pack_name)
    previous_inventory = None

    if inventory_json.exists():
        previous_inventory = json.loads(inventory_json.read_text(encoding="utf-8"))
        previous_summary = previous_inventory.get("summary", {})

        previous_membership = previous_summary.get("membership", [])
        current_membership = current_summary.get("membership", [])

        if previous_membership and previous_membership != current_membership:
            added_count, removed_count = write_nointro_changes_yaml(
                changes_yaml=changes_yaml,
                previous_summary=previous_summary,
                current_summary=current_summary,
            )

            logger.report_progress(
                source="nointro",
                phase="saving_pending_inventory",
                message="Saving changed No-Intro inventory for review...",
            )

            write_nointro_inventory_json(
                inventory_json=pending_inventory_json,
                entries=combined_entries,
                love_pack_name=love_pack_name,
                previous_inventory=previous_inventory,
            )
            logger.log(
                f"Created pending inventory: {pending_inventory_json}"
            )

            logger.report_progress(
                source="nointro",
                phase="review_required",
                message="No-Intro inventory changes require review before deployment.",
            )
            logger.log("No-Intro inventory changes detected.")
            logger.log(f"Added platforms: {added_count}")
            logger.log(f"Removed platforms: {removed_count}")
            logger.log(f"Created review gate: {changes_yaml}")
            logger.log("Deployment skipped until changes are reviewed.")
            return SourceResult(
                source_name="nointro",
                source_label="No-Intro",
                outcome=RESULT_REVIEW_REQUIRED,
                message="No-Intro inventory changes require review before deployment.",
                details=[
                    f"Added platforms: {added_count}",
                    f"Removed platforms: {removed_count}",
                    f"Review file: {changes_yaml}",
                    "Run python -m dat_curator review nointro or use the GUI.",
                    "Do not delete this later review gate manually.",
                ],
            )

    available_count = len(combined_entries)
    unavailable_count = sum(
        1 for entry in datomatic_entries if not entry.get("dat_url")
    )

    love_pack_categories = sorted(
        {entry["section"] for entry in love_pack_entries},
        key=str.casefold,
    )

    logger.log(f"No-Intro Love Pack DATs found: {len(love_pack_entries)}")
    logger.log(f"No-Intro Love Pack categories found: {len(love_pack_categories)}")

    for category in love_pack_categories:
        count = sum(1 for entry in love_pack_entries if entry["section"] == category)
        logger.log(f"  {category}: {count}")

    logger.log(f"No-Intro DAT-o-MATIC special entries found: {len(special_entries)}")
    logger.log(
        f"No-Intro DAT-o-MATIC special entries not in Love Pack: "
        f"{len(missing_special_entries)}"
    )
    logger.log(f"No-Intro combined entries found: {available_count}")
    logger.log(f"No-Intro unavailable DAT-o-MATIC entries: {unavailable_count}")

    logger.report_progress(
        source="nointro",
        phase="saving_inventory",
        message="Saving the No-Intro inventory...",
    )

    write_nointro_inventory_json(
        inventory_json=inventory_json,
        entries=combined_entries,
        love_pack_name=love_pack_name,
        previous_inventory=previous_inventory,
    )
    logger.log(f"Created/updated: {inventory_json}")

    created_yaml = False

    if not nointro_yaml.exists():
        write_first_run_nointro_yaml(nointro_yaml, combined_entries)
        logger.log(f"Created: {nointro_yaml}")
        created_yaml = True

    if created_yaml:
        logger.report_progress(
            source="nointro",
            phase="preparing_review",
            message="Preparing the initial No-Intro inventory review...",
        )

        write_nointro_first_run_changes_yaml(
            changes_yaml=changes_yaml,
            love_pack_name=love_pack_name,
            entries=combined_entries,
        )
        logger.log(f"Created review gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/nointro.yaml")
        print("  Move wanted platforms from skip to download")
        print("  Delete config/sources/nointro_changes.yaml")
        print("  Run dat-curator again")
        return SourceResult(
            source_name="nointro",
            source_label="No-Intro",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Initial No-Intro inventory requires review.",
            details=[
                f"Configuration: {nointro_yaml}",
                f"Review file: {changes_yaml}",
            ],
        )

    logger.progress("No-Intro: deploying selected DATs...")

    try:
        deployment_completed = deploy_selected_nointro_platforms(
            project_root=project_root,
            sources_dir=sources_dir,
            state_dir=state_dir,
            logger=logger,
            supplemental_download=(
                datomatic_session.download_supplemental
                if datomatic_session is not None
                else None
            ),
        )
    except NointroTermsRequired:
        return nointro_terms_required_result(logger)
    except NointroDeploymentError as error:
        logger.log(f"No-Intro deployment stopped: {error}")
        return SourceResult("nointro", "No-Intro", RESULT_DEPLOYMENT_FAILURE,
                            "No-Intro deployment could not be completed safely.", [str(error)])

    if deployment_completed is False:
        logger.log(
            "No-Intro archive pruning skipped: "
            "no DATs were selected for deployment."
        )

        return SourceResult(
            source_name="nointro",
            source_label="No-Intro",
            outcome=RESULT_COMPLETED,
            message="No No-Intro DATs selected for deployment.",
        )

    if deployment_completed is not True:
        raise RuntimeError(
            "Unexpected No-Intro deployment return value: "
            f"{deployment_completed!r}"
        )

    if changes_yaml.exists() or pending_inventory_json.exists():
        logger.log(
            "No-Intro archive pruning skipped: "
            "inventory review is outstanding."
        )
        return SourceResult(
            source_name="nointro",
            source_label="No-Intro",
            outcome=RESULT_REVIEW_REQUIRED,
            message="No-Intro inventory review is outstanding.",
        )

    # Inventory review and deployment must both have completed
    # before either archive collection is eligible for pruning.
    protected_names = protected_love_pack_names(
        inventory_json,
        pending_inventory_json,
    )

    config = load_nointro_config(config_path)

    supplemental_archive_root = (
        project_root
        / "data"
        / "archive"
        / "nointro"
        / "supplemental"
    )

    # Establish supplemental archive protection before deleting
    # anything, including old Love Packs.
    protected_supplementals = protected_supplemental_paths(
        supplemental_archive_root,
        inventory_json,
        pending_inventory_json,
    )

    # Preflight both retention plans. Any unrecognised inventory
    # version or ambiguous supplemental archive must stop pruning
    # before either collection is modified.
    logger.report_progress(
        source="nointro",
        phase="retention_preflight",
        message="Checking Love Pack and supplemental archive retention safety...",
    )

    love_pack_candidates = plan_love_pack_pruning(
        archive_root=archive_root,
        keep_versions=config["keep_versions"],
        protected_names=protected_names,
    )

    supplemental_candidates = plan_supplemental_pruning(
        archive_root=supplemental_archive_root,
        keep_versions=config["keep_versions"],
        protected_paths=protected_supplementals,
    )

    logger.log(
        "No-Intro retention preflight completed: "
        f"{len(love_pack_candidates)} Love Pack archive(s) and "
        f"{len(supplemental_candidates)} supplemental archive(s) "
        "eligible for pruning."
    )

    logger.report_progress(
        source="nointro",
        phase="pruning_love_packs",
        message="Applying No-Intro Love Pack archive retention...",
    )

    prune_archived_love_packs(
        archive_root=archive_root,
        keep_versions=config["keep_versions"],
        protected_names=protected_names,
        logger=logger,
    )

    logger.report_progress(
        source="nointro",
        phase="love_pack_retention_completed",
        message="Love Pack archive retention completed.",
    )

    logger.report_progress(
        source="nointro",
        phase="pruning_supplemental_archives",
        message="Applying No-Intro supplemental archive retention...",
    )

    prune_archived_supplementals(
        archive_root=supplemental_archive_root,
        keep_versions=config["keep_versions"],
        protected_paths=protected_supplementals,
        logger=logger,
    )

    logger.report_progress(
        source="nointro",
        phase="supplemental_retention_completed",
        message="Supplemental archive retention completed.",
    )

    return SourceResult(
        source_name="nointro",
        source_label="No-Intro",
        outcome=RESULT_COMPLETED,
        message="No-Intro completed successfully.",
    )
