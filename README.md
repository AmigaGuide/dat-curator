# dat-curator

dat-curator is a Python-based DAT acquisition, archive management, and
deployment tool designed to assist ROM management workflows for
applications such as RomVault and clrmamepro.

The project focuses on:

-   acquiring DAT files from supported preservation projects and
    repositories
-   organising DAT archives into version-aware snapshots
-   self-cleaning archive retention
-   review-gated workflow safety
-   human-readable YAML configuration
-   deployment-ready DAT organisation
-   providing both command-line and graphical workflows

dat-curator is not a ROM manager. Instead, it focuses specifically on
DAT acquisition, archive management, and deployment preparation for ROM
management software.

## Key Features

Depending on the source being used, dat-curator currently supports:

-   automated DAT acquisition
-   GitHub release parsing
-   HTML inventory parsing
-   manual DAT integration workflows
-   ZIP archive acquisition
-   version-aware archive snapshots
-   configurable archive retention
-   review-gated first-run and inventory-change workflows
-   source-specific YAML configuration
-   deployment-ready DAT organisation for RomVault
-   optional ToSort deployment for supporting artefacts
-   persisted source run results
-   command-line and graphical operation
-   real-time activity logging in the GUI

## Graphical Interface

dat-curator includes a CustomTkinter-based graphical interface for
managing and running supported sources.

The GUI currently provides:

-   source selection and source-specific configuration
-   source status and summary information
-   Run and Review Changes actions
-   save and discard handling for configuration changes
-   real-time activity log streaming
-   persisted success, failure, and review-required state
-   immediate source status updates while a source is running
-   expandable and collapsible source categories where required

The GUI can be launched with:

``` bash
python -m dat_curator gui
```

The command-line interface remains fully supported and uses the same
underlying source processing and result handling.

## Current Supported Sources

### Redump

Redump is a preservation project dedicated to creating accurate,
verified dumps of optical-based gaming media, including CDs, DVDs,
GD-ROMs, UMDs, Blu-ray discs, and many other laser-read formats. It is
known for strict verification standards and detailed metadata, and also
maintains DAT files for BIOS and firmware dumps required by certain
systems.

dat-curator uses Redump.info, which is the actively maintained location
for current Redump dataset updates and newly supported systems.

Current Redump support includes:

-   automated inventory discovery
-   standard Redump DAT files
-   optional DAT files containing Serial/Version metadata
-   Cuesheets where offered
-   BIOS DAT files
-   per-platform selection
-   version-aware archive snapshots
-   detection of new or changed upstream download offerings

SBI downloads are intentionally ignored.

https://redump.info/

------------------------------------------------------------------------

### No-Intro

No-Intro is a long-running preservation project focused on creating
clean, verified dumps of classic software and games across cartridge,
floppy disk, cassette, and many other media formats. Originally created
to remove the flashy "intro" screens added by release groups, No-Intro
became known for its strict verification standards and accurate naming
conventions, and today maintains archival DATs covering everything from
early home computers to modern disc-based systems.

dat-curator currently supports manual Love Pack integration for No-Intro
DAT collections, including platform selection and deployment through the
common dat-curator workflow.

https://datomatic.no-intro.org/

------------------------------------------------------------------------

### MAME

MAME is a long-running open-source emulator originally created to
preserve and emulate arcade machines, allowing classic arcade games to
run on modern hardware. Since merging with the MESS project in 2015,
MAME has expanded far beyond arcades and now emulates thousands of
computers, consoles, handhelds, calculators, and other electronic
systems.

https://www.mamedev.org/

------------------------------------------------------------------------

### MAME (Pleasuredome)

The Pleasuredome MAME collections are curated DAT sets designed to match
specific versions of MAME, helping users maintain accurate,
version-compatible ROM and CHD collections for preservation and
emulation purposes.

dat-curator currently supports automated acquisition of Pleasuredome
MAME DAT collections, including:

-   merged, non-merged, and split ROM sets
-   CHD DATs
-   Software List DATs
-   rollback/update sets
-   alternate `(dir2dat)` CHD variants
-   selected MAME EXTRAs

The rollback sets provided by Pleasuredome can also be used to rebuild
or maintain older MAME collection versions over time.

https://pleasuredome.github.io/pleasuredome/mame/index.html

------------------------------------------------------------------------

### MAME Reference Sets (Pleasuredome)

The MAME Reference Sets are curated reference DAT collections intended
to provide streamlined ROM and CHD sets for specific MAME versions.

Unlike the main Pleasuredome MAME collections, the Reference Sets focus
specifically on ROM and CHD preservation and do not currently provide:

-   Software List DATs
-   rollback/update sets

