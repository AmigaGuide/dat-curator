import json
import re
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin

from . import __version__
from .result import (
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)
from .hbmame_deploy import deploy_selected_hbmame_entries
from .yaml_utils import yaml_quote, load_yaml
from .mame_options import STRIP_KEY, save_mame_option, versionless_folder_name


HBMAME_INDEX_URL = "https://pleasuredome.github.io/pleasuredome/nonmame/hbmame/index.html"

HBMAME_YAML = "hbmame.yaml"
HBMAME_CHANGES_YAML = "hbmame_changes.yaml"
HBMAME_STATE_JSON = "hbmame_inventory.json"

START_CATEGORY = "HBMAME Update sets:"
STOP_CATEGORY = "Guide:"

DEFAULT_STRIP_VERSIONS_FROM_NON_UPDATE_FOLDERS = True
HBMAME_SETUP_COMPLETE_MARKER = "inventory_generated"

SUPPORTED_CATEGORIES = {
    "HBMAME Update sets:",
    "HBMAME BIOS and Devices sets:",
    "HBMAME full sets:",
    "HBMAME Software List full sets:",
    "HBMAME Rollback full sets:",
}


class HBMameIndexParser(HTMLParser):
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


def clean_text(value):
    return " ".join(value.split())


def clean_block_text(value):
    lines = [
        clean_text(line)
        for line in value.splitlines()
        if clean_text(line)
    ]

    return "\n".join(lines)


def clean_heading_name(text):
    text = text.rstrip(":").strip()
    text = re.sub(r"\s+unchanged$", "", text, flags=re.IGNORECASE)
    return text


def fetch_hbmame_index_page():
    request = urllib.request.Request(
        HBMAME_INDEX_URL,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read().decode("utf-8", errors="replace")


def read_hbmame_strip_versions_setting(path):
    if not path.exists():
        return DEFAULT_STRIP_VERSIONS_FROM_NON_UPDATE_FOLDERS
    config = load_yaml(path)
    if not isinstance(config, dict) or not isinstance(config.get("settings"), dict):
        raise ValueError("HBMAME configuration lacks a settings mapping.")
    value = config["settings"].get(STRIP_KEY, DEFAULT_STRIP_VERSIONS_FROM_NON_UPDATE_FOLDERS)
    if type(value) is not bool:
        raise ValueError("HBMAME folder naming preference must be true or false.")
    return value


def read_hbmame_initial_option(path):
    """Return the folder-naming preference only during initial setup."""
    if not path.exists():
        return None
    config = load_yaml(path)
    setup = config.get("setup", {}) if isinstance(config, dict) else {}
    if not isinstance(setup, dict) or setup.get("status") != "initial":
        return None
    return read_hbmame_strip_versions_setting(path)


def save_hbmame_initial_option(path, enabled):
    """Save the initial preference without rewriting comments or selections."""
    return save_mame_option(
        path, STRIP_KEY, enabled, source_label="HBMAME", require_initial=True,
    )


def hbmame_setup_complete(hbmame_yaml_path):
    if not hbmame_yaml_path.exists():
        return False

    text = hbmame_yaml_path.read_text(encoding="utf-8")

    return HBMAME_SETUP_COMPLETE_MARKER in text


def is_update_category(category):
    return category == "HBMAME Update sets"


def versionless_hbmame_folder_name(name, category):
    return versionless_folder_name(name, category, "HBMAME")


def destination_folder_for_entry(entry, strip_versions):
    if strip_versions:
        return versionless_hbmame_folder_name(entry["name"], entry["category"])

    return entry["name"]


def classify_hbmame_link(link_text, href):
    lowered_text = link_text.casefold()
    lowered_href = href.casefold()

    if href.startswith("magnet:"):
        return "magnet"

    if "dir2dat" in lowered_text or "dir2dat" in lowered_href:
        return "dir2dat"

    if "datfile" in lowered_text or "datfiles" in lowered_text:
        return "datfile"

    if lowered_href.endswith((".dat", ".xml", ".zip", ".7z")):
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


def parse_hbmame_blocks(blocks):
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
            current_subsection = clean_heading_name(text)
            current_set_name = None
            continue

        for line_number, text_line in enumerate(text_lines):
            text_line = clean_text(text_line)
            line_links = [link for link in links if link["line"] == line_number]

            if not text_line:
                continue

            if text_line == START_CATEGORY:
                in_scope = True
                current_category = clean_heading_name(text_line)
                current_subsection = None
                current_set_name = None
                continue

            if text_line == STOP_CATEGORY:
                return entries, unsupported_links

            if is_category(text_line):
                current_category = clean_heading_name(text_line)
                current_subsection = None
                current_set_name = None
                continue

            if is_subsection(text_line) and not links:
                current_subsection = clean_heading_name(text_line)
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

            elif text_line.startswith("Datfile: (dir2dat):"):
                dat_type_from_line = "dir2dat"
                dat_name = extract_line_value(text_line, "Datfile: (dir2dat):")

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
                            "url": urljoin(HBMAME_INDEX_URL, href),
                        }
                    )

                continue

    return entries, unsupported_links


