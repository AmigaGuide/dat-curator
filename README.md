# dat-curator

dat-curator is a Python-based DAT acquisition and archive management tool designed to assist ROM management workflows for applications such as RomVault and clrmamepro.

The project focuses on:

* acquiring DAT files from supported preservation projects and repositories
* organising DAT archives into version-aware snapshots
* self-cleaning archive retention
* review-gated workflow safety
* human-readable YAML configuration
* deployment-ready DAT organisation

dat-curator is not a ROM manager. Instead, it focuses specifically on DAT acquisition, archive management, and deployment preparation for ROM management software.

## General Workflow

Depending on the source being used, dat-curator currently supports:

* automated DAT acquisition
* GitHub release parsing
* HTML inventory parsing
* manual DAT integration workflows
* ZIP archive acquisition
* version-aware archive snapshots
* self-cleaning archive retention
* review-gated workflow safety
* deployment-ready DAT organisation for RomVault

## Current Supported Sources

### Redump

Redump.org is a preservation project dedicated to creating accurate, verified dumps of optical-based gaming media, including CDs, DVDs, GD-ROMs, UMDs, Blu-ray discs, and many other laser-read formats. Best known for its strict verification standards and detailed metadata, Redump also maintains DAT files for BIOS and firmware dumps required by certain systems, helping ensure long-term preservation and reliable emulation support.

dat-curator currently supports automated DAT acquisition from Redump.

https://redump.org/

---

### No-Intro

No-Intro is a long-running preservation project focused on creating clean, verified dumps of classic software and games across cartridge, floppy disk, cassette, and many other media formats. Originally created to remove the flashy “intro” screens added by release groups, No-Intro became known for its strict verification standards and accurate naming conventions, and today maintains archival DATs covering everything from early home computers to modern disc-based systems.

dat-curator currently supports manual Love Pack integration for No-Intro DAT collections.

https://datomatic.no-intro.org/

---

### MAME

MAME is a long-running open-source emulator originally created to preserve and emulate arcade machines, allowing classic arcade games to run on modern hardware. Since merging with the MESS project in 2015, MAME has expanded far beyond arcades and now emulates thousands of computers, consoles, handhelds, calculators, and other electronic systems — effectively becoming a preservation platform for almost any vintage hardware with a processor.

https://www.mamedev.org/

---

### MAME (Pleasuredome)

The Pleasuredome MAME collections are curated DAT sets designed to match specific versions of MAME, helping users maintain accurate, version-compatible ROM and CHD collections for preservation and emulation purposes.

dat-curator currently supports automated acquisition of Pleasuredome MAME DAT collections, including:

* merged, non-merged, and split ROM sets
* CHD DATs
* Software List DATs
* rollback/update sets
* alternate `(dir2dat)` CHD variants
* selected MAME EXTRAs

The rollback sets provided by Pleasuredome can also be used to rebuild or maintain older MAME collection versions over time.

https://pleasuredome.github.io/pleasuredome/mame/index.html

---

### MAME Reference Sets (Pleasuredome)

The “MAME Reference Sets” are curated reference DAT collections intended to provide streamlined ROM and CHD sets for specific MAME versions.

Unlike the main Pleasuredome MAME collections, the Reference Sets focus specifically on ROM and CHD preservation and do not currently provide:

* Software List DATs
* rollback/update sets

These sets are primarily intended as stable archival reference collections which can optionally be rebuilt or updated using the rollback sets from the main Pleasuredome MAME collections.

https://pleasuredome.github.io/pleasuredome/mame/mame-reference-sets/index.html

---

### HBMAME

HBMAME is a modified version of MAME 0.245 focused on running unofficial arcade content, including fan-made hacks, homebrew games, and experimental builds that aren’t part of the main MAME project. It’s commonly used by arcade enthusiasts who want access to custom or altered versions of classic arcade titles alongside standard emulation support.

dat-curator currently supports automated acquisition of Pleasuredome HBMAME DAT collections.

https://pleasuredome.github.io/pleasuredome/nonmame/hbmame/index.html

---

### NonMAME (Pleasuredome)

The "NonMAME" collection is the name used by the PleasureDome team for ROM and support-file sets intended for emulators and platforms outside of MAME itself.

These sets currently include collections for:

* Demul
* FinalBurn Neo
* Fruit Machines
* Kawaks
* PinMAME
* Raine
* Future Pinball
* Visual Pinball

The Pleasuredome team refers to these collections collectively as "NonMAME" because they target emulator ecosystems outside the main MAME project.

dat-curator currently supports automated acquisition of Pleasuredome NonMAME DAT collections.

https://pleasuredome.github.io/pleasuredome/nonmame/index.html

---

### TeknoParrot

TeknoParrot is a Windows-based loader and compatibility platform designed to run modern arcade games on standard PC hardware. Originally focused on arcade systems that already used Windows PCs internally, TeknoParrot supports a wide range of contemporary arcade platforms and often allows games to be played with custom controllers, enhanced resolutions, and other quality-of-life improvements outside of their original cabinets.

dat-curator currently supports automated acquisition of the Eggmansworld TeknoParrot RomVault DAT releases hosted on GitHub.

https://github.com/Eggmansworld/Datfiles/releases/tag/teknoparrot

## Review Gates

dat-curator uses review gates (`*_changes.yaml`) to help prevent unexpected upstream changes from silently altering deployment behaviour.

This is particularly important for:

* first-run source approval
* upstream inventory drift
* MAME/HBMAME update-set transitions
* changing archive inventories

## Archive Management

DAT archives are stored as version-aware snapshots beneath the local archive folder structure.

Example:

```text
data/archive/mame/0.288/
data/archive/hbmame/0.288/
data/archive/teknoparrot/2026-05-30/
```

Archive pruning is configurable via `keep_versions` within `config.yaml`, allowing dat-curator to automatically remove older archived DAT snapshots based on user preference.

## RomVault Integration

dat-curator is designed to prepare deployment-ready DAT structures suitable for RomVault workflows, including optional ToSort integration where required by a given source.

---

## Installation

Clone the repository:

```bash
git clone https://github.com/AmigaGuide/dat-curator.git
cd dat-curator
```

## Requirements

dat-curator currently targets Python 3.10 or newer.

The project currently relies only on standard Python libraries plus a small number of external dependencies listed within `requirements.txt`.

## Configuration

Copy the example configuration:

```bash
copy config\config.example.yaml config\config.yaml
```

Edit `config/config.yaml` to match your local environment.

Example:

```yaml
romvault:
  datroot_parent: "C:\ROMVault\DatRoot"
  tosort: "C:\ROMVault\ToSort"

archive:
  keep_versions: 4

sources:
  redump:
    enabled: true
    romset_folder: "Redump"

  nointro:
    enabled: true
    romset_folder: "No-Intro"

  mame:
    enabled: true
    romset_folder: "MAME"

  hbmame:
    enabled: true
    romset_folder: "HBMAME"

  nonmame:
    enabled: true
    romset_folder: "NonMAME"

  teknoparrot:
    enabled: true
    romset_folder: "TeknoParrot"
```

## Usage

Run an individual source:

```bash
python -m dat_curator redump
python -m dat_curator nointro
python -m dat_curator mame
python -m dat_curator hbmame
python -m dat_curator nonmame
python -m dat_curator teknoparrot
```

Run all enabled sources:

```bash
python -m dat_curator all
```

## First-Run Workflow

Most sources use a review-gated first-run workflow.

During the initial run, dat-curator will:

* obtain the current inventory
* generate source YAML configuration files
* generate a corresponding `*_changes.yaml` review gate

Example:

```text
config/sources/mame.yaml
config/sources/mame_changes.yaml
```

After reviewing and adjusting the generated YAML configuration:

1. delete the corresponding `*_changes.yaml`
2. rerun dat-curator

This helps prevent accidental automated deployment changes caused by upstream inventory changes or incorrect first-run configuration.

## Source YAML Configuration

Each source maintains its own YAML configuration beneath:

```text
config/sources/
```

Examples:

```text
config/sources/redump.yaml
config/sources/nointro.yaml
config/sources/mame.yaml
config/sources/hbmame.yaml
config/sources/nonmame.yaml
config/sources/teknoparrot.yaml
```

These YAML files determine:

* which DAT collections are enabled
* deployment folder names
* source-specific behaviour
* manual inclusion/exclusion preferences

## Archive Structure

Downloaded DAT archives are stored beneath:

```text
data/archive/
```

Examples:

```text
data/archive/redump/
data/archive/mame/0.288/
data/archive/hbmame/0.288/
data/archive/teknoparrot/2026-05-30/
```

Archive retention is controlled using:

```yaml
archive:
  keep_versions: 4
```

Older archive snapshots are automatically pruned once the configured retention limit is exceeded.

## RomVault Deployment Structure

dat-curator prepares deployment-ready DAT structures suitable for RomVault workflows.

Example deployment structure:

```text
DatRoot/
├── Redump/
├── No-Intro/
├── MAME/
├── HBMAME/
├── NonMAME/
└── TeknoParrot/
```

Some sources may additionally place supporting artefacts into RomVault's `ToSort` folder when required.

## Safety Features

dat-curator includes several safeguards intended to reduce accidental deployment problems:

* review-gated first-run workflow
* review-gated inventory changes (added/removed platforms)
* version-aware archive snapshots
* configurable archive retention
* optional deployment clean-up safety
* streamed large-file downloading
* partial-download handling using `.part` files

## Design Philosophy

dat-curator focuses on:

* preserving clean archive history
* minimising unnecessary storage growth
* maintaining human-readable configuration
* supporting long-term ROM preservation workflows
* integrating cleanly with existing ROM management software

The project intentionally avoids becoming a ROM manager itself.

## Planned Features

Planned or experimental areas currently under consideration include:

* additional preservation-project integrations
* improved change detection
* optional hash validation
* additional deployment targets
* richer reporting and statistics
* optional GUI tooling

## Development Status

dat-curator is an actively evolving personal project and remains under continuous development.

The project currently prioritises:

* correctness
* archive safety
* deployment reliability
* maintainable modular architecture

Behaviour, configuration formats, and supported sources may continue to evolve over time.

## Development Notes

Portions of this project were developed with assistance from Generative AI tools (ChatGPT by OpenAI). All generated code, documentation, and configuration logic were reviewed, tested, and adapted for the project requirements by the project author.

Generative AI assistance is primarily used to help accelerate prototyping, refactoring, documentation, and repetitive development tasks.

---

## Project Independence

dat-curator is an independent project and is not affiliated with:

* Redump.org
* No-Intro
* Pleasuredome
* RomVault
* DatVault
* TeknoParrot

All trademarks, project names, and referenced services remain the property of their respective owners.

---

## License

See `LICENSE`.
