import json
import urllib.request
import re

from . import __version__
from .result import (
    RESULT_COMPLETED,
    RESULT_NETWORK_FAILURE,
    RESULT_REVIEW_REQUIRED,
    SourceResult,
)
from .teknoparrot_deploy import deploy_selected_teknoparrot_entries


TEKNOPARROT_API_URL = (
    "https://api.github.com/repos/Eggmansworld/TeknoParrot/releases/latest"
)

TEKNOPARROT_STATE_JSON = "teknoparrot_inventory.json"
TEKNOPARROT_YAML = "teknoparrot.yaml"
TEKNOPARROT_CHANGES_YAML = "teknoparrot_changes.yaml"

DAT_ASSET_PATTERN = re.compile(
    r"^TeknoParrot\.Collection\.\d{4}-\d{2}-\d{2}"
    r"_RomVault(?:\.Rev\.\d+)?\.zip$",
    re.IGNORECASE,
)

# Legacy compatibility:
# Earlier TeknoParrot releases included separate PCSX2x6 Extras ZIPs.
# These are no longer expected in current releases, but support is
# retained for historical releases and possible future reappearance.
#
# Unrecognised ZIP assets must continue to trigger a review gate.
PCSX2_EXTRAS_ASSET_PATTERN = re.compile(
    r"^TeknoParrot\.Collection\.PCSX2x6\.extras\.\d{4}-\d{2}-\d{2}_RomVault\.zip$",
    re.IGNORECASE,
)


def write_teknoparrot_first_run_changes_yaml(path, inventory):
    dat_assets = teknoparrot_dat_assets(inventory)
    known_extras = teknoparrot_known_extras(inventory)
    unknown_assets = teknoparrot_unknown_assets(inventory)

    lines = [
        "# dat-curator TeknoParrot first-run review gate",
        "#",
        "# The initial TeknoParrot inventory has been generated.",
        "# Review config/sources/teknoparrot.yaml, move wanted folders",
        "# from skip to download, then delete this file and run dat-curator again.",
        "",
        "status: review_required",
        "",
        "dat_assets:",
    ]

    if dat_assets:
        for asset in dat_assets:
            lines.append(f'  - "{asset["name"]}"')
    else:
        lines.append("  []")

    lines.extend([
        "",
        "known_extras:",
    ])

    if known_extras:
        for asset in known_extras:
            lines.append(f'  - "{asset["name"]}"')
    else:
        lines.append("  []")

    lines.extend([
        "",
        "unknown_assets:",
    ])

    if unknown_assets:
        for asset in unknown_assets:
            lines.append(f'  - "{asset["name"]}"')
    else:
        lines.append("  []")

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def teknoparrot_dat_assets(inventory):
    return [asset for asset in inventory["assets"] if asset["type"] == "dat"]


def teknoparrot_known_extras(inventory):
    return [asset for asset in inventory["assets"] if asset["type"] == "pcsx2x6_extras"]


def teknoparrot_unknown_assets(inventory):
    return [asset for asset in inventory["assets"] if asset["type"] == "unknown"]


