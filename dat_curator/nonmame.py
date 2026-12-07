import json
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin

from . import __version__
from .nonmame_deploy import (
    deploy_selected_nonmame_entries,
    normalise_nonmame_entry_name,
)
from .yaml_utils import yaml_quote
from .result import (
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)


NONMAME_INDEX_URL = "https://pleasuredome.github.io/pleasuredome/nonmame/index.html"

NONMAME_YAML = "nonmame.yaml"
NONMAME_CHANGES_YAML = "nonmame_changes.yaml"
NONMAME_STATE_JSON = "nonmame_inventory.json"

EXCLUDED_CATEGORIES = {
    "HBMAME",
    "View On GitHub",
    "[PLEASUREDOME HOME]",
}

SUPPORTED_PREFIXES = (
    "Datfile:",
    "Datfiles:",
)

STOP_PREFIXES = (
    "Guide:",
    "Guides:",
    "Merging explained:",
)


class NonMameHtmlParser(HTMLParser):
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


def fetch_url(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": f"dat-curator/{__version__}"},
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_nonmame_index_page():
    return fetch_url(NONMAME_INDEX_URL)


def fetch_nonmame_category_page(url):
    return fetch_url(url)


def line_is_supported_dat(text):
    return any(text.startswith(prefix) for prefix in SUPPORTED_PREFIXES)


def line_is_stop_marker(text):
    return any(text.startswith(prefix) for prefix in STOP_PREFIXES)


def dat_name_from_line(text):
    for prefix in SUPPORTED_PREFIXES:
        if text.startswith(prefix):
            return clean_text(text[len(prefix):])

    return None


def parse_nonmame_category_index(html):
    parser = NonMameHtmlParser()
    parser.feed(html)

    categories = []

    for block in parser.blocks:
        for link in block["links"]:
            name = clean_text(link["text"])
            href = link["href"]

            if not name or not href:
                continue

            if name in EXCLUDED_CATEGORIES:
                continue

            if href.startswith("magnet:"):
                continue

            categories.append(
                {
                    "name": name,
                    "url": urljoin(NONMAME_INDEX_URL, href),
                }
            )

    return categories


def parse_nonmame_category_entries(category, html):
    parser = NonMameHtmlParser()
    parser.feed(html)

    entries = []
    unsupported_links = []

    for block in parser.blocks:
        text_lines = block["text"].splitlines() or [""]
        links = block["links"]
        link_index = 0

        for text_line in text_lines:
            text_line = clean_text(text_line)

            if not text_line:
                continue

            if line_is_stop_marker(text_line):
                return entries, unsupported_links

            if text_line.startswith("Set:"):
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
                        "category": category["name"],
                        "text": link["text"] or dat_name,
                        "url": href,
                        "type": "magnet",
                    }
                )
                continue

            entries.append(
                {
                    "category": category["name"],
                    "name": dat_name,
                    "dat_type": "datfile",
                    "url": urljoin(category["url"], href),
                    "destination_name": dat_name,
                }
            )

    return entries, unsupported_links


def parse_nonmame_inventory(index_html, logger):
    categories = parse_nonmame_category_index(index_html)

    entries = []
    unsupported_links = []

    total_categories = len(categories)

    logger.log(f"NonMAME categories found: {total_categories}")

    if total_categories:
        logger.report_progress(
            source="nonmame",
            phase="checking_categories",
            current=0,
            total=total_categories,
            message=f"Preparing to check {total_categories} NonMAME categories...",
        )

    for index, category in enumerate(categories, start=1):
        logger.report_progress(
            source="nonmame",
            phase="checking_categories",
            current=index - 1,
            total=total_categories,
            item=category["name"],
            message=(
                f"Checking category {index}/{total_categories}: "
                f"{category['name']}"
            ),
        )

        logger.log(f"  Parsing category: {category['name']}")

        try:
            category_html = fetch_nonmame_category_page(category["url"])
        except OSError as error:
            logger.log(f"  Failed to fetch category page: {category['url']}")
            logger.log(f"  Error: {error}")
            logger.log(
                "NonMAME inventory processing stopped to prevent "
                "an incomplete inventory from being saved."
            )
            raise OSError(
                f"Unable to fetch NonMAME category "
                f"'{category['name']}': {error}"
            ) from error

        category_entries, category_unsupported = parse_nonmame_category_entries(
            category,
            category_html,
        )

        logger.log(f"    DAT entries found: {len(category_entries)}")

        entries.extend(category_entries)
        unsupported_links.extend(category_unsupported)

        logger.report_progress(
            source="nonmame",
            phase="checking_categories",
            current=index,
            total=total_categories,
            item=category["name"],
            message=f"Category processed: {category['name']}",
        )

    return {
        "source": {
            "name": "NonMAME",
            "index_url": NONMAME_INDEX_URL,
        },
        "categories": categories,
        "entries": entries,
        "unsupported_links": unsupported_links,
    }


def grouped_destination_mapping(entries):
    """Build YAML mappings using stable identities for rolling DAT entries."""
    grouped = {}

    for entry in entries:
        category = entry["category"]
        stable_name = normalise_nonmame_entry_name(entry["name"])

        grouped.setdefault(category, {})[stable_name] = stable_name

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