dat-curator supports automated acquisition and deployment of these
Reference Sets independently from the main MAME source.

https://pleasuredome.github.io/pleasuredome/mame/mame-reference-sets/index.html

------------------------------------------------------------------------

### HBMAME

HBMAME is a modified version of MAME focused on running unofficial
arcade content, including fan-made hacks, homebrew games, and
experimental builds that are not part of the main MAME project.

dat-curator currently supports automated acquisition of Pleasuredome
HBMAME DAT collections.

https://pleasuredome.github.io/pleasuredome/nonmame/hbmame/index.html

------------------------------------------------------------------------

### NonMAME (Pleasuredome)

The NonMAME collection is the name used by the Pleasuredome team for ROM
and support-file sets intended for emulators and platforms outside of
MAME itself.

These sets currently include collections for:

-   Demul
-   FinalBurn Neo
-   Fruit Machines
-   Kawaks
-   PinMAME
-   Raine
-   Future Pinball
-   Visual Pinball

dat-curator supports automated acquisition of Pleasuredome NonMAME
collections while using stable internal dataset identities where
upstream labels may change.

https://pleasuredome.github.io/pleasuredome/nonmame/index.html

------------------------------------------------------------------------

### TeknoParrot

TeknoParrot is a Windows-based loader and compatibility platform
designed to run modern arcade games on standard PC hardware.

dat-curator supports automated acquisition of the Eggmansworld
TeknoParrot RomVault DAT releases hosted on GitHub, including selection
of the DATs to obtain and deployment of known supporting files to ToSort
where appropriate.

https://github.com/Eggmansworld/TeknoParrot/releases

## Installation

Clone the repository:

``` bash
git clone https://github.com/AmigaGuide/dat-curator.git
cd dat-curator
```

## Requirements

dat-curator currently targets Python 3.10 or newer.

External dependencies are listed in `requirements.txt`.

## Configuration

The main application configuration is stored in:

``` text
config/config.yaml
```

Source-specific configuration is stored separately beneath:

``` text
config/sources/
```

The main configuration contains application-wide settings such as
RomVault paths, archive retention, safety options, and whether
individual sources are enabled.

A typical configuration includes settings conceptually similar to:

``` yaml
safety:
  allow_datroot_cleanup: false

archive:
  keep_versions: 5

romvault:
  datroot_parent: "C:\\ROMVault\\DatRoot"
  tosort: "C:\\ROMVault\\ToSort"

sources:
  redump:
    enabled: true
  nointro:
    enabled: true
  mame:
    enabled: true
  mameref:
    enabled: true
  hbmame:
    enabled: true
  nonmame:
    enabled: true
  teknoparrot:
    enabled: true
```

Source YAML files are generated and maintained independently so that
platform and dataset selections do not need to be stored in the main
application configuration.

## Command-Line Usage

Run an individual source:

``` bash
python -m dat_curator redump
python -m dat_curator nointro
python -m dat_curator mame
python -m dat_curator mameref
python -m dat_curator hbmame
python -m dat_curator nonmame
python -m dat_curator teknoparrot
```

Run all enabled sources:

``` bash
python -m dat_curator all
```

Show source status:

``` bash
python -m dat_curator status
```

Launch the GUI:

``` bash
python -m dat_curator gui
```

## First-Run Workflow

Most sources use a review-gated first-run workflow.

During an initial run, dat-curator may:

-   obtain the current upstream inventory
-   generate a source YAML configuration file
-   generate a corresponding `*_changes.yaml` review gate
-   stop before acquisition or deployment until the generated
    configuration has been reviewed

Example:

``` text
config/sources/mame.yaml
config/sources/mame_changes.yaml
```

After reviewing and adjusting the generated YAML configuration:

1.  save any required source selections or configuration changes
2.  delete the corresponding `*_changes.yaml` file, or use the GUI
    review workflow where applicable
3.  rerun the source

This helps prevent unexpected upstream changes or first-run defaults
from silently altering acquisition or deployment behaviour.

## Review Gates

dat-curator uses review gates (`*_changes.yaml`) when an upstream
inventory change requires user attention.

Depending on the source, this can include:

-   first-run source approval
-   added or removed platforms
-   changing upstream dataset inventories
-   MAME/HBMAME update-set transitions
-   newly supported or removed download offerings
-   previously unknown upstream content types

The intention is to make upstream changes visible before dat-curator
changes behaviour automatically.

## Source YAML Configuration

Each source maintains its own YAML configuration beneath:

``` text
config/sources/
```

Examples:

``` text
config/sources/redump.yaml
config/sources/nointro.yaml
config/sources/mame.yaml
config/sources/mameref.yaml
config/sources/hbmame.yaml
config/sources/nonmame.yaml
config/sources/teknoparrot.yaml
```

