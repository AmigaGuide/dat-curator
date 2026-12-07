import json
import re
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin
import zipfile
from pathlib import Path

from . import __version__
from .result import (
    RESULT_COMPLETED,
    RESULT_ARCHIVE_FAILURE,
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)
from .mame_deploy import (
    deploy_selected_mame_entries, current_mame_release_version,
    obtain_mame_extras_archive, MameDeploymentError,
)
from .archive_inspection import ArchiveInspectionError
from .yaml_utils import yaml_quote
from .mame_options import read_mame_options, versionless_folder_name


MAME_INDEX_URL = "https://pleasuredome.github.io/pleasuredome/mame/index.html"

MAME_YAML = "mame.yaml"
MAME_CHANGES_YAML = "mame_changes.yaml"
MAME_STATE_JSON = "mame_inventory.json"

START_CATEGORY = "MAME Update sets:"
STOP_CATEGORY = "MAME Reference sets:"
MAME_SETUP_COMPLETE_MARKER = "inventory_generated"

DEFAULT_STRIP_VERSIONS_FROM_NON_UPDATE_FOLDERS = True

SUPPORTED_CATEGORIES = {
    "MAME Update sets:",
    "MAME BIOS and Devices sets:",
    "MAME full sets:",
    "MAME Software List full sets:",
    "MAME EXTRAs full sets:",
    "MAME Rollback full sets:",
}


class MameIndexParser(HTMLParser):
    def __init__(self):
        super().__init__()

        self.blocks = []

        self.current_tag = None
        self.current_text = []
        self.current_links = []

        self.in_link = False
        self.current_href = None
        self.current_link_text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag in ("h1", "h2", "h3", "h4", "p", "li"):
            self.current_tag = tag
            self.current_text = []
            self.current_links = []

        if tag == "br" and self.current_tag:
            self.current_text.append("\n")

        if tag == "a" and self.current_tag:
            self.in_link = True
            self.current_href = attrs.get("href")
            self.current_link_text = []
            # Keep the anchor associated with its own Datfile/Set line.
            self.current_link_line = "".join(self.current_text).count("\n")

    def handle_data(self, data):
        if self.current_tag:
            self.current_text.append(data)

        if self.in_link:
            self.current_link_text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.in_link:
            if self.current_href:
                self.current_links.append(
                    {
                        "text": clean_text("".join(self.current_link_text)),
                        "href": self.current_href,
                        "line": self.current_link_line,
                    }
                )

            self.in_link = False
            self.current_href = None
            self.current_link_text = []
            return

        if tag == self.current_tag:
            raw_text = "".join(self.current_text)
            text = clean_block_text(raw_text)

            if text or self.current_links:
                self.blocks.append(
                    {
                        "tag": tag,
                        "text": text,
                        "lines": raw_text.split("\n"),
                        "links": list(self.current_links),
                    }
                )

            self.current_tag = None
            self.current_text = []
            self.current_links = []


def clean_heading_name(text):
    text = text.rstrip(":").strip()
    text = re.sub(r"\s+unchanged$", "", text, flags=re.IGNORECASE)
    return text


def is_mame_extras_entry(entry):
    return (
        entry["category"] == "MAME EXTRAs full sets"
        and entry["name"].endswith("EXTRAs")
    )


def download_mame_zip_for_inspection(entry, project_root, logger, current_version):
    return obtain_mame_extras_archive(
        project_root / "data" / "archive" / "mame", current_version, entry, logger,
    )


def inspect_mame_extras_zip(zip_path):
    inner_entries = []

    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue

            filename = Path(member.filename).name

            if filename.lower().endswith((".dat", ".xml")):
                inner_entries.append(filename)

    return sorted(set(inner_entries), key=str.casefold)


def expand_mame_extras_entries(entries, project_root, logger):
    expanded = []

    for entry in entries:
        if not is_mame_extras_entry(entry):
            expanded.append(entry)
            continue

        current_version = current_mame_release_version({"entries": entries})
        if current_version == "unknown":
            raise MameDeploymentError("Cannot determine MAME release for EXTRAs inspection.")
        logger.report_progress(
            source="mame", phase="inspecting_extras",
            message="Inspecting the MAME EXTRAs DAT ZIP to discover selectable collections...",
        )
        zip_path = download_mame_zip_for_inspection(entry, project_root, logger, current_version)
        inner_files = inspect_mame_extras_zip(zip_path)

        logger.progress(f"MAME EXTRAs inner DAT/XML files found: {len(inner_files)}")

        for inner_file in inner_files:
            expanded_entry = dict(entry)
            expanded_entry["parent_name"] = entry["name"]
            expanded_entry["name"] = inner_file
            expanded_entry["inner_file"] = inner_file
            expanded_entry["destination_name"] = "MAME EXTRAs"
            expanded.append(expanded_entry)

    return expanded