def parse_hbmame_inventory(html):
    parser = HBMameIndexParser()
    parser.feed(html)

    entries, unsupported_links = parse_hbmame_blocks(parser.blocks)

    return {
        "source": {
            "name": "HBMAME Sets & Datfiles",
            "index_url": HBMAME_INDEX_URL,
        },
        "entries": entries,
        "unsupported_links": unsupported_links,
    }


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


def write_initial_hbmame_yaml(path):
    lines = [
        "# dat-curator HBMAME configuration",
        "",
        "setup:",
        '  status: "initial"',
        "  guidance_notes: >",
        "    This is the initial HBMAME setup stage.",
        "",
        "    Before dat-curator generates the full HBMAME source YAML,",
        "    choose whether non-update HBMAME sets should keep version",
        "    numbers in their deployment folder names.",
        "",
        "    Delete hbmame_changes.yaml after reviewing this file, then",
        "    run dat-curator hbmame again.",
        "",
        "settings:",
        "  guidance_notes: >",
        "    Controls generated destination folder names for non-update",
        "    HBMAME sets.",
        "",
        "    When true, a source name such as HBMAME 0.245.32 ROMs (merged)",
        "    deploys under DatRoot/HBMAME/HBMAME ROMs (merged).",
        "",
        "    When false, the same source deploys under",
        "    DatRoot/HBMAME/HBMAME 0.245.32 ROMs (merged).",
        "",
        "    HBMAME Update sets always keep their version range in the",
        "    destination folder name.",
        (
            "  strip_versions_from_non_update_folders: "
            f"{str(DEFAULT_STRIP_VERSIONS_FROM_NON_UPDATE_FOLDERS).lower()}"
        ),
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def write_initial_hbmame_changes_yaml(path):
    lines = [
        "# dat-curator HBMAME setup gate",
        "#",
        "# Review config/sources/hbmame.yaml before deleting this file.",
        "#",
        "# This first setup stage determines how destination",
        "# folder names will be generated for non-update HBMAME sets.",
        "#",
        "# No HBMAME inventory has been generated yet.",
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def write_first_run_hbmame_yaml(path, inventory, strip_versions):
    skip_template = grouped_destination_mapping(inventory["entries"], strip_versions)

    lines = [
        "# dat-curator HBMAME configuration",
        "",
        "setup:",
        f'  status: "{HBMAME_SETUP_COMPLETE_MARKER}"',
        "  guidance_notes: >",
        "    This file was generated from the Pleasuredome HBMAME Sets",
        "    and Datfiles page.",
        "",
        "    All supported DAT entries have been placed in skip by",
        "    default. Move any DAT entries you want from skip to download.",
        "",
        "    Magnet links and non-DAT links are recorded in the inventory",
        "    JSON only.",
        "",
        "source:",
        '  name: "HBMAME Sets & Datfiles"',
        f"  index_url: {yaml_quote(HBMAME_INDEX_URL)}",
        "",
        "settings:",
        "  guidance_notes: >",
        "    Controls generated destination folder names for non-update",
        "    HBMAME sets.",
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
        "    HBMAME Update sets always keep their version range in the",
        "    destination folder name.",
        f"  strip_versions_from_non_update_folders: {str(strip_versions).lower()}",
        "",
        "download:",
        "  guidance_notes: >",
        "    HBMAME DAT entries listed here will be downloaded and deployed.",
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
        "    HBMAME DAT entries listed here are available but will not be",
        "    downloaded. Move entries from here to download if you want them.",
        "",
    ])

    write_grouped_yaml_mapping(lines, "skip", skip_template, write_heading=False)

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def write_first_run_hbmame_changes_yaml(path, inventory):
    lines = [
        "# dat-curator HBMAME first-run review gate",
        "#",
        "# The initial HBMAME inventory has been generated.",
        "# Review config/sources/hbmame.yaml, move wanted DAT entries",
        "# from skip to download, then delete this file and run dat-curator again.",
        "",
        "important:",
        "  - Review strip_versions_from_non_update_folders before deleting this file.",
        "  - This setting controls generated destination folder names.",
        "  - Changing it later may change where HBMAME DATs are deployed.",
        "  - HBMAME Update sets always keep their version range in the folder name.",
        "",
        "source:",
        f"  {yaml_quote(HBMAME_INDEX_URL)}",
        "",
        "supported_entries:",
        f"  {len(inventory['entries'])}",
        "",
        "unsupported_entries:",
        f"  {len(inventory['unsupported_links'])}",
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def write_hbmame_inventory_json(path, inventory):
    path.write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def run_hbmame(logger, sources_dir, state_dir, project_root):
    hbmame_yaml = sources_dir / HBMAME_YAML
    changes_yaml = sources_dir / HBMAME_CHANGES_YAML
    inventory_json = state_dir / HBMAME_STATE_JSON

    if not hbmame_yaml.exists():
        write_initial_hbmame_yaml(hbmame_yaml)
        write_initial_hbmame_changes_yaml(changes_yaml)

        logger.log("Created initial HBMAME setup configuration.")
        logger.log(f"Created: {hbmame_yaml}")
        logger.log(f"Created setup gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/hbmame.yaml")
        print("  Choose your preferred folder naming policy")
        print("  Delete config/sources/hbmame_changes.yaml")
        print("  Run dat-curator hbmame again")

        return SourceResult(
            source_name="hbmame",
            source_label="HBMAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Initial HBMAME configuration requires review.",
            details=[str(hbmame_yaml), str(changes_yaml)],
        )

    if changes_yaml.exists():
        message = f"Review and delete this file before running again: {changes_yaml}"

        logger.log("HBMAME changes gate detected.")
        logger.log(message)

        return SourceResult(
            source_name="hbmame",
            source_label="HBMAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message=message,
        )

    if not hbmame_setup_complete(hbmame_yaml):
        logger.report_progress(
            source="hbmame",
            phase="generating_inventory",
            message="Preparing the initial HBMAME inventory...",
        )
        logger.log("Generating HBMAME inventory using configured folder policy...")

        logger.report_progress(
            source="hbmame",
            phase="fetching_inventory",
            message="Fetching the Pleasuredome HBMAME inventory...",
        )

        try:
            html = fetch_hbmame_index_page()
        except OSError as error:
            logger.log("Unable to fetch Pleasuredome HBMAME Sets & Datfiles page.")
            logger.log("The site may be temporarily unavailable. Try again later.")
            logger.log(f"Error: {error}")
            return SourceResult(
                source_name="hbmame",
                source_label="HBMAME",
                outcome=RESULT_NETWORK_FAILURE,
                message="Unable to fetch the Pleasuredome HBMAME inventory.",
                details=[str(error)],
            )

        logger.report_progress(
            source="hbmame",
            phase="parsing_inventory",
            message="Parsing HBMAME inventory entries...",
        )

        inventory = parse_hbmame_inventory(html)

        logger.log(f"HBMAME supported DAT entries: {len(inventory['entries'])}")
        logger.log(f"HBMAME unsupported links: {len(inventory['unsupported_links'])}")

        logger.report_progress(
            source="hbmame",
            phase="saving_inventory",
            message="Saving the initial HBMAME inventory...",
        )

        write_hbmame_inventory_json(inventory_json, inventory)
        logger.log(f"Created/updated: {inventory_json}")

        strip_versions = read_hbmame_strip_versions_setting(hbmame_yaml)

        logger.report_progress(
            source="hbmame",
            phase="preparing_review",
            message="Preparing HBMAME selections for initial review...",
        )

        write_first_run_hbmame_yaml(
            path=hbmame_yaml,
            inventory=inventory,
            strip_versions=strip_versions,
        )

        write_first_run_hbmame_changes_yaml(changes_yaml, inventory)

        logger.log(f"Updated: {hbmame_yaml}")
        logger.log(f"Created review gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/hbmame.yaml")
        print("  Move wanted DATs from skip to download")
        print("  Optionally edit destination folders")
        print("  Delete config/sources/hbmame_changes.yaml")
        print("  Run dat-curator hbmame again")

        return SourceResult(
            source_name="hbmame",
            source_label="HBMAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Generated HBMAME inventory requires initial review.",
            details=[str(hbmame_yaml), str(changes_yaml)],
        )

    logger.report_progress(
        source="hbmame",
        phase="fetching_inventory",
        message="Fetching the Pleasuredome HBMAME inventory...",
    )
    logger.log("Fetching Pleasuredome HBMAME Sets & Datfiles page...")

    try:
        html = fetch_hbmame_index_page()
    except OSError as error:
        logger.log("Unable to fetch Pleasuredome HBMAME Sets & Datfiles page.")
        logger.log("The site may be temporarily unavailable. Try again later.")
        logger.log(f"Error: {error}")
        return SourceResult(
            source_name="hbmame",
            source_label="HBMAME",
            outcome=RESULT_NETWORK_FAILURE,
            message="Unable to fetch the Pleasuredome HBMAME inventory.",
            details=[str(error)],
        )

    logger.report_progress(
        source="hbmame",
        phase="parsing_inventory",
        message="Parsing HBMAME inventory entries...",
    )
    logger.log("Parsing HBMAME inventory...")
    inventory = parse_hbmame_inventory(html)

    logger.log(f"HBMAME supported DAT entries: {len(inventory['entries'])}")
    logger.log(f"HBMAME unsupported links: {len(inventory['unsupported_links'])}")

    categories = sorted(
        {entry["category"] for entry in inventory["entries"]},
        key=str.casefold,
    )

    logger.log(f"HBMAME supported categories: {len(categories)}")
    for category in categories:
        count = sum(1 for entry in inventory["entries"] if entry["category"] == category)
        logger.log(f"  {category}: {count}")

    logger.report_progress(
        source="hbmame",
        phase="saving_inventory",
        message="Saving the refreshed HBMAME inventory...",
    )

    write_hbmame_inventory_json(inventory_json, inventory)
    logger.log(f"Created/updated: {inventory_json}")

    logger.report_progress(
        source="hbmame",
        phase="processing_selections",
        message="Preparing selected HBMAME DATs...",
    )

    return deploy_selected_hbmame_entries(
        project_root=project_root,
        sources_dir=sources_dir,
        state_dir=state_dir,
        logger=logger,
    )
