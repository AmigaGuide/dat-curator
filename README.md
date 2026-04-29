# dat-curator

**dat-curator** is a Python tool for automatically discovering, validating, and maintaining DAT files for ROM managers such as clrmamepro and RomVault.

It focuses on **curated, version-aware DAT updates**, avoiding unnecessary downloads while keeping collections up to date.

---

## Current Features

* Redump integration (primary + mirror support)
* First-run setup with auto-generated configuration
* YAML-based platform selection (`redump.yaml`)
* Cached downloads page parsing
* Version-aware DAT detection using HTTP headers
* Conditional downloading (only when DATs change)
* Automatic download of related artefacts (cuesheets, GDI, BIOS DATs)
* Archive structure organised by platform and DAT version
* Validation system to prevent configuration errors
* Gated workflow requiring user review (`redump_changes.yaml`)

---

## Installation

Clone the repository:

```bash
git clone https://github.com/AmigaGuide/dat-curator.git
cd dat-curator
```

Requires Python 3.10+ (no external dependencies currently).

---

## Usage

Run:

```bash
python -m dat_curator
```

---

## First Run

On first execution:

* The Redump downloads page is parsed
* `config/config.yaml` is created
* `config/sources/redump.yaml` is generated
* `config/sources/redump_changes.yaml` is created (review gate)

### Next steps:

1. Open:

```text
config/sources/redump.yaml
```

2. Move desired platforms from `skip` → `download`

3. Delete:

```text
config/sources/redump_changes.yaml
```

4. Run again:

```bash
python -m dat_curator
```

---

## Behaviour

For each selected platform:

* The DAT endpoint is checked using HTTP HEAD
* The DAT version is extracted from the filename
* If unchanged → skip
* If new → download DAT + related artefacts

Downloads are stored in:

```text
data/archive/redump/<Platform>/<DAT version>/
```

Example:

```text
data/archive/redump/Sega Dreamcast/2026-04-28_18-09-02/
```

---

## Configuration

All runtime configuration is generated automatically:

```text
config/
data/
logs/
```

These folders are **not tracked in Git**.

---

## Design Philosophy

* Avoid unnecessary downloads
* Keep everything human-readable
* Prefer simple, auditable logic over complexity
* Fail fast when configuration or sources are inconsistent

---

## Planned Features

* Detection of upstream Redump changes (new/removed platforms)
* Additional DAT sources (No-Intro, MAME)
* Optional integration with RomVault directories
* Improved logging and reporting

---

## License

See `LICENSE`.

---

## Notes

This project is independent and not affiliated with Redump.org or RomVault.

---