def write_teknoparrot_yaml(path, inventory):
    dat_assets = teknoparrot_dat_assets(inventory)
    known_extras = teknoparrot_known_extras(inventory)
    unknown_assets = teknoparrot_unknown_assets(inventory)

    lines = [
        "# dat-curator TeknoParrot configuration",
        "",
        "source:",
        '  name: "TeknoParrot"',
        f'  api_url: "{TEKNOPARROT_API_URL}"',
        "  guidance_notes: >",
        "    This file is generated from Eggmansworld's TeknoParrot GitHub",
        "    release assets.",
        "",
        "    TeknoParrot DAT collections are selected by folder name. The",
        "    selected folders are extracted from the TeknoParrot collection ZIP",
        "    and deployed to the configured DAT destination.",
        "",
        "    Known extras archives are informational only. They are obtained",
        "    automatically when at least one TeknoParrot DAT folder is selected,",
        "    and are copied unchanged to ToSort.",
        "",
        "download:",
        "  guidance_notes: >",
        "    TeknoParrot folders listed here will be deployed from the",
        "    TeknoParrot collection ZIP.",
        "  TeknoParrot:",
        "    []",
        "",
        "skip:",
        "  guidance_notes: >",
        "    TeknoParrot folders listed here are available but will not be",
        "    deployed. Move wanted folders to download.",
        "  TeknoParrot:",
        '    - "TeknoParrot Collection"',
        '    - "TeknoParrot Supplementary"',
        "",
        "known_extras:",
        "  guidance_notes: >",
        "    These recognised extras archives are not user-selectable.",
        "    If at least one TeknoParrot DAT folder is selected, they are",
        "    downloaded and copied unchanged to ToSort.",
        "  pcsx2x6:",
    ]

    if known_extras:
        for asset in known_extras:
            lines.append(f'    - "{asset["name"]}"')
    else:
        lines.append("    []")

    lines.extend([
        "",
        "unknown_assets:",
        "  guidance_notes: >",
        "    These release assets are not recognised by dat-curator.",
        "    They are not downloaded, extracted, copied to ToSort, or deployed.",
        "    If this section contains entries, teknoparrot_changes.yaml will be",
        "    created and deployment will be blocked until the code is updated.",
    ])

    if unknown_assets:
        lines.append("  assets:")
        for asset in unknown_assets:
            lines.append(f'    - "{asset["name"]}"')
    else:
        lines.append("  assets: []")

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def write_teknoparrot_changes_yaml(path, unknown_assets):
    lines = [
        "# dat-curator TeknoParrot review gate",
        "#",
        "# Unknown TeknoParrot release assets were found.",
        "# dat-curator does not currently know how to process these files.",
        "#",
        "# Do not delete this file until the new content has been reviewed.",
        "# The source code may need to be updated before deployment is safe.",
        "",
        "status: review_required",
        "",
        "unknown_assets:",
    ]

    for asset in unknown_assets:
        lines.append(f'  - "{asset["name"]}"')

    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def classify_teknoparrot_asset(asset):
    name = asset.get("name", "")

    if not name.lower().endswith(".zip"):
        return "ignored"

    if "source code" in name.casefold():
        return "ignored"

    if DAT_ASSET_PATTERN.fullmatch(name):
        return "dat"

    if PCSX2_EXTRAS_ASSET_PATTERN.fullmatch(name):
        return "pcsx2x6_extras"

    return "unknown"