def write_first_run_nonmame_yaml(path, inventory):
    skip_template = grouped_destination_mapping(inventory["entries"])

    lines = [
        "# dat-curator NonMAME configuration",
        "",
        "source:",
        '  name: "NonMAME"',
        f"  index_url: {yaml_quote(NONMAME_INDEX_URL)}",
        "  guidance_notes: >",
        "    This file was generated from the Pleasuredome NonMAME pages.",
        "",
        "    All supported DAT entries have been placed in skip by default.",
        "    Move any DAT entries you want from skip to download.",
        "",
        "    Magnet links and non-DAT links are recorded in the inventory",
        "    JSON only.",
        "",
        "    HBMAME is intentionally excluded because it has its own",
        "    dedicated dat-curator module.",
        "",
        "download:",
        "  guidance_notes: >",
        "    NonMAME DAT entries listed here will be downloaded and deployed.",
        "    Empty category mappings are provided for convenience.",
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
        "    NonMAME DAT entries listed here are available but will not be",
        "    downloaded. Move entries from here to download if you want them.",
        "",
    ])

    write_grouped_yaml_mapping(
        lines,
        "skip",
        skip_template,
        write_heading=False,
    )

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def write_first_run_nonmame_changes_yaml(path, inventory):
    lines = [
        "# dat-curator NonMAME first-run review gate",
        "#",
        "# The initial NonMAME inventory has been generated.",
        "# Review config/sources/nonmame.yaml, move wanted DAT entries",
        "# from skip to download, then delete this file and run dat-curator again.",
        "",
        "source:",
        f"  {yaml_quote(NONMAME_INDEX_URL)}",
        "",
        "categories:",
        f"  {len(inventory['categories'])}",
        "",
        "supported_entries:",
        f"  {len(inventory['entries'])}",
        "",
        "unsupported_links:",
        f"  {len(inventory['unsupported_links'])}",
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def write_nonmame_inventory_json(path, inventory):
    path.write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def run_nonmame(logger, sources_dir, state_dir, project_root):
    nonmame_yaml = sources_dir / NONMAME_YAML
    changes_yaml = sources_dir / NONMAME_CHANGES_YAML
    inventory_json = state_dir / NONMAME_STATE_JSON

    if changes_yaml.exists():
        logger.log("NonMAME changes gate detected.")
        logger.log(f"Review and delete this file before running again: {changes_yaml}")
        return SourceResult(
            source_name="nonmame",
            source_label="NonMAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message=f"Review and delete this file before running again: {changes_yaml}",
        )

    logger.report_progress(
        source="nonmame",
        phase="fetching_inventory",
        message="Fetching the Pleasuredome NonMAME index...",
    )
    logger.log("Fetching Pleasuredome NonMAME index page...")

    try:
        index_html = fetch_nonmame_index_page()
    except OSError as error:
        logger.log("Unable to fetch Pleasuredome NonMAME index page.")
        logger.log("The site may be temporarily unavailable. Try again later.")
        logger.log(f"Error: {error}")
        return SourceResult(
            source_name="nonmame",
            source_label="NonMAME",
            outcome=RESULT_NETWORK_FAILURE,
            message="Unable to fetch the Pleasuredome NonMAME index.",
            details=[str(error)],
        )

    logger.report_progress(
        source="nonmame",
        phase="parsing_inventory",
        message="Discovering NonMAME categories...",
    )
    logger.log("Parsing NonMAME inventory...")

    try:
        inventory = parse_nonmame_inventory(index_html, logger)
    except OSError as error:
        logger.log(f"NonMAME inventory could not be completed: {error}")

        return SourceResult(
            source_name="nonmame",
            source_label="NonMAME",
            outcome=RESULT_NETWORK_FAILURE,
            message=(
                "Unable to retrieve all NonMAME category pages. "
                "The existing inventory has been preserved."
            ),
            details=[str(error)],
        )

    logger.log(f"NonMAME supported DAT entries: {len(inventory['entries'])}")
    logger.log(f"NonMAME unsupported links: {len(inventory['unsupported_links'])}")

    logger.report_progress(
        source="nonmame",
        phase="saving_inventory",
        message="Saving the NonMAME inventory...",
    )

    write_nonmame_inventory_json(inventory_json, inventory)
    logger.log(f"Created/updated: {inventory_json}")

    if not nonmame_yaml.exists():
        logger.report_progress(
            source="nonmame",
            phase="preparing_review",
            message="Preparing NonMAME selections for initial review...",
        )

        write_first_run_nonmame_yaml(nonmame_yaml, inventory)
        write_first_run_nonmame_changes_yaml(changes_yaml, inventory)

        logger.log(f"Created: {nonmame_yaml}")
        logger.log(f"Created review gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/nonmame.yaml")
        print("  Move wanted DAT entries from skip to download")
        print("  Delete config/sources/nonmame_changes.yaml")
        print("  Run dat-curator nonmame")
        return SourceResult(
            source_name="nonmame",
            source_label="NonMAME",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Generated NonMAME inventory requires initial review.",
            details=[str(nonmame_yaml), str(changes_yaml)],
        )

    logger.report_progress(
        source="nonmame",
        phase="processing_selections",
        message="Preparing selected NonMAME DATs...",
    )

    return deploy_selected_nonmame_entries(
        project_root=project_root,
        sources_dir=sources_dir,
        state_dir=state_dir,
        logger=logger,
    )