These files determine source-specific settings such as:

-   which platforms or datasets are selected
-   source-specific acquisition options
-   deployment folder names
-   manual inclusion/exclusion preferences

For example, Redump provides a global choice between its standard DAT
files and the Serial/Version DAT variant while platform selection
remains independent.

## Archive Management

Downloaded DAT archives are stored beneath:

``` text
data/archive/
```

Archives are organised into source-specific, version-aware structures.
The exact hierarchy varies where a source requires additional identity
information.

Examples include:

``` text
data/archive/mame/<version>/
data/archive/hbmame/<version>/
data/archive/teknoparrot/<release>/
data/archive/redump/<platform>/<dat-variant>/<version>/
```

Redump keeps its standard and Serial/Version DAT archives separate so
that both variants can coexist without affecting deployment.

Archive retention is controlled by the `archive.keep_versions` setting
in `config.yaml`. Older archive snapshots are automatically pruned
according to the configured retention limit.

## RomVault Integration

dat-curator prepares deployment-ready DAT structures suitable for
RomVault workflows.

A typical deployment may resemble:

``` text
DatRoot/
├── Redump/
├── No-Intro/
├── MAME/
├── MAME Reference Sets/
├── HBMAME/
├── NonMAME/
└── TeknoParrot/
```

Some sources also place supporting artefacts into RomVault's `ToSort`
folder where appropriate. Redump Cuesheets, for example, can be retained
alongside the archived DAT version and copied to ToSort during
deployment.

Deployment cleanup is controlled by an explicit safety setting so that
destructive cleanup of managed DatRoot folders is not enabled
accidentally.

## Source Results and Status

dat-curator persists the result of source runs so that both the CLI and
GUI can distinguish between successful runs, review-required states, and
failures.

Result handling includes outcomes for situations such as:

-   completed runs
-   review-required changes
-   network failures
-   download failures
-   deployment failures
-   configuration or state failures
-   metadata failures
-   unexpected failures
-   disabled sources

The GUI uses these persisted results to display relevant review and
failure indicators without treating normal healthy states as warnings.

## Logging

dat-curator writes activity to its normal log while also supporting
listener-based real-time log streaming to the GUI.

This allows source modules to use the same logging calls for both disk
logging and graphical activity reporting rather than maintaining
separate GUI-specific log output.

## Safety Features

dat-curator includes safeguards intended to reduce accidental
acquisition and deployment problems:

-   review-gated first-run workflows
-   review-gated upstream inventory changes
-   detection of supported and previously unknown upstream offerings
-   version-aware archive snapshots
-   configurable archive retention
-   explicit deployment cleanup safety
-   streamed large-file downloading
-   partial-download handling using `.part` files
-   persisted source outcomes and failure reporting
-   blocking source execution where unsaved GUI changes would make the
    requested run ambiguous

## Design Philosophy

dat-curator focuses on:

-   preserving clean archive history
-   minimising unnecessary storage growth
-   maintaining human-readable configuration
-   making unexpected upstream changes visible
-   supporting long-term ROM preservation workflows
-   integrating cleanly with existing ROM management software
-   keeping CLI and GUI behaviour consistent

The project intentionally avoids becoming a ROM manager itself.

## Planned and Experimental Areas

Areas that may be considered as the project continues to evolve include:

-   additional preservation-project integrations
-   optional hash validation
-   additional deployment targets
-   richer reporting and statistics
-   further GUI refinement
-   broader documentation for source-specific configuration

These are areas of interest rather than commitments to a particular
implementation or release.

## Development Status

dat-curator is an actively evolving personal project and remains under
continuous development.

The project currently prioritises:

-   correctness
-   archive safety
-   deployment reliability
-   maintainable modular architecture
-   predictable handling of upstream changes
-   consistency between CLI and GUI workflows

Behaviour, configuration formats, and supported sources may continue to
evolve over time.

## Development Notes

Portions of this project were developed with assistance from Generative
AI tools (ChatGPT by OpenAI). All generated code, documentation, and
configuration logic were reviewed, tested, and adapted for the project
requirements by the project author.

Generative AI assistance is primarily used to help accelerate
prototyping, refactoring, documentation, and repetitive development
tasks.

------------------------------------------------------------------------

## Project Independence

dat-curator is an independent project and is not affiliated with:

-   Redump
-   No-Intro
-   Pleasuredome
-   RomVault
-   DatVault
-   TeknoParrot

All trademarks, project names, and referenced services remain the
property of their respective owners.

------------------------------------------------------------------------

## License

See `LICENSE`.
