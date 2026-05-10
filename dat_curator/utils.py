import re


def safe_folder_name(name):
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip()


def redump_archive_folder_name(platform, artefact_type):
    if artefact_type == "bios_datfile":
        return safe_folder_name(f"{platform} BIOS")

    return safe_folder_name(platform)

