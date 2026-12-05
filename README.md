# dat-curator

**Free, independent DAT acquisition, curation and archive management.**

`dat-curator` is an open-source Python application for obtaining,
organising, archiving and deploying DAT files published by game
preservation projects and other freely accessible sources.

It brings multiple DAT sources into a consistent, repeatable workflow,
allowing users to discover available collections, select the DATs they
require, download or import supported releases, maintain versioned
archives and deploy the resulting files into configurable folders.

The application provides both a graphical interface and a command-line
interface, with human-readable YAML configuration, progress reporting
and review mechanisms for changes in upstream inventories.

DAT files obtained through dat-curator can be used with compatible
ROM management applications, including
[RomVault](https://www.romvault.com/),
[clrmamepro](https://mamedev.emulab.it/clrmamepro/) and
[RomCenter](https://www.romcenter.com/), subject to the DAT formats
and folder structures supported by those applications.

**dat-curator is not a ROM manager.** It does not scan, verify, rebuild
or modify ROM collections. Instead, it focuses on obtaining and
maintaining the metadata files used by applications that perform
those tasks.

dat-curator is independently developed and does not require a paid
DAT subscription service.

> **Project status:** Active development · **Current version:** v0.9.0 · **Python:** 3.10+
>
> This is a personal project under active development. Configuration formats and source-specific workflows may evolve.

## What it does

- **One interface for seven DAT sources.** Select sources, categories and individual DAT entries through a collapsible GUI selection tree.
- **Keeps configuration readable.** Source YAML files retain their `download` and `skip` sections; GUI selections can be saved or discarded.
- **Checks before deploying.** First-run and upstream-change review gates help prevent unfamiliar material from being silently processed.
- **Archives source versions.** Downloads are retained in source-specific folders, with configurable archive pruning.
- **Prepares DAT collections for downstream use.** Selected DATs are deployed into configurable source folders, with supported ancillary files placed in a separate destination where required.
- **Reports what happened.** The CLI and GUI share source processing, logs and persisted run outcomes.

## Supported sources

| Source | Acquisition and selection | Additional support |
| --- | --- | --- |
| [Redump](https://redump.info/) | Disc preservation DATs and BIOS DATs; selectable Systems and BIOS entries | Independent Extras DAT entries for Audio CD, Xbox and Xbox 360; optional CUE and SBI ZIP downloads |
| [No-Intro](https://datomatic.no-intro.org/) | Manually obtained Love Pack integration, with platform and nested-category selection | Optional DAT-o-MATIC supplemental DAT checking and explicit Terms acceptance |
| [MAME — Pleasuredome](https://pleasuredome.github.io/pleasuredome/mame/index.html) | Automated ROM, CHD, Software List, BIOS/device, rollback and EXTRAs DAT workflows | Optional Update sets and version stripping for non-update folder names |
| [MAME Reference Sets](https://pleasuredome.github.io/pleasuredome/mame/mame-reference-sets/index.html) | Independent Pleasuredome reference ROM and CHD collections | Source-specific selection and deployment |
| [HBMAME](https://pleasuredome.github.io/pleasuredome/nonmame/hbmame/index.html) | Pleasuredome DATs for homebrew and modified arcade content | Inventory and review-gated workflows |
| [NonMAME](https://pleasuredome.github.io/pleasuredome/nonmame/index.html) | Pleasuredome collections for emulators outside the main MAME set | Includes collections such as Demul, FinalBurn Neo, PinMAME, Raine, Future Pinball and Visual Pinball |
| [TeknoParrot](https://github.com/Eggmansworld/TeknoParrot/releases) | Eggmansworld GitHub release ZIPs; selection of **TeknoParrot Collection** and **TeknoParrot Supplementary** | Recognises numbered release revisions; copies supported TXT files and recognised extras to `ToSort` |

Source offerings are determined by their respective upstream maintainers. A source's available platforms and archives may change over time; dat-curator does not assume that all sources publish or package DATs in the same way.

### Redump companion archives

Redump has two independent GUI preferences:

- **Download available CUE archives** — enabled by default.
- **Download available SBI archives** — disabled by default.

When enabled, a companion ZIP is downloaded **only when its selected System's main DAT is newly obtained or updated**. Companion ZIPs are archived alongside that DAT version and copied to `ToSort` **without extraction**. Enabling an option does not retroactively download companions for unchanged DATs.

Redump also treats the Audio CD, Microsoft Xbox and Microsoft Xbox 360 **Extras DATs** as independently selectable entries rather than compulsory additions to their parent systems.

### No-Intro acquisition

No-Intro's standard Love Pack is obtained manually and imported into dat-curator's archive workflow. Optional supplemental DAT checking uses DAT-o-MATIC and may require the user to review and explicitly accept its Terms and Conditions. The application does not silently accept Terms on the user's behalf.

### TeknoParrot releases

TeknoParrot's collection ZIP currently contains two selectable top-level DAT folders: **TeknoParrot Collection** and **TeknoParrot Supplementary**. The source recognises both date-only release names and names with numbered revisions (for example, `RomVault.Rev.1.zip`). Archives distinguish revisions in their version folder names, and retention ordering treats revision numbers numerically.

## Installation

Clone the repository and install the Python dependencies:

```bash
git clone https://github.com/AmigaGuide/dat-curator.git
cd dat-curator
python -m pip install -r requirements.txt
```

Requires **Python 3.10 or newer** and the dependencies in `requirements.txt` (`PyYAML` and `CustomTkinter`). Development and testing are primarily carried out on Windows; behaviour on other operating systems has not been established here.

Run commands from the **repository root**, because dat-curator uses the current working directory for its local `config/`, `data/` and `logs/` folders.

### Start the GUI

```bash
python -m dat_curator gui
```

On first launch, the program creates a local `config/config.yaml` from the bundled template if it does not already exist. **Review your paths and safety settings before enabling or running sources.**

## Graphical interface

The CustomTkinter GUI provides:

- A list of supported sources, with **Ready**, **Disabled**, **Review required** and other workflow statuses.
- Source summaries including last-run outcome, selected group and entry counts, and suggested next actions.
- Collapsible source information and guidance.
- A hierarchical selection tree with individual and category-level checkboxes, including partially selected categories.
- **Save source changes** and **Discard source changes** actions. Unsaved selection changes disable **Run source** until resolved.
- Source-specific preferences, including MAME folder naming, No-Intro supplemental checking, and Redump CUE/SBI downloads.
- Review and failure guidance when a source needs attention.
- A timestamped, real-time activity log and progress messages while sources run.

The selection tree combines the YAML's `download` and `skip` entries into one view. Checked items are selected for processing; unchecked items are skipped. Nested entries are sorted alphabetically while top-level category ordering is preserved.

Some source-specific preferences are saved **immediately** when changed, independently of the selection-tree Save/Discard workflow.

## Configuration

Main application settings are stored in:

```text
config/config.yaml
```

This file holds DAT deployment paths, source enablement, archive retention and deployment safety options. It is initially copied from `dat_curator/templates/config.example.yaml`.

Source selections and source-specific settings are stored in:

```text
config/sources/
```

For example:

```text
config/sources/redump.yaml
config/sources/nointro.yaml
config/sources/mame.yaml
config/sources/mameref.yaml
config/sources/hbmame.yaml
config/sources/nonmame.yaml
config/sources/teknoparrot.yaml
```

Each source YAML keeps separate **`download`** and **`skip`** sections. They can be edited by hand or, for selections supported by the GUI, through the source selection tree. Do not rename structural YAML keys merely to change how categories appear in the GUI.

### Important settings

| Setting | Purpose |
| --- | --- |
| `romvault.datroot_parent` | Parent folder for deployed DAT collections |
| `romvault.tosort` | Destination for supported ancillary files, such as Redump CUE and SBI archives |
| `sources.<source>.enabled` | Enables or disables each supported source |
| `archive.keep_versions` | Number of archive versions to retain (`-1` retains all; `0` is invalid) |
| `safety.allow_datroot_cleanup` | Permits cleanup of managed source deployment folders before replacement |

The `romvault` configuration section reflects dat-curator's original
deployment workflow. These keys are retained for compatibility and
do not restrict the intended use of acquired DAT files to RomVault.

The current deployment layout has been developed and tested primarily
with RomVault. Users of other ROM management applications may need to
configure their destination folders or adapt the resulting directory
structure to their preferred software.

**Safety warning:** When `safety.allow_datroot_cleanup: true`,
dat-curator can remove existing files and subfolders inside the
configured managed DAT deployment folders.

Configure deployment paths carefully. Do not point managed folders
at locations containing unrelated files or data you wish to retain.

The default setting is `false`.

## First runs and review gates

Many sources create their initial source configuration from a detected inventory and require review before deployment. Later upstream changes can also trigger a review gate.

A gate is typically represented by a file such as:

```text
config/sources/redump_changes.yaml
```

The safe workflow is:

1. Run or initialise the source and inspect the reported inventory or changes.
2. Review the source's YAML selections and any unknown, added or removed offerings.
3. Save the desired configuration, using the GUI where supported.
4. Complete the review using the applicable GUI action or the source-specific instructions for its `*_changes.yaml` file.
5. Run the source again once the gate is cleared.

**Do not simply delete a review file to bypass an unfamiliar upstream change.** New file types or changed packaging may require changes to dat-curator before acquisition or deployment is safe.

No-Intro's DAT-o-MATIC Terms review is distinct from ordinary inventory changes and requires explicit user acceptance.

## Command-line interface

The CLI uses the same underlying source workflows as the GUI.

```bash
# Inspect source statuses
python -m dat_curator status

# Run a single source
python -m dat_curator redump
python -m dat_curator nointro
python -m dat_curator mame
python -m dat_curator mameref
python -m dat_curator hbmame
python -m dat_curator nonmame
python -m dat_curator teknoparrot

# Explicit No-Intro Terms workflow
python -m dat_curator nointro-terms

# Run all supported sources (disabled sources are skipped)
python -m dat_curator all

# Launch the GUI
python -m dat_curator gui

# Show command help
python -m dat_curator --help
```

For initial setup, configure and review **one source at a time** before using `all`.

The `deploy` CLI command is reserved for a future local-only deployment workflow and is **not implemented**.

## Archives and deployment

Downloaded or imported source content is kept beneath:

```text
data/archive/
```

Archives are arranged according to each source's release and dataset structure. Examples include:

```text
data/archive/redump/<system>/<version>/
data/archive/teknoparrot/2026-11-20_Rev.1/
data/archive/mame/<version>/
```

Archive version retention is controlled by `archive.keep_versions`. Pruning rules vary where a source requires special version or release handling.

Deployed DATs are organised beneath the configured destination
parent folder, using the source folder names defined in
`config/config.yaml`.

Supported ancillary files are placed in the configured `ToSort`
destination where applicable. The current folder conventions
originate from dat-curator's RomVault-oriented deployment workflow.

**DAT acquisition and deployment are separate from ROM auditing.**
Scanning, verifying, rebuilding and managing ROM collections remain
the responsibility of dedicated ROM management applications.

## Logs, state and troubleshooting

The program records persistent source results and maintains local working data, including:

```text
logs/          Activity logs
data/cache/    Cached source information and supporting state
data/state/    Inventories and source run results
data/archive/  Archived DAT releases and related downloads
```

If something does not run as expected:

- Check the GUI's **Status** and **Next action** information, then inspect the Activity log.
- Run `python -m dat_curator status` for an overview of source states.
- Check for an outstanding `config/sources/*_changes.yaml` review gate.
- Confirm that the source is enabled and that its `download` selections are saved.
- Verify the configured DAT deployment paths and available disk space.
- Inspect the source's latest log before retrying downloads or deployment.

Source run outcomes distinguish successful completion, review requirements, disabled sources and several failure categories, including network, archive, metadata, configuration and deployment errors.

## Scope and development

The project focuses on DAT acquisition, curation, archiving and
deployment preparation rather than ROM scanning, verification
or rebuilding.

Its priorities are safe defaults, predictable upstream-change
handling, manageable archive history, clear configuration and
consistency between CLI and GUI operation.

Although the initial deployment workflow was designed around
RomVault, dat-curator is intended to remain independent of any
particular ROM management application.

Potential future improvements include richer source guidance, more comprehensive review workflows, additional preservation sources and further reporting. These are areas of interest, not promised features.

### Development assistance

Portions of dat-curator have been developed with assistance from generative AI tools, including ChatGPT by OpenAI. Code, configuration and documentation are reviewed, tested and adapted by the project author.

### Project independence

This is an independent project and is not affiliated with Redump, No-Intro, Pleasuredome, MAME, HBMAME, TeknoParrot, RomVault or DatVault. All project names and trademarks belong to their respective owners.

## Licence

See [LICENSE](LICENSE).