def read_mame_strip_versions_setting(path):
    if not path.exists():
        return DEFAULT_STRIP_VERSIONS_FROM_NON_UPDATE_FOLDERS

    return read_mame_options(path)["strip_versions_from_non_update_folders"]


def mame_setup_complete(mame_yaml_path):
    if not mame_yaml_path.exists():
        return False

    text = mame_yaml_path.read_text(encoding="utf-8")

    return MAME_SETUP_COMPLETE_MARKER in text


def write_initial_mame_yaml(path):
    lines = [
        "# dat-curator MAME configuration",
        "",
        "setup:",
        '  status: "initial"',
        "  guidance_notes: >",
        "    This is the initial MAME setup stage.",
        "",
        "    Before dat-curator generates the full MAME source YAML,",
        "    choose whether non-update MAME sets should keep version",
        "    numbers in their deployment folder names.",
        "",
        "    Delete mame_changes.yaml after reviewing this file, then",
        "    run dat-curator mame again.",
        "",
        "settings:",
        "  guidance_notes: >",
        "    Controls generated destination folder names for non-update",
        "    MAME sets.",
        "",
        "    When true, a source name such as MAME 0.287 ROMs (merged)",
        "    deploys under DatRoot/MAME/MAME ROMs (merged).",
        "",
        "    When false, the same source deploys under",
        "    DatRoot/MAME/MAME 0.287 ROMs (merged).",
        "",
        "    Choose individual Update sets in download or skip. Each",
        "    selected family follows newer ranges independently, including",
        "    standard and dir2dat variants.",
        "    MAME Update sets always keep their version range in the",
        "    destination folder name.",
        (
            "  strip_versions_from_non_update_folders: "
            f"{str(DEFAULT_STRIP_VERSIONS_FROM_NON_UPDATE_FOLDERS).lower()}"
        ),
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def write_initial_mame_changes_yaml(path):
    lines = [
        "# dat-curator MAME setup gate",
        "#",
        "# Review config/sources/mame.yaml before deleting this file.",
        "#",
        "# This first setup stage determines how destination",
        "# folder names will be generated for non-update MAME sets.",
        "#",
        "# No MAME inventory has been generated yet.",
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def grouped_destination_mapping(entries, strip_versions):
    grouped = {}

    for entry in entries:
        category = entry["category"]
        subsection = entry["subsection"]
        name = entry["name"]
        destination = destination_folder_for_entry(entry, strip_versions)

        grouped.setdefault(category, {}).setdefault(subsection, {})[name] = destination

    return dict(sorted(grouped.items(), key=lambda item: item[0].casefold()))


def write_grouped_yaml_mapping(lines, heading, grouped, write_heading=True):
    if write_heading:
        lines.append(f"{heading}:")

    if not grouped:
        if write_heading:
            lines.append("  []")
        return

    for category, subsections in grouped.items():
        if not subsections or (set(subsections) == {None} and not subsections[None]):
            lines.append(f"  {yaml_quote(category)}: {{}}")
            continue
        lines.append(f"  {yaml_quote(category)}:")

        for subsection, items in subsections.items():
            if subsection is None:
                for name, destination in items.items():
                    lines.append(
                        f"    {yaml_quote(name)}: {yaml_quote(destination)}"
                    )
                continue

            if not items:
                lines.append(f"    {yaml_quote(subsection)}: {{}}")
                continue
            lines.append(f"    {yaml_quote(subsection)}:")

            for name, destination in items.items():
                lines.append(
                    f"      {yaml_quote(name)}: {yaml_quote(destination)}"
                )


def is_update_category(category):
    return category == "MAME Update sets"


def versionless_mame_folder_name(name, category):
    return versionless_folder_name(name, category, "MAME")


def destination_folder_for_entry(entry, strip_versions):
    if entry.get("destination_name"):
        return entry["destination_name"]

    if strip_versions:
        return versionless_mame_folder_name(entry["name"], entry["category"])

    return entry["name"]


def clean_text(value):
    return " ".join(value.split())


def clean_block_text(value):
    lines = [
        clean_text(line)
        for line in value.splitlines()
        if clean_text(line)
    ]

    return "\n".join(lines)


def fetch_mame_index_page():
    request = urllib.request.Request(
        MAME_INDEX_URL,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read().decode("utf-8", errors="replace")


def classify_mame_link(link_text, href):
    lowered_text = link_text.casefold()
    lowered_href = href.casefold()

    if href.startswith("magnet:"):
        return "magnet"

    if "dir2dat" in lowered_text or "dir2dat" in lowered_href:
        return "dir2dat"

    if "datfile" in lowered_text or "datfiles" in lowered_text:
        return "datfile"

    if lowered_href.endswith((".dat", ".zip", ".7z")):
        return "datfile"

    return "other"


def is_category(text):
    return text in SUPPORTED_CATEGORIES or text == STOP_CATEGORY


def is_subsection(text):
    if not text:
        return False

    if text.startswith(("Set:", "Datfile:", "Datfiles:", "Datfile (dir2dat):", "Note:")):
        return False

    if is_category(text):
        return False

    return True


def extract_line_value(text, prefix):
    if not text.startswith(prefix):
        return None

    return clean_text(text[len(prefix):])


def normalise_dat_name(name, dat_type):
    if dat_type == "dir2dat" and "(dir2dat)" not in name.casefold():
        return f"{name} (dir2dat)"

    return name


def parse_mame_blocks(blocks):
    entries = []
    unsupported_links = []

    in_scope = False
    current_category = None
    current_subsection = None
    current_set_name = None

    for block in blocks:
        text = block["text"]
        links = block["links"]
        text_lines = block["lines"]

        if text == START_CATEGORY:
            in_scope = True

        if text == STOP_CATEGORY:
            break

        if not in_scope:
            continue

        if is_category(text):
            current_category = clean_heading_name(text)
            current_subsection = None
            current_set_name = None
            continue

        if is_subsection(text) and not links:
            current_subsection = text
            current_set_name = None
            continue

        for line_number, text_line in enumerate(text_lines):
            text_line = clean_text(text_line)
            line_links = [link for link in links if link["line"] == line_number]

            if not text_line:
                continue

            if is_category(text_line):
                current_category = clean_heading_name(text_line)
                current_subsection = None
                current_set_name = None
                continue

            if is_subsection(text_line) and not links:
                current_subsection = text_line
                current_set_name = None
                continue

            set_name = extract_line_value(text_line, "Set:")
            if set_name:
                current_set_name = set_name
                # Magnet links belong to Set lines; record them as unsupported
                # rather than matching them by caption against DAT links.
                for link in line_links:
                    if link["href"].startswith("magnet:"):
                        unsupported_links.append({
                            "category": current_category or "Unknown",
                            "subsection": current_subsection,
                            "text": clean_text(link["text"]) or set_name,
                            "url": link["href"],
                            "type": "magnet",
                        })
                continue

            dat_type_from_line = None
            dat_name = None

            if text_line.startswith("Datfile (dir2dat):"):
                dat_type_from_line = "dir2dat"
                dat_name = extract_line_value(text_line, "Datfile (dir2dat):")

            elif text_line.startswith("Datfile:"):
                dat_type_from_line = "datfile"
                dat_name = extract_line_value(text_line, "Datfile:")

            elif text_line.startswith("Datfiles:"):
                dat_type_from_line = "datfile"
                dat_name = extract_line_value(text_line, "Datfiles:")

            if dat_name:
                matching_links = [
                    link for link in line_links
                    if clean_text(link.get("text", "")) == dat_name
                ]

                if not matching_links:
                    matching_links = [
                        link for link in line_links
                        if dat_name in clean_text(link.get("text", ""))
                    ]

                if not matching_links:
                    entries.append(
                        {
                            "category": current_category or "Unknown",
                            "subsection": current_subsection,
                            "set_name": current_set_name,
                            "name": normalise_dat_name(dat_name, dat_type_from_line),
                            "dat_type": dat_type_from_line,
                            "url": None,
                        }
                    )
                    continue

                for link in matching_links:
                    href = link["href"]
                    link_text = clean_text(link["text"]) or dat_name

                    if href.startswith("magnet:"):
                        unsupported_links.append(
                            {
                                "category": current_category or "Unknown",
                                "subsection": current_subsection,
                                "text": link_text,
                                "url": href,
                                "type": "magnet",
                            }
                        )
                        continue

                    link_dat_type = dat_type_from_line

                    if "(dir2dat)" in link_text.casefold():
                        link_dat_type = "dir2dat"

                    entry_name = normalise_dat_name(
                        link_text or dat_name,
                        link_dat_type,
                    )

                    entries.append(
                        {
                            "category": current_category or "Unknown",
                            "subsection": current_subsection,
                            "set_name": current_set_name,
                            "name": entry_name,
                            "dat_type": link_dat_type,
                            "url": urljoin(MAME_INDEX_URL, href),
                        }
                    )

                continue

    return entries, unsupported_links


def parse_mame_inventory(html):
    parser = MameIndexParser()
    parser.feed(html)

    entries, unsupported_links = parse_mame_blocks(parser.blocks)

    return {
        "source": {
            "name": "MAME Sets & Datfiles",
            "index_url": MAME_INDEX_URL,
        },
        "entries": entries,
        "unsupported_links": unsupported_links,
    }


def grouped_entry_names(entries):
    grouped = {}

    for entry in entries:
        category = entry["category"]
        subsection = entry["subsection"]
        name = entry["name"]

        grouped.setdefault(category, {}).setdefault(subsection, []).append(name)

    for category, subsections in grouped.items():
        for subsection, names in subsections.items():
            subsections[subsection] = sorted(set(names), key=str.casefold)

    return dict(sorted(grouped.items(), key=lambda item: item[0].casefold()))


def grouped_unsupported_names(unsupported_links):
    grouped = {}

    for link in unsupported_links:
        category = link.get("category") or "Unknown"
        subsection = link.get("subsection")
        name = link.get("text") or link.get("type")

        grouped.setdefault(category, {}).setdefault(subsection, []).append(name)

    for category, subsections in grouped.items():
        for subsection, names in subsections.items():
            subsections[subsection] = sorted(set(names), key=str.casefold)

    return dict(sorted(grouped.items(), key=lambda item: item[0].casefold()))


def write_grouped_yaml_list(lines, heading, grouped):
    lines.append(f"{heading}:")

    if not grouped:
        lines.append("  []")
        return

    for category, subsections in grouped.items():
        lines.append(f"  {yaml_quote(category)}:")

        if not subsections:
            lines.append("    []")
            continue

        direct_names = subsections.get(None, [])

        for name in direct_names:
            lines.append(f"    - {yaml_quote(name)}")

        for subsection, names in subsections.items():
            if subsection is None:
                continue

            lines.append(f"    {yaml_quote(subsection)}:")

            if names:
                for name in names:
                    lines.append(f"      - {yaml_quote(name)}")
            else:
                lines.append("      []")


def empty_grouped_template(grouped):
    template = {}

    for category, subsections in grouped.items():
        template[category] = {}

        for subsection in subsections:
            template[category][subsection] = []

    return template


def write_first_run_mame_yaml(path, inventory, strip_versions, project_root, logger):
    yaml_entries = expand_mame_extras_entries(
        inventory["entries"],
        project_root,
        logger,
    )

    skip_template = grouped_destination_mapping(yaml_entries, strip_versions)

    lines = [
        "# dat-curator MAME configuration",
        "",
        "setup:",
        f'  status: "{MAME_SETUP_COMPLETE_MARKER}"',
        "  guidance_notes: >",
        "    This file was generated from the Pleasuredome MAME Sets",
        "    and Datfiles page.",
        "",
        "    All supported DAT entries have been placed in skip by",
        "    default. Move any DAT entries you want from skip to download.",
        "",
        "    Magnet links and non-DAT links are recorded in the inventory",
        "    JSON only.",
        "",
        "source:",
        '  name: "MAME Sets & Datfiles"',
        f"  index_url: {yaml_quote(MAME_INDEX_URL)}",
        "",
        "settings:",
        "  guidance_notes: >",
        "    Controls generated destination folder names for non-update",
        "    MAME sets.",
        "",
        "    When true, version numbers are stripped from non-update",
        "    deployment folder names.",
        "",
        "    When false, version numbers are kept in non-update",
        "    deployment folder names.",
        "",
        "    The GUI updates generated download and skip destinations when",
        "    this preference changes. When editing this YAML manually after",
        "    initial setup, update the corresponding destination mappings",
        "    too; changing the preference alone does not rewrite them.",
        "",
        "    Choose individual Update sets in download or skip. Each",
        "    selected family follows newer ranges independently, including",
        "    standard and dir2dat variants.",
        "    MAME Update sets always keep their version range in the",
        "    destination folder name.",
        f"  strip_versions_from_non_update_folders: {str(strip_versions).lower()}",
        "",
        "download:",
        "  guidance_notes: >",
        "    MAME DAT entries listed here will be downloaded and deployed.",
        "    Empty category mappings are provided for convenience.",
        "    Move wanted DAT entries from skip into matching categories.",
        "    Remove the {} when adding entries; use {} for empty mappings.",
        "",
    ]

    download_template = {
        category: {subsection: {} for subsection in subsections}
        for category, subsections in skip_template.items()
    }
    write_grouped_yaml_mapping(lines, "download", download_template, write_heading=False)

    lines.extend([
        "",
        "skip:",
        "  guidance_notes: >",
        "    MAME DAT entries listed here are available but will not be",
        "    downloaded. Move entries from here to download if you want them.",
        "",
    ])

    write_grouped_yaml_mapping(lines, "skip", skip_template, write_heading=False)

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def write_first_run_mame_changes_yaml(path, inventory):
    lines = [
        "# dat-curator MAME first-run review gate",
        "#",
        "# The initial MAME inventory has been generated.",
        "# Review config/sources/mame.yaml, move wanted DAT entries",
        "# from skip to download, then delete this file and run dat-curator again.",
        "",
        "important:",
        "  - Review strip_versions_from_non_update_folders before deleting this file.",
        "  - This setting controls generated destination folder names.",
        "  - Changing it later may change where MAME DATs are deployed.",
        "  - MAME Update sets always keep their version range in the folder name.",
        "",
        "source:",
        f"  {yaml_quote(MAME_INDEX_URL)}",
        "",
        "supported_entries:",
        f"  {len(inventory['entries'])}",
        "",
        "unsupported_entries:",
        f"  {len(inventory['unsupported_links'])}",
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def write_mame_inventory_json(path, inventory):
    path.write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def run_mame(logger, sources_dir, state_dir, project_root):
    mame_yaml = sources_dir / MAME_YAML
    changes_yaml = sources_dir / MAME_CHANGES_YAML
    inventory_json = state_dir / MAME_STATE_JSON

    #
    # Stage 1:
    # Initial configuration gate
    #

    if not mame_yaml.exists():
        write_initial_mame_yaml(mame_yaml)
        write_initial_mame_changes_yaml(changes_yaml)

        logger.log("Created initial MAME setup configuration.")
        logger.log(f"Created: {mame_yaml}")
        logger.log(f"Created setup gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/mame.yaml")
        print("  Choose your preferred folder naming policy")
        print("  Delete config/sources/mame_changes.yaml")
        print("  Run dat-curator mame again")

        return SourceResult(
            source_name="mame",
            source_label="MAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Initial MAME configuration requires review.",
            details=[str(mame_yaml), str(changes_yaml)],
        )

    #
    # Gate still exists
    #

    if changes_yaml.exists():
        message = f"Review and delete this file before running again: {changes_yaml}"

        logger.log("MAME changes gate detected.")
        logger.log(message)

        return SourceResult(
            source_name="mame",
            source_label="MAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message=message,
        )

    #
    # Stage 2:
    # Generate full inventory YAML
    #

    if not mame_setup_complete(mame_yaml):
        logger.report_progress(
            source="mame",
            phase="generating_inventory",
            message="Preparing the initial MAME inventory...",
        )
        logger.log("Generating MAME inventory using configured folder policy...")

        logger.report_progress(
            source="mame",
            phase="fetching_inventory",
            message="Fetching the Pleasuredome MAME inventory...",
        )

        try:
            html = fetch_mame_index_page()
        except OSError as error:
            logger.log("Unable to fetch Pleasuredome MAME Sets & Datfiles page.")
            logger.log("The site may be temporarily unavailable. Try again later.")
            logger.log(f"Error: {error}")
            return SourceResult(
                source_name="mame",
                source_label="MAME",
                outcome=RESULT_NETWORK_FAILURE,
                message="Unable to fetch the Pleasuredome MAME inventory.",
                details=[str(error)],
            )

        logger.report_progress(
            source="mame",
            phase="parsing_inventory",
            message="Parsing MAME inventory entries...",
        )

        inventory = parse_mame_inventory(html)

        logger.log(f"MAME supported DAT entries: {len(inventory['entries'])}")
        logger.log(f"MAME unsupported links: {len(inventory['unsupported_links'])}")

        logger.report_progress(
            source="mame",
            phase="saving_inventory",
            message="Saving the initial MAME inventory...",
        )

        write_mame_inventory_json(inventory_json, inventory)
        logger.log(f"Created/updated: {inventory_json}")


        strip_versions = read_mame_strip_versions_setting(mame_yaml)

        logger.report_progress(
            source="mame",
            phase="preparing_review",
            message="Preparing MAME selections for initial review...",
        )

        try:
            write_first_run_mame_yaml(
                path=mame_yaml,
                inventory=inventory,
                strip_versions=strip_versions,
                project_root=project_root,
                logger=logger,
            )
        except (ArchiveInspectionError, MameDeploymentError, OSError, ValueError, zipfile.BadZipFile) as error:
            logger.log(f"MAME EXTRAs inspection stopped: {error}")
            return SourceResult(
                source_name="mame", source_label="MAME",
                outcome=RESULT_ARCHIVE_FAILURE,
                message="MAME initial inventory could not be completed safely.",
                details=[str(error)],
            )

        write_first_run_mame_changes_yaml(changes_yaml, inventory)

        logger.log(f"Updated: {mame_yaml}")
        logger.log(f"Created review gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/mame.yaml")
        print("  Move wanted DATs from skip to download")
        print("  Optionally edit destination folders")
        print("  Delete config/sources/mame_changes.yaml")
        print("  Run dat-curator mame again")

        return SourceResult(
            source_name="mame",
            source_label="MAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Generated MAME inventory requires initial review.",
            details=[str(mame_yaml), str(changes_yaml)],
        )

    logger.report_progress(
        source="mame",
        phase="fetching_inventory",
        message="Fetching the Pleasuredome MAME inventory...",
    )
    logger.log("Fetching Pleasuredome MAME index page...")
    try:
        html = fetch_mame_index_page()
    except OSError as error:
        logger.log("Unable to fetch Pleasuredome MAME Sets & Datfiles page.")
        logger.log("The site may be temporarily unavailable. Try again later.")
        logger.log(f"Error: {error}")
        return SourceResult(
            source_name="mame",
            source_label="MAME",
            outcome=RESULT_NETWORK_FAILURE,
            message="Unable to fetch the Pleasuredome MAME inventory.",
            details=[str(error)],
        )

    logger.report_progress(
        source="mame",
        phase="parsing_inventory",
        message="Parsing MAME inventory entries...",
    )
    logger.log("Parsing MAME inventory...")
    inventory = parse_mame_inventory(html)

    logger.log(f"MAME supported DAT entries: {len(inventory['entries'])}")
    logger.log(f"MAME unsupported links: {len(inventory['unsupported_links'])}")

    categories = sorted(
        {entry["category"] for entry in inventory["entries"]},
        key=str.casefold,
    )

    logger.log(f"MAME supported categories: {len(categories)}")
    for category in categories:
        count = sum(1 for entry in inventory["entries"] if entry["category"] == category)
        logger.log(f"  {category}: {count}")

    logger.report_progress(
        source="mame",
        phase="saving_inventory",
        message="Saving the refreshed MAME inventory...",
    )

    write_mame_inventory_json(inventory_json, inventory)
    logger.log(f"Created/updated: {inventory_json}")

    logger.report_progress(
        source="mame",
        phase="processing_selections",
        message="Preparing selected MAME DATs...",
    )

    return deploy_selected_mame_entries(
        project_root=project_root,
        sources_dir=sources_dir,
        state_dir=state_dir,
        logger=logger,
    )
