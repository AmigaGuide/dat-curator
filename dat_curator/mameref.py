import json
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin

from . import __version__
from .result import (
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)
from .mameref_deploy import deploy_selected_mameref_entries
from .yaml_utils import yaml_quote


MAMEREF_INDEX_URL = (
    "https://pleasuredome.github.io/pleasuredome/mame/"
    "mame-reference-sets/index.html"
)

MAMEREF_YAML = "mameref.yaml"
MAMEREF_CHANGES_YAML = "mameref_changes.yaml"
MAMEREF_STATE_JSON = "mameref_inventory.json"

START_CATEGORY = "MAME Reference Sets Samples:"
STOP_CATEGORY = "Guide:"

SUPPORTED_PREFIXES = (
    "Datfile samples:",
    "Datfile (dir2dat):",
    "Datfile: (dir2dat):",
    "Datfile:",
)

IGNORED_PREFIXES = (
    "Listinfo:",
    "Listxml:",
)


class MameRefIndexParser(HTMLParser):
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
                    }
                )

            self.in_link = False
            self.current_href = None
            self.current_link_text = []
            return

        if tag == self.current_tag:
            text = clean_block_text("".join(self.current_text))

            if text or self.current_links:
                self.blocks.append(
                    {
                        "tag": tag,
                        "text": text,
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


def fetch_mameref_index_page():
    request = urllib.request.Request(
        MAMEREF_INDEX_URL,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read().decode("utf-8", errors="replace")


def is_category(text):
    return (
        text == START_CATEGORY
        or (
            text.startswith("MAME ")
            and text.endswith(":")
            and "Reference Set" in text
        )
    )


def extract_line_value(text, prefix):
    if not text.startswith(prefix):
        return None

    return clean_text(text[len(prefix):])


def line_is_supported_dat(text):
    return any(text.startswith(prefix) for prefix in SUPPORTED_PREFIXES)


def line_is_ignored(text):
    return any(text.startswith(prefix) for prefix in IGNORED_PREFIXES)


def dat_type_from_line(text):
    if "dir2dat" in text.casefold():
        return "dir2dat"

    if text.startswith("Datfile samples:"):
        return "samples"

    return "datfile"


def dat_name_from_line(text):
    for prefix in SUPPORTED_PREFIXES:
        value = extract_line_value(text, prefix)

        if value:
            return value

    return None


def parse_mameref_blocks(blocks):
    entries = []
    unsupported_links = []

    in_scope = False
    current_category = None
    link_index = 0

    for block in blocks:
        text = block["text"]
        links = block["links"]
        text_lines = text.splitlines() or [""]

        for text_line in text_lines:
            text_line = clean_text(text_line)

            if not text_line:
                continue

            if text_line == START_CATEGORY:
                in_scope = True
                current_category = text_line.rstrip(":")
                continue

            if text_line == STOP_CATEGORY:
                return entries, unsupported_links

            if not in_scope:
                continue

            if is_category(text_line):
                current_category = text_line.rstrip(":")
                continue

            if text_line.startswith("Set:"):
                link_index += 1
                continue

            if line_is_ignored(text_line):
                link_index += 1
                continue

            if not line_is_supported_dat(text_line):
                continue

            dat_name = dat_name_from_line(text_line)
            if not dat_name:
                continue

            if link_index >= len(links):
                continue

            link = links[link_index]
            link_index += 1

            href = link["href"]

            if href.startswith("magnet:"):
                unsupported_links.append(
                    {
                        "category": current_category or "Unknown",
                        "text": link["text"] or dat_name,
                        "url": href,
                        "type": "magnet",
                    }
                )
                continue

            entries.append(
                {
                    "category": current_category or "Unknown",
                    "name": dat_name,
                    "dat_type": dat_type_from_line(text_line),
                    "url": urljoin(MAMEREF_INDEX_URL, href),
                    "destination_name": dat_name,
                }
            )

    return entries, unsupported_links


def parse_mameref_inventory(html):
    parser = MameRefIndexParser()
    parser.feed(html)

    entries, unsupported_links = parse_mameref_blocks(parser.blocks)

    return {
        "source": {
            "name": "MAME Reference Sets",
            "index_url": MAMEREF_INDEX_URL,
        },
        "entries": entries,
        "unsupported_links": unsupported_links,
    }


def grouped_destination_mapping(entries):
    grouped = {}

    for entry in entries:
        category = entry["category"]
        name = entry["name"]
        destination = entry["destination_name"]

        grouped.setdefault(category, {})[name] = destination

    return grouped


def write_grouped_yaml_mapping(lines, heading, grouped, write_heading=True):
    if write_heading:
        lines.append(f"{heading}:")

    if not grouped:
        if write_heading:
            lines.append("  []")
        return

    for category, items in grouped.items():
        if not items:
            lines.append(f"  {yaml_quote(category)}: {{}}")
            continue
        lines.append(f"  {yaml_quote(category)}:")

        for name, destination in items.items():
            lines.append(
                f"    {yaml_quote(name)}: {yaml_quote(destination)}"
            )


def write_first_run_mameref_yaml(path, inventory):
    skip_template = grouped_destination_mapping(inventory["entries"])

    lines = [
        "# dat-curator MAME Reference Sets configuration",
        "",
        "source:",
        '  name: "MAME Reference Sets"',
        f"  index_url: {yaml_quote(MAMEREF_INDEX_URL)}",
        "  guidance_notes: >",
        "    This file was generated from the Pleasuredome MAME Reference",
        "    Sets page.",
        "",
        "    All supported DAT entries have been placed in skip by default.",
        "    Move any DAT entries you want from skip to download.",
        "",
        "    Listinfo, Listxml, magnet links, guides and merging notes",
        "    are ignored.",
        "",
        "download:",
        "  guidance_notes: >",
        "    MAME Reference Set DAT entries listed here will be downloaded",
        "    and deployed. Empty category mappings are provided for convenience.",
        "    Move wanted DAT entries from skip into matching categories.",
        "    Remove the {} when adding entries; use {} for empty mappings.",
        "",
    ]

    download_template = {category: {} for category in skip_template}
    write_grouped_yaml_mapping(lines, "download", download_template, write_heading=False)

    lines.extend([
        "",
        "skip:",
        "  guidance_notes: >",
        "    MAME Reference Set DAT entries listed here are available but",
        "    will not be downloaded. Move entries from here to download if",
        "    you want them.",
        "",
    ])

    write_grouped_yaml_mapping(lines, "skip", skip_template, write_heading=False)

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def write_first_run_mameref_changes_yaml(path, inventory):
    lines = [
        "# dat-curator MAME Reference Sets first-run review gate",
        "#",
        "# The initial MAME Reference Sets inventory has been generated.",
        "# Review config/sources/mameref.yaml, move wanted DAT entries",
        "# from skip to download, then delete this file and run dat-curator again.",
        "",
        "source:",
        f"  {yaml_quote(MAMEREF_INDEX_URL)}",
        "",
        "supported_entries:",
        f"  {len(inventory['entries'])}",
        "",
        "unsupported_links:",
        f"  {len(inventory['unsupported_links'])}",
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def write_mameref_inventory_json(path, inventory):
    path.write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def run_mameref(logger, sources_dir, state_dir, project_root):
    mameref_yaml = sources_dir / MAMEREF_YAML
    changes_yaml = sources_dir / MAMEREF_CHANGES_YAML
    inventory_json = state_dir / MAMEREF_STATE_JSON

    if changes_yaml.exists():
        message = f"Review and delete this file before running again: {changes_yaml}"

        logger.log("MAME Reference Sets changes gate detected.")
        logger.log(message)

        return SourceResult(
            source_name="mameref",
            source_label="MAME Reference Sets",
            outcome=RESULT_REVIEW_REQUIRED,
            message=message,
        )

    logger.report_progress(
        source="mameref",
        phase="fetching_inventory",
        message="Fetching the Pleasuredome MAME Reference Sets inventory...",
    )
    logger.log("Fetching Pleasuredome MAME Reference Sets page...")

    try:
        html = fetch_mameref_index_page()
    except OSError as error:
        logger.log("Unable to fetch Pleasuredome MAME Reference Sets page.")
        logger.log("The site may be temporarily unavailable. Try again later.")
        logger.log(f"Error: {error}")

        return SourceResult(
            source_name="mameref",
            source_label="MAME Reference Sets",
            outcome=RESULT_NETWORK_FAILURE,
            message="Unable to fetch the Pleasuredome MAME Reference Sets inventory.",
            details=[str(error)],
        )

    logger.report_progress(
        source="mameref",
        phase="parsing_inventory",
        message="Parsing MAME Reference Sets inventory entries...",
    )
    logger.log("Parsing MAME Reference Sets inventory...")
    inventory = parse_mameref_inventory(html)

    logger.log(f"MAME Reference Sets supported DAT entries: {len(inventory['entries'])}")
    logger.log(f"MAME Reference Sets unsupported links: {len(inventory['unsupported_links'])}")

    categories = sorted(
        {entry["category"] for entry in inventory["entries"]},
        key=str.casefold,
    )

    logger.log(f"MAME Reference Sets categories: {len(categories)}")
    for category in categories:
        count = sum(1 for entry in inventory["entries"] if entry["category"] == category)
        logger.log(f"  {category}: {count}")

    logger.report_progress(
        source="mameref",
        phase="saving_inventory",
        message="Saving the MAME Reference Sets inventory...",
    )

    write_mameref_inventory_json(inventory_json, inventory)
    logger.log(f"Created/updated: {inventory_json}")

    if not mameref_yaml.exists():
        logger.report_progress(
            source="mameref",
            phase="preparing_review",
            message="Preparing MAME Reference Sets for initial review...",
        )

        write_first_run_mameref_yaml(mameref_yaml, inventory)
        write_first_run_mameref_changes_yaml(changes_yaml, inventory)

        logger.log(f"Created: {mameref_yaml}")
        logger.log(f"Created review gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/mameref.yaml")
        print("  Move wanted DAT entries from skip to download")
        print("  Delete config/sources/mameref_changes.yaml")
        print("  Run dat-curator mameref")
        return SourceResult(
            source_name="mameref",
            source_label="MAME Reference Sets",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Generated MAME Reference Sets inventory requires initial review.",
            details=[str(mameref_yaml), str(changes_yaml)],
        )

    logger.report_progress(
        source="mameref",
        phase="processing_selections",
        message="Preparing selected MAME Reference Set DATs...",
    )

    return deploy_selected_mameref_entries(
        project_root=project_root,
        sources_dir=sources_dir,
        state_dir=state_dir,
        logger=logger,
    )
