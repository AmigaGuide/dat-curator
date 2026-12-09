# dat-curator

**Free, independent DAT acquisition, curation and archive management.**

dat-curator is a Python application for collecting, organising, archiving
and deploying DAT files from game preservation projects and other freely
accessible sources. It brings several different DAT sources into a single
workflow.

Choose the collections you want, keep a versioned archive of their DATs
and deploy them into a directory structure suitable for a ROM manager.

**The graphical interface is the recommended way to use dat-curator.**
An experimental command-line interface (CLI) is also available for experienced
DAT collectors who prefer terminal commands and editing YAML configuration.
Some operations, such as manually obtaining a No-Intro Love Pack, require
a web browser regardless of the interface used.

DAT files can be used with compatible ROM management applications, including
[RomVault](https://www.romvault.com/),
[clrmamepro](https://mamedev.emulab.it/clrmamepro/) and
[RomCenter](https://www.romcenter.com/), subject to the DAT formats and
directory structures supported by those applications.

**dat-curator is not a ROM manager.** It does not provide ROMs or CHDs, nor
does it scan, verify, rebuild or modify ROM collections. It maintains the
metadata used by applications that perform those tasks.

> **Current version:** v1.0.0 · **Python:** 3.10 or newer
>
> Developed and tested primarily on Windows. Familiarity with DAT collections
> and your chosen ROM manager is recommended.

![dat-curator welcome screen in light mode](docs/screenshots/gui-overview.png)

*The welcome screen in light mode, listing the seven currently supported sources.*

## What it does

- Discover and select DAT collections from multiple sources in one GUI.
- Check for new releases and review changes to upstream inventories.
- Download supported archives or import manually obtained DAT packs.
- Keep configurable versioned archive history.
- Deploy selected DATs into automatically created source-specific folders.
- Protect existing unowned content and use recoverable, ownership-aware deployments.
- Deliver supported ancillary files to a separate ToSort destination.
- Display DAT-declared file counts and sizes, release information and statistics provenance.
- Report activity, progress, review requirements and results.

## The seven currently supported DAT sources

| Source | Collections and selection | Additional support |
| --- | --- | --- |
| [Redump](https://redump.info/) | Optical disc preservation DATs, independent Extras DATs and BIOS DATs | Optional CUE and SBI ZIP downloads |
| [No-Intro](https://datomatic.no-intro.org/) | Manually imported Love Packs; platform and category selection | Optional supplemental DATs through DAT-o-MATIC |
| [MAME](https://pleasuredome.github.io/pleasuredome/mame/index.html) | Pleasuredome ROM, CHD, Software List, BIOS/device, rollback, update and EXTRAs DAT collections | Individual Update set and EXTRAs selections; folder naming preference |
| [MAME Reference Sets](https://pleasuredome.github.io/pleasuredome/mame/mame-reference-sets/index.html) | Historical Pleasuredome ROM, CHD and sample DAT collections | Independent selection and deployment |
| [HBMAME](https://pleasuredome.github.io/pleasuredome/nonmame/hbmame/index.html) | Pleasuredome homebrew and modified arcade DAT collections | Version-aware folder naming, rollback and Update sets |
| [NonMAME](https://pleasuredome.github.io/pleasuredome/nonmame/index.html) | Pleasuredome DATs for other emulators and collections | Demul, FinalBurn Neo, Fruit Machines, Kawaks, Pinball, PinMAME and Raine |
| [TeknoParrot](https://github.com/Eggmansworld/TeknoParrot/releases) | Eggman's release ZIPs containing the main and supplementary DAT collections | Date and revision-aware releases; supported ancillary file handoffs |

Available collections and packaging are determined by upstream maintainers.
Additional DAT sources may be supported in future.

## Installation

Install Python 3.10 or newer. Choose one of the following ways to obtain
dat-curator:

### Option 1: Download a ZIP (no Git required)

Visit the [Releases page](https://github.com/AmigaGuide/dat-curator/releases),
choose a release and download its **Source code (zip)** archive. Extract
the entire archive to a folder of your choice and open a terminal in
the extracted folder containing `requirements.txt`.

### Option 2: Clone using Git

With Git installed, run:

```bash
git clone https://github.com/AmigaGuide/dat-curator.git
cd dat-curator
```

### Install the Python dependencies

From the dat-curator folder, run:

```bash
python -m pip install -r requirements.txt
```

The dependencies are PyYAML and CustomTkinter. Use the same Python
installation for installing the dependencies and running the application.
On Windows, if you have several Python versions installed, you can use
the Python launcher (for example, `py -3.14` in place of `python`).

Run dat-curator commands from the repository root. The application uses the
current working directory for its configuration, archives, state and logs.

For updates, Git users can pull the latest changes; ZIP users can obtain
a new release archive. Back up the existing installation and preserve
its configuration, archives and runtime state when updating. Follow any
release-specific upgrade instructions.

## Getting started with the GUI

```bash
python -m dat_curator gui
```

### 1. Configure your destinations

On first launch, the GUI requires valid Settings before sources can be used.
Choose two existing directories:

- **DatRoot parent:** the parent of the source-specific folders where DATs
  will be deployed.
- **ToSort:** a separate destination for supported ancillary files, such as
  Redump CUE/SBI archives or TeknoParrot documentation.

dat-curator creates the source-specific subfolders it needs. Empty
source-specific folders within DatRoot are strongly recommended for a new
installation. Existing DATs not owned by dat-curator are protected, but
may remain alongside new DAT versions or cause filename conflicts.

You can also configure archive retention, whether obsolete owned DATs may
be removed, and the display units for collection sizes. Review these
settings and save them before enabling sources.

![dat-curator Settings showing deployment destinations and archive retention](docs/screenshots/gui-settings.png)

*Example deployment destinations and archive retention settings, shown in dark mode.*

### 2. Enable a source and review its initial configuration

All sources are disabled by default. Select a source, enable it, then use
**Run source** to initialise it.

MAME and HBMAME first ask you to choose a folder naming policy. After that
review, run the source again to discover collections. MAME also inspects
its EXTRAs DAT ZIP to identify selectable contents before deployment.

For No-Intro, obtain a Love Pack first (see [No-Intro Love Packs](#no-intro-love-packs)).
Other source-specific instructions are available in the GUI.

### 3. Select your collections and run the source

Expand the categories in the selection tree and check the DATs you want.
Category checkboxes allow you to select a whole group; partially selected
groups are identified separately.

Use **Save source changes** or **Discard source changes** to resolve pending
selection edits. Complete any outstanding review using the GUI guidance.
For an initial collection review, saving a non-empty selection can complete
the review automatically. **Mark review complete** confirms an already
saved or intentionally empty selection where appropriate.

Run the source again to acquire and deploy the selected DATs. Completing a
review or saving selections does not itself start a deployment.

Some source preferences are saved immediately when changed, separately
from the selection-tree Save/Discard actions.

![Expanded MAME selection tree with declared file counts and sizes](docs/screenshots/gui-selection.png)

*MAME collection selection and DAT statistics in dark mode. Existing selection labels may retain their original version, while the statistics show the acquired release.*

### 4. Check for updates

Run individual sources when you want to check for updates, or use
**Run all** once your enabled sources are ready. Batch processing runs
sources sequentially, skips disabled sources and stops if an enabled
source fails or requires review. Previously completed sources are not undone.

Follow the source's **Status**, **Next action** and Activity log. An
unchanged deployment does not need a new transaction or repeated delivery
of previously handed-off ancillary files.

## Source-specific notes

### No-Intro Love Packs

DAT-o-MATIC's standard Love Pack must be requested and downloaded manually.

1. Open the [DAT-o-MATIC Daily downloads page](https://datomatic.no-intro.org/index.php?page=download&s=64&op=daily).
2. Select **DAT** as the type. Choose the set categories you want, and include
   **Standard** DATs. **Numbered archives** and **Aftermarket** are optional.
3. Click **Request**, wait for the archive to be generated, then click
   **Download**.
4. Place the downloaded ZIP, without extracting or renaming it, in
   `data/incoming/nointro/` within your dat-curator installation.
5. Run No-Intro to import the pack, discover its contents and review any changes.

![DAT-o-MATIC Daily page showing DAT Love Pack options and the Request button](docs/screenshots/nointro-love-pack.png)

*Example Standard DAT Love Pack selection. Choose the categories and optional inclusions appropriate to your collection.*

The application has been tested with the DAT Love Pack using all six set
categories (No-Intro, Source Code, Unofficial, Non-Redump, Non-Game and
Redump Custom) and all three Include options (Standard, Numbered archives
and Aftermarket), including the 5 and 7 December 2026 packs. These dates
are test examples, not required versions. The numbered variants are separate selections from
standard DATs; a changed numbered suffix can currently trigger an
inventory review.

For routine No-Intro Love Pack updates, download a fresh pack and place
it in the incoming folder before running No-Intro. dat-curator does not
automatically obtain newer Love Packs.

Imported packs are archived. If no new pack is supplied, dat-curator uses
the latest archived pack when applying changed selections, checking
supplemental DATs (if enabled), or processing No-Intro as part of **Run all**.

Optional **Check for supplemental DATs** discovers other available
DAT-o-MATIC offerings not already included in the Love Pack, such as the
discontinued Nokia N-Gage DAT. It is disabled by default. When DAT-o-MATIC
requires Terms and Conditions acceptance, review the current Terms and
explicitly accept them using the provided controls. dat-curator will not
silently accept Terms on your behalf.

### Redump

- **Download CUE archives:** enabled by default.
- **Download SBI archives:** disabled by default.

Companion archives are associated with their selected System DAT version
and delivered to ToSort without extraction. Enabling a companion option
does not retroactively download it for a DAT that is already unchanged.
Extras DATs, such as Audio CD Extras, are independent selections.

### MAME and HBMAME

Both sources offer a preference to strip release versions from non-update
destination folder names. Update sets retain their version ranges.
MAME Update set families and the DAT collections inside the MAME EXTRAs
ZIP are individually selectable.

### TeknoParrot

The main and supplementary DAT collections can be selected independently.
Date-based release archives and numbered release revisions are recognised;
supported readme, changelog and other ancillary files are delivered to ToSort.

## Deployment safety and archive retention

dat-curator records which DATs it has successfully deployed. Subsequent
deployments verify recorded ownership and file content before making changes.

- **Unowned files are not adopted, overwritten or removed**, even if an
  existing DAT has the same filename or content as a proposed file.
- Externally modified owned DATs are protected; conflicts can prevent deployment.
- Updates and removals use a verified, journalled deployment transaction.
- Removal of verified obsolete owned DATs requires explicit DatRoot cleanup
  permission. This includes approved updates that replace an old filename
  with a new one, and explicit deselections.
- Cleanup is disabled by default. If required removals are not permitted,
  the source's deployment stops rather than doing only part of the update.
  Downloaded archives are retained for a later attempt.
- Supported ToSort files are handed off without overwriting or removing
  existing content. Once delivered, they are the responsibility of your ROM
  manager or yourself; dat-curator does not manage or verify them afterwards.
  A recorded delivery is not repeated merely because the recipient moves,
  modifies or removes the file. New archive versions, changed outgoing
  content or a different ToSort destination can require a new delivery.
  If a new delivery encounters an occupied filename, dat-curator appends
  a numeric suffix, such as ` (1)` or ` (2)`, before the extension.

Existing user-maintained DATs may cause duplicates or conflicts; dat-curator
does not automatically migrate existing collections into its ownership.
Use dedicated destinations, inspect reported changes, and retain your
own backups of important data.

Archived downloads are kept separately beneath `data/archive/`. The default
retention is five versions, including the latest; `-1` keeps all versions.
Retention follows source-specific rules and is independent of DatRoot
cleanup permission.

## DAT statistics

The GUI displays statistics derived from declared DAT metadata, not from
scanning your own ROM files. File counts and sizes are not compressed
download sizes or an estimate of disk space required for your collection.

Statistics may be labelled as:

- **Bundled:** reference statistics distributed with dat-curator, available
  before acquisition where a matching collection exists.
- **Current snapshot:** statistics from the current owned DAT collection.
- **Last known:** previously obtained statistics retained when a collection
  is no longer current.

Where size information is unavailable, it is not assumed to be zero.
Some bundled CHD collections have an explicitly identified approximate
reference size from a corresponding dir2dat collection.

Local statistics are refreshed after successful deployment. Unchanged
DAT content can reuse cached statistics. Binary or decimal size units
can be selected in Settings.

## Configuration reference

Global settings are stored in `config/config.yaml`, created after successful
first-run setup. Source YAML files are generated as required under
`config/sources/`, with separate `download` and `skip` selections.

| Setting | Purpose | Initial default |
| --- | --- | --- |
| `romvault.datroot_parent` | DAT deployment parent directory | Unconfigured |
| `romvault.tosort` | Ancillary file destination | Unconfigured |
| `sources.<source>.enabled` | Enable a source | `false` |
| `archive.keep_versions` | Archive versions to keep; `-1` retains all, `0` invalid | `5` |
| `safety.allow_datroot_cleanup` | Permit verified obsolete owned DAT removal | `false` |
| `display.size_units` | Binary or decimal display units | `binary` |
| `sources.nointro.check_supplemental_dats` | Optional supplemental DAT checks | `false` |

Redump companion preferences are stored in `config/sources/redump.yaml`
after first-run discovery. The `romvault` configuration key reflects
dat-curator's original workflow; it does not restrict DAT usage to RomVault.

The GUI automatically restricts access to source controls if configuration
is missing or invalid, until the required settings are supplied.

## Command-line interface (experimental)

**For hardcore DAT collectors:** the CLI is intended for users comfortable with YAML,
terminal commands and reviewing source-specific instructions. It shares
the GUI's acquisition, deployment and safety engine, but some workflows
require manual steps or GUI assistance. It is not intended to replace
the GUI for every task.

### Setup and source processing

```bash
python -m dat_curator setup
python -m dat_curator status
```

Setup interactively configures global settings; it does not start sources.
Enable the desired sources in `config/config.yaml`, then initialise and
review one source at a time.

| Command | Purpose |
| --- | --- |
| `python -m dat_curator redump` | Run Redump |
| `python -m dat_curator nointro` | Run No-Intro |
| `python -m dat_curator mame` | Run MAME |
| `python -m dat_curator mameref` | Run MAME Reference Sets |
| `python -m dat_curator hbmame` | Run HBMAME |
| `python -m dat_curator nonmame` | Run NonMAME |
| `python -m dat_curator teknoparrot` | Run TeknoParrot |
| `python -m dat_curator all` | Sequentially run enabled, ready sources |
| `python -m dat_curator gui` | Launch the recommended GUI |
| `python -m dat_curator --help` | List available commands |
| `python -m dat_curator --version` | Show application version |

The `deploy` command is a placeholder for a possible future offline
deployment workflow using local archives only. It does not currently
perform any deployment.

### Review requirements

An `ACTION REQUIRED` message identifies a review or other action needed
before processing can continue.

For an **initial** review, edit the source YAML as directed, moving wanted
entries from `skip` to `download` and preserving the category structure.
Only remove the initial review file once all its documented requirements
have been satisfied.

For **later inventory changes** in No-Intro or Redump, use the applicable
interactive review command instead:

```bash
python -m dat_curator review nointro
python -m dat_curator review redump
```

Review the offered additions and retirements, choose new download
selections and explicitly confirm. These commands reconcile selections and
record retirement approval without starting deployment. Some unfamiliar
upstream changes may require manual investigation rather than automatic
reconciliation.

**Do not manually delete a later inventory review gate or edit pending
inventory files to bypass a review.** For other review types, follow the
specific guidance provided by dat-curator.

DAT-o-MATIC Terms acceptance is a separate explicit workflow:

```bash
python -m dat_curator nointro-terms
```

### Offline statistics and transaction recovery

#### Refresh local DAT statistics

Refresh statistics without contacting upstream sources, for all sources
or for an individual source:

```bash
python -m dat_curator statistics
python -m dat_curator statistics nointro
```

#### Inspect deployment recovery state

```bash
python -m dat_curator recovery
```

If a deployment is interrupted, dat-curator may block new source runs
until the outstanding transaction is resolved. Use **Inspect recovery**
in the GUI or the recovery inspection command to identify the affected
transaction and available actions.

Where inspection permits, the CLI provides `recovery resume <source> <transaction>`
and `recovery rollback <source> <transaction>` subcommands. These require
explicit confirmation and verify the transaction state before proceeding.
Do not remove transaction files or ownership records to unblock a run.

#### Preview reclaimable completed-transaction payloads

```bash
python -m dat_curator recovery prune
```

Completed transactions normally release temporary staging and backup
payloads while retaining historical journals. The optional
`recovery prune --apply` subcommand (with confirmation) can reclaim
verified terminal transaction payloads that remain.

## Logs, state and troubleshooting

Local working directories include:

| Directory | Contents |
| --- | --- |
| `config/` | Settings, source selections and outstanding review files |
| `data/incoming/nointro/` | Incoming Love Pack ZIPs |
| `data/archive/` | Archived releases and ancillary downloads |
| `data/cache/` | Cached upstream information |
| `data/state/` | Inventories, ownership manifests, statistics and transaction journals |
| `logs/` | Activity logs |

If a run stops, check the GUI's **Next action** and Activity log, or the
CLI status and actionable warnings. Confirm that the desired sources are
enabled, selections are saved, destinations exist and sufficient disk
space is available. Follow the reported instructions before retrying.

Keep configuration and state intact across application updates. If
reporting an issue, provide the relevant version, source, error messages
and steps to reproduce, with personal paths or other sensitive details
redacted as necessary.

## Scope and future development

dat-curator is a free, independently developed project focused on DAT
acquisition, curation and safe deployment. More DAT sources and
improvements to the GUI and CLI may be added over time.

### Development assistance

Portions of dat-curator have been developed with assistance from generative
AI tools, including ChatGPT by OpenAI. Code, configuration and documentation
are reviewed, tested and adapted by the project author.

### Project independence

dat-curator is independent and is not affiliated with Redump, No-Intro,
Pleasuredome, MAME, HBMAME, TeknoParrot, RomVault or DatVault. All project
names and trademarks belong to their respective owners.

## Licence

See [LICENSE](LICENSE).
