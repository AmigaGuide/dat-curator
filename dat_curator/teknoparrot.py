import json
import urllib.request

from .teknoparrot_deploy import deploy_selected_teknoparrot_entries


TEKNOPARROT_API_URL = (
    "https://api.github.com/repos/Eggmansworld/Datfiles/releases/tags/teknoparrot"
)

TEKNOPARROT_YAML = "teknoparrot.yaml"
TEKNOPARROT_CHANGES_YAML = "teknoparrot_changes.yaml"
TEKNOPARROT_STATE_JSON = "teknoparrot_inventory.json"


def yaml_quote(value):
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def fetch_teknoparrot_release_json():
    request = urllib.request.Request(
        TEKNOPARROT_API_URL,
        headers={
            "User-Agent": "dat-curator/0.1",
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


def write_first_run_teknoparrot_yaml(path, inventory):
    lines = [
        "# dat-curator TeknoParrot configuration",
        "#",
        "# This file was generated from the Eggmansworld GitHub release asset.",
        "#",
        "# First-run instructions:",
        '# - Supported ZIP assets have been placed in "download" by default.',
        "# - Edit the deployment folder names if required.",
        "#",
        "",
        "source:",
        '  name: "TeknoParrot"',
        f"  api_url: {yaml_quote(TEKNOPARROT_API_URL)}",
        f"  release_name: {yaml_quote(inventory['source'].get('release_name') or '')}",
        f"  published_at: {yaml_quote(inventory['source'].get('published_at') or '')}",
        "",
        "settings:",
        "  # TeknoParrot deployment folders are intentionally stable by default.",
        "  # The release ZIP filename remains versioned in the local archive.",
        "  use_stable_deployment_folders: true",
        "",
        "download:",
    ]

    if not inventory["assets"]:
        lines.append("  []")
    else:
        for asset in inventory["assets"]:
            lines.append(
                f"  {yaml_quote(asset['name'])}: "
                f'{yaml_quote(".")}'
            )            
            
    lines.extend([
        "",
        "skip:",
        "  []",
        "",
    ])

    path.write_text("\n".join(lines), encoding="utf-8")


def write_first_run_teknoparrot_changes_yaml(path, inventory):
    lines = [
        "# dat-curator TeknoParrot first-run review gate",
        "#",
        "# The initial TeknoParrot release inventory has been generated.",
        "# Review config/sources/teknoparrot.yaml, then delete this file",
        "# and run dat-curator again.",
        "",
        "source:",
        f"  {yaml_quote(inventory['source'].get('html_url') or '')}",
        "",
        "release_name:",
        f"  {yaml_quote(inventory['source'].get('release_name') or '')}",
        "",
        "published_at:",
        f"  {yaml_quote(inventory['source'].get('published_at') or '')}",
        "",
        "supported_assets:",
        f"  {len(inventory['assets'])}",
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")


def run_teknoparrot(logger, sources_dir, state_dir, project_root):
    teknoparrot_yaml = sources_dir / TEKNOPARROT_YAML
    changes_yaml = sources_dir / TEKNOPARROT_CHANGES_YAML
    inventory_json = state_dir / TEKNOPARROT_STATE_JSON

    if changes_yaml.exists():
        logger.log("TeknoParrot changes gate detected.")
        logger.log(f"Review and delete this file before running again: {changes_yaml}")
        return

    logger.log("Fetching Eggmansworld TeknoParrot GitHub release metadata...")

    try:
        release = fetch_teknoparrot_release_json()
    except OSError as error:
        logger.log("Unable to fetch TeknoParrot GitHub release metadata.")
        logger.log("GitHub may be temporarily unavailable. Try again later.")
        logger.log(f"Error: {error}")
        return

    logger.log("Parsing TeknoParrot release assets...")
    inventory = parse_teknoparrot_inventory(release)

    logger.log(f"TeknoParrot release: {inventory['source'].get('release_name')}")
    logger.log(f"TeknoParrot published at: {inventory['source'].get('published_at')}")
    logger.log(f"TeknoParrot supported ZIP assets: {len(inventory['assets'])}")

    for asset in inventory["assets"]:
        logger.log(f"  {asset['name']}")

    write_teknoparrot_inventory_json(inventory_json, inventory)
    logger.log(f"Created/updated: {inventory_json}")

    if not teknoparrot_yaml.exists():
        write_first_run_teknoparrot_yaml(teknoparrot_yaml, inventory)
        write_first_run_teknoparrot_changes_yaml(changes_yaml, inventory)

        logger.log(f"Created: {teknoparrot_yaml}")
        logger.log(f"Created review gate: {changes_yaml}")

        print()
        print("Next step:")
        print("  Review config/sources/teknoparrot.yaml")
        print("  Delete config/sources/teknoparrot_changes.yaml")
        print("  Run dat-curator teknoparrot")
        return

    deploy_selected_teknoparrot_entries(
        project_root=project_root,
        sources_dir=sources_dir,
        state_dir=state_dir,
        logger=logger,
    )
