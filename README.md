# dat-curator

**dat-curator** is a Python tool for automatically discovering, validating, downloading, archiving, and deploying DAT files for ROM managers such as RomVault and clrmamepro.

The project focuses on:

- curated DAT acquisition
- version-aware archive management
- automated deployment workflows
- minimal unnecessary downloads
- human-readable configuration

---

## Current Supported Sources

### Redump

- DAT downloads
- BIOS DAT support
- cuesheets and GDI artefacts
- mirror support
- version-aware updates
- RomVault deployment

### No-Intro

- Love Pack integration
- "DATs not part of the database" support
- version-aware updates
- YAML-driven platform selection
- RomVault deployment

### MAME

- Pleasuredome DAT integration
- automatic inventory parsing
- Software List support
- selective MAME EXTRAs handling
- version-aware archive retention
- ZIP archive extraction and deployment
- RomVault deployment

### HBMAME

- Pleasuredome HBMAME integration
- automatic inventory parsing
- update-set support
- version-aware archive retention
- ZIP archive extraction and deployment
- RomVault deployment

### NonMAME

- Pleasuredome NonMAME integration
- GitHub Pages inventory parsing
- emulator/platform DAT categorisation
- version-aware archive retention
- ZIP archive extraction and deployment
- RomVault deployment

### TeknoParrot

- GitHub release integration
- streamed large ZIP downloads
- automatic DAT extraction
- ToSort artefact handling
- version-aware archive retention
- RomVault deployment

---

## Installation

Clone the repository:

```bash
git clone https://github.com/AmigaGuide/dat-curator.git
cd dat-curator
````

Requires:

```text
Python 3.10+
```

No external Python dependencies are currently required.

---

## Usage

Run all enabled modules:

```bash
python -m dat_curator all
```

Run individual modules:

```bash
python -m dat_curator redump
python -m dat_curator nointro
python -m dat_curator mame
python -m dat_curator hbmame
python -m dat_curator nonmame
python -m dat_curator teknoparrot
```

---

## First Run Workflow

Each source module uses a gated first-run workflow to prevent accidental downloads or deployment.

On first execution:

* source configuration YAML files are generated
* inventory data is parsed
* review gates are created
* no deployment occurs until the user explicitly approves the configuration

Typical workflow:

1. Run module
2. Review generated YAML
3. Move desired entries from `skip` → `download`
4. Delete corresponding `*_changes.yaml`
5. Run module again

---

## Configuration

Runtime configuration is generated automatically beneath:

```text
config/
data/
logs/
```

These folders are intentionally excluded from Git.

Example configuration areas:

```text
config/config.yaml
config/sources/redump.yaml
config/sources/nointro.yaml
config/sources/mame.yaml
config/sources/hbmame.yaml
config/sources/nonmame.yaml
config/sources/teknoparrot.yaml
```

---

## Archive Management

Downloaded content is archived locally using version-aware folder structures.

Example:

```text
data/archive/mame/0.288/MAME ROMs (merged)/
```

Archive retention is controlled using:

```yaml
archive:
  keep_versions:
```

Older archive versions are automatically pruned after successful deployment.

---

## RomVault Deployment

dat-curator can automatically deploy DATs into RomVault DatRoot folders.

Example:

```text
C:\RomVault\DatRoot\
```

Deployment features include:

* automatic extraction of ZIP archives
* managed cleanup of previous DAT deployments
* version-aware deployment folders
* selective deployment support for MAME EXTRAs

---

## MAME EXTRAs Handling

MAME EXTRAs are treated as a special deployment case.

Rather than forcing deployment of all included DATs, dat-curator dynamically inspects the EXTRAs ZIP archive and exposes individual DATs for selection in `mame.yaml`.

Example:

```yaml
"MAME EXTRAs full sets":
  "MAME EXTRAs":
    "artwork.dat": "MAME EXTRAs"
    "samples.dat": "MAME EXTRAs"
    "all_non-zipped_content.dat": "MAME EXTRAs"
```

This allows users to selectively deploy only the EXTRAs DATs they actually use.

---

## Design Philosophy

dat-curator intentionally favours:

* simple and auditable logic
* human-readable configuration
* explicit user approval gates
* version-aware workflows
* minimal hidden automation
* safe deployment behaviour
* self-cleaning archive retention

The project avoids silently modifying user configuration wherever possible.

---

## Review Gates

dat-curator uses review gates (`*_changes.yaml`) to prevent silent upstream changes from automatically altering deployment behaviour.

This is especially important for:
- MAME update-set transitions
- first-run source approval
- upstream inventory drift

---

## Planned Features

Potential future work includes:

* additional DAT sources
* improved reporting and summaries
* enhanced archive inspection
* optional metadata validation
* optional GUI tooling
* advanced deployment filtering

---

## Development Notes

Portions of this project were developed with assistance from Generative AI tools (ChatGPT by OpenAI). All generated code was reviewed, tested, and adapted for the project requirements by the project author.

---

## License

See `LICENSE`.

---

## Notes

This project is independent and is not affiliated with:

* Redump.org
* No-Intro
* Pleasuredome
* RomVault

All trademarks and project names remain the property of their respective owners.

