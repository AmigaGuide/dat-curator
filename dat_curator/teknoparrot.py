import json
import urllib.request

from .teknoparrot_deploy import deploy_selected_teknoparrot_entries
from . import __version__


TEKNOPARROT_API_URL = (
    "https://api.github.com/repos/Eggmansworld/TeknoParrot/releases/latest"
)

TEKNOPARROT_STATE_JSON = "teknoparrot_inventory.json"


def fetch_teknoparrot_release_json():
    request = urllib.request.Request(
        TEKNOPARROT_API_URL,

        headers={"User-Agent": f"dat-curator/{__version__}",
            "Accept": "application/vnd.github+json",
        },
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def is_valid_teknoparrot_asset(asset):
    name = asset.get("name", "")

    if not name.lower().endswith(".zip"):
        return False

    if "source code" in name.casefold():
        return False

    return True


def parse_teknoparrot_inventory(release):
    assets = []

    for asset in release.get("assets", []):
        if not is_valid_teknoparrot_asset(asset):
            continue

        assets.append(
            {
                "name": asset["name"],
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

    logger.progress(
        "TeknoParrot: checking for updated release..."
    )

    try:
        release = fetch_teknoparrot_release_json()
    except OSError as error:
        logger.log("Unable to fetch TeknoParrot GitHub release metadata.")
        logger.log("GitHub may be temporarily unavailable. Try again later.")
        logger.log(f"Error: {error}")
        return

    logger.progress(
        "TeknoParrot: parsing release assets..."
    )
    inventory = parse_teknoparrot_inventory(release)

    logger.log(f"TeknoParrot release: {inventory['source'].get('release_name')}")
    logger.log(f"TeknoParrot published at: {inventory['source'].get('published_at')}")
    logger.log(f"TeknoParrot supported ZIP assets: {len(inventory['assets'])}")

    for asset in inventory["assets"]:
        logger.log(f"  {asset['name']}")

    write_teknoparrot_inventory_json(inventory_json, inventory)
    logger.log(f"Created/updated: {inventory_json}")

    deploy_selected_teknoparrot_entries(
        project_root=project_root,
        sources_dir=sources_dir,
        state_dir=state_dir,
        logger=logger,
    )