def fetch_teknoparrot_release_json():
    request = urllib.request.Request(
        TEKNOPARROT_API_URL,

        headers={"User-Agent": f"dat-curator/{__version__}",
            "Accept": "application/vnd.github+json",
        },
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def is_teknoparrot_extras_asset(asset):
    name = asset.get("name", "")

    return (
        name.lower().endswith(".zip")
        and "pcsx2x6.extras" in name.casefold()
        and "_romvault" in name.casefold()
    )


def is_teknoparrot_dat_asset(asset):
    name = asset.get("name", "")

    if not name.lower().endswith(".zip"):
        return False

    if "source code" in name.casefold():
        return False

    if is_teknoparrot_extras_asset(asset):
        return False

    return True


def parse_teknoparrot_inventory(release):
    assets = []

    for asset in release.get("assets", []):
        asset_type = classify_teknoparrot_asset(asset)

        if asset_type == "ignored":
            continue

        assets.append(
            {
                "name": asset["name"],
                "type": asset_type,
                "url": asset["browser_download_url"],
                "size": asset.get("size"),
                "content_type": asset.get("content_type"),
                "created_at": asset.get("created_at"),
                "updated_at": asset.get("updated_at"),
            }
        )

    return {
        "source": {
            "name": "TeknoParrot",
            "api_url": TEKNOPARROT_API_URL,
            "html_url": release.get("html_url"),
            "tag_name": release.get("tag_name"),
            "release_name": release.get("name"),
            "published_at": release.get("published_at"),
        },
        "assets": assets,
    }


def write_teknoparrot_inventory_json(path, inventory):
    path.write_text(
        json.dumps(inventory, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def run_teknoparrot(logger, sources_dir, state_dir, project_root):
    inventory_json = state_dir / TEKNOPARROT_STATE_JSON
    teknoparrot_yaml = sources_dir / TEKNOPARROT_YAML
    changes_yaml = sources_dir / TEKNOPARROT_CHANGES_YAML

    if changes_yaml.exists():
        message = f"Review and delete this file before running again: {changes_yaml}"

        logger.log("TeknoParrot changes gate detected.")
        logger.log(message)

        return SourceResult(
            source_name="teknoparrot",
            source_label="TeknoParrot",
            outcome=RESULT_REVIEW_REQUIRED,
            message=message,
        )

    logger.report_progress(
        source="teknoparrot",
        phase="fetching_release",
        message="Checking GitHub for the latest TeknoParrot release...",
    )

    try:
        release = fetch_teknoparrot_release_json()
    except OSError as error:
        logger.log("Unable to fetch TeknoParrot GitHub release metadata.")
        logger.log("GitHub may be temporarily unavailable. Try again later.")
        logger.log(f"Error: {error}")

        return SourceResult(
            source_name="teknoparrot",
            source_label="TeknoParrot",
            outcome=RESULT_NETWORK_FAILURE,
            message="Unable to fetch TeknoParrot GitHub release metadata.",
            details=[str(error)],
        )

    logger.report_progress(
        source="teknoparrot",
        phase="parsing_release",
        message="Classifying TeknoParrot release assets...",
    )
    inventory = parse_teknoparrot_inventory(release)

    logger.log(f"TeknoParrot release: {inventory['source'].get('release_name')}")
    logger.log(f"TeknoParrot published at: {inventory['source'].get('published_at')}")
    logger.log(f"TeknoParrot supported ZIP assets: {len(inventory['assets'])}")

    for asset in inventory["assets"]:
        logger.log(f"  {asset['name']}")

    logger.report_progress(
        source="teknoparrot",
        phase="saving_inventory",
        message="Saving TeknoParrot release inventory...",
    )

    write_teknoparrot_inventory_json(inventory_json, inventory)
    logger.log(f"Created/updated: {inventory_json}")

    teknoparrot_yaml = sources_dir / TEKNOPARROT_YAML
    changes_yaml = sources_dir / TEKNOPARROT_CHANGES_YAML

    unknown_assets = teknoparrot_unknown_assets(inventory)

    if not teknoparrot_yaml.exists():
        write_teknoparrot_yaml(teknoparrot_yaml, inventory)
        write_teknoparrot_first_run_changes_yaml(changes_yaml, inventory)

        logger.log(f"Created: {teknoparrot_yaml}")
        logger.log(f"Created review gate: {changes_yaml}")
        logger.log("Review TeknoParrot selections before deployment.")
        return SourceResult(
            source_name="teknoparrot",
            source_label="TeknoParrot",
            outcome=RESULT_REVIEW_REQUIRED,
            message="TeknoParrot initial configuration requires review.",
            details=[
                str(teknoparrot_yaml),
                str(changes_yaml),
            ],
        )

    if unknown_assets:
        write_teknoparrot_changes_yaml(changes_yaml, unknown_assets)
        logger.log("Unknown TeknoParrot assets detected.")
        logger.log(f"Created review gate: {changes_yaml}")
        logger.log("Deployment skipped until TeknoParrot support is updated.")
        return SourceResult(
            source_name="teknoparrot",
            source_label="TeknoParrot",
            outcome=RESULT_REVIEW_REQUIRED,
            message="Unknown TeknoParrot release assets require review.",
            details=[str(changes_yaml)],
        )

    deploy_selected_teknoparrot_entries(
        project_root=project_root,
        sources_dir=sources_dir,
        state_dir=state_dir,
        logger=logger,
    )

    return SourceResult(
        source_name="teknoparrot",
        source_label="TeknoParrot",
        outcome=RESULT_COMPLETED,
        message="TeknoParrot completed successfully.",
    )
