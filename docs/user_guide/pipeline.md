# Projects and the pipeline

WeavEHR organises all processing as a sequence of **steps** that run inside a **project**. This page explains both, and the conventions they share.

## The project

`WeavEHRProject` stores extraction and concept results by source release. A project can hold several releases of the same dataset:

```
<project>/
├── datasets/<dataset>/<version>/<step>/             # completed release outputs and their config snapshots
├── workspace/datasets/<dataset>/<version>/<step>/   # release working files
├── workspace/exports/<sharding step>/               # export working files
└── exports/<sharding step>/                         # selected releases combined into MEDS shards
```

```python
from pathlib import Path
from weavehr import WeavEHRProject

with WeavEHRProject(Path("output/project")) as project:
    data:
    - {name: mimic-iv, version: "3.1", path: /data/mimic/3.1}
```

Opening an existing project reuses its data by default. Passing `overwrite=True` to
`WeavEHRProject` removes and recreates the entire directory, including its locks.
Use this option only when all jobs using the project have stopped.

## Steps

A step is loaded from a YAML file and executed with `run()`:

```python
from weavehr import ExtractionStep

step = ExtractionStep.load(project, Path("config/extraction.yml"))
step.run()
```

Extraction and optional harmonisation produce the inputs to the export phase.

| Step | Input | Output |
| --- | --- | --- |
| `ExtractionStep` | Raw source tables (CSV, CSV.GZ or Parquet) | Dataset-level MEDS events |
| `ConceptStep` | An extraction step's output | Harmonised, dataset-agnostic concept events |
| Export with `ShardingStep` | A concept or extraction step's output | Subject-oriented MEDS shards on disk |
| Export with `scan_events()` | Selected concepts and/or extracted events for a cohort | An interactive Polars query |

See the [export guide](export.md) for both options. An interactive query reads the completed project directly.

### Adding, retrying and rebuilding releases

Dataset names in step YAMLs and selectors are case-insensitive and use lowercase on disk.
Use the release's version spelling in paths and selectors. Extraction processes each release in `config.data`. Concepts
process each release in `config.mapping_configs`, using its completed extraction. Both steps write data, a config
snapshot (`configs/`), MEDS metadata and a `.complete` marker under that release's step
directory. The concept definitions remain shared in the configuration registry. `configs/step.yml` records the step configuration for that output.

For example, after processing MIMIC-IV 3.1 and eICU, add MIMIC-IV 2.2 to both YAMLs and
rerun the pipeline. With the default `overwrite: false`, only 2.2 runs. If it fails,
rerunning clears its partial output and retries it. A completed release keeps its data
and the snapshot that describes it. Successful extraction and concept runs remove empty
workspace directories. Reusing an existing output also removes any empty workspace
directories left by an earlier run, without rebuilding the output.

To rebuild one release, set `overwrite: true` on its entry in `config.data` or
`config.mapping_configs`. Keep the full release list in the YAML. Each entry inherits
the step's `overwrite` setting unless it sets its own `true` or `false`.

```yaml
config:
  data:
    - {name: mimic-iv, version: "3.1", path: /data/mimic/3.1}
    - {name: mimic-iv, version: "2.2", path: /data/mimic/2.2, overwrite: true}
```

A change to an output's step settings, such as its extension columns, triggers a rebuild
on the next run. Changes to raw files or to registered table and concept definitions
still require `overwrite: true`.
Re-extracting a release invalidates its dependent concept output. Run the concept step
again before reading those concepts. For a pooled output, rerun the sharding step
after rebuilding its inputs.

Persistence also tracks completion per release. Its selected raw columns stay in
`workspace/datasets/<dataset>/<version>/persistence/`. A sharding export writes its config snapshot,
completion marker, data and vocabulary together under `exports/<step>/`.

### Running jobs on a cluster

Separate jobs can build different releases concurrently. Work on the same release waits,
as does an export using a release being rebuilt. Jobs log lock contention at `INFO`.
The default maximum wait for a lock is one hour. Set `lock_timeout` in seconds when
opening the project, for example `WeavEHRProject(path, lock_timeout=7200)`.

On Lustre, every client writing to the same project must mount the filesystem with
cluster-wide `flock` support. The `localflock` setting coordinates jobs on one node
only, and `noflock` disables these locks. Confirm the mount settings with your cluster
administrator before scheduling writers across nodes. [Lustre Operations Manual, “Client Mount Options”](https://doc.lustre.org/lustre_manual.pdf)

### Existing projects and direct Parquet readers

Projects created with the old `datasets/<step>/` layout used a single completion marker
and vocabulary for all releases. Rerun extraction and concepts from the original inputs
to produce release-scoped outputs. In Python, pass `dataset="mimic-iv/3.1"` (or the target
release) to [`scan_events()`](export.md). Step `run()` methods now return `None`. Direct
Parquet readers can open the completed step for their release:

```python
step = project.completed_dataset("extraction", "mimic-iv", "3.1")
vocabulary = step.metadata_path / "codes.parquet"
event = step.data_path / "patients" / "MEDS_DEATH.parquet"
concepts = project.completed_dataset("concept", "mimic-iv", "3.1")
heart_rate = concepts.data_path / "heart_rate" / "1.0.0.parquet"
```

Adapters that discover data via the old directory tree also need updating. For example,
the [YAIB-cohorts reader](https://github.com/TobiasVeronaLaser/YAIB-cohorts/blob/661be802df7a4a2c21899bf28749403cc7f68e8e/Python/src/weavehr.py#L55)
globbed all versions of a dataset for each ICU event or concept. Pass the cohort's release
to `scan_events()` when loading those streams. The [Clin-JEPA adapter](https://github.com/rockenschaub-lab/Clin-JEPA/blob/8d863a4fcd0eae649250b48c5593d095630ae6a1/clin_jepa/data/helpers/weavehr.py#L39)
checked a project-wide marker before building file paths. Use `completed_dataset()` for each
required step and select a release in adapter tests and demo comparisons as well.

### Common step configuration

All step YAML files share this structure. Release outputs default `dataset_name` and
`dataset_version` to the source name and version. Values set in `dataset.metadata`
take precedence in the MEDS metadata. Paths and release selectors still identify the source.

```yaml
name: Extraction          # step name; lowercased, it names the output directories
version: 1.0.0
overwrite: false          # true: re-run even if a completed run exists

dataset:                  # optional metadata written to the output dataset.json
  metadata:
    site: my-site

config:                   # step-specific settings, see the respective guide
  data:
    - {name: mimic-iv, version: "3.1", path: /data/mimic/3.1}
```

## Configuration identifiers

Every configuration object (table, concept, …) has a `name` and a `version` and derives a stable, hierarchical identifier from them:

```
WeavEHR.config.<type>.<...>.<name|version>
```

For example, the bundled MIMIC-IV labevents table config is `WeavEHR.config.table.mimic-iv.3.1.labevents`, and the heart rate concept is `WeavEHR.config.concept.heart_rate.1.0.0`. These identifiers are what you list in `includes`/`excludes`, and they determine the file layout when configs are snapshotted into the project. A deterministic UUID is derived from each identifier as well.

For dataset-bound configs the name, dataset, and version are inferred from the file's location (`configs/datasets/<dataset>/<version>/tables/<name>.yml`), so the YAML files themselves stay minimal.

## Loading configurations

Importing `weavehr` does not load any configuration. The dataset and concept configurations bundled in `configs/` are loaded into the global registries (`dataset_config_registry`, `concept_config_registry`) when the first step is created, once per process. To load custom configurations as well, call `load_configs` once at startup, before creating a step:

```python
from pathlib import Path

from weavehr import load_configs

load_configs(
    load_bundled=True,  # also load the bundled configs (default)
    custom_config_path=Path("my_configs"),  # or a list of paths; same layout as configs/
    dataset_filter=["my-icu", "mimic-iv"],  # optional: only load these datasets' tables and mappings
)
```

- Custom roots take precedence over the bundled configs, and earlier roots over later ones. A concept defined in several roots is taken from the first.
- A dataset version directory in a custom root (`my_configs/datasets/mimic-iv/3.1/`) replaces the same version of the bundled configs entirely. To change only some files, add an `extends.yml` that references the same dataset and version (`dataset: mimic-iv`, `version: "3.1"`): the base is then taken from the next root that has it, and the custom directory only needs the files it changes ([versioning](versioning.md) describes how files merge). This works with `load_bundled=False` too.
- Mappings in a custom root attach to concepts of any root, e.g. a `my_configs/datasets/my-icu/1.0/mappings/heart_rate.yml` adds `my-icu` to the bundled `heart_rate` concept.
- `dataset_filter` lists dataset names; every other dataset is skipped in all roots. All concepts are still loaded.
- Configurations are loaded once per process: later `load_configs` calls log a warning, ignore their arguments and return `True`, and steps no longer load the bundled configs. `load_bundled=False` without a `custom_config_path` raises a `ValueError`.
- The sharding step's subject-group check finds `extends.yml` chains in the custom roots loaded here, so they need not be repeated in its `config_roots`.

Set the environment variable `WEAVEHR_AUTO_LOAD_CONFIGS=0` (also `false`, `no`, `off`) to disable loading on step creation entirely, e.g. in tests or when you register every config yourself. An explicit `load_configs()` call ignores it.

## The MEDS output

Each completed extraction or concept output in `datasets/<dataset>/<version>/<step>/`, and each sharding output in `exports/<step>/`, is a self-contained [MEDS](https://github.com/Medical-Event-Data-Standard/meds) dataset:

- `data/**/*.parquet` — event streams with the columns `subject_id` (int64), `time` (datetime, microseconds), `code` (string), `numeric_value` (float32), `text_value` (string), plus any configured extension columns (e.g. `hadm_id`, `stay_id`, `available_time`).
- `metadata/dataset.json` — dataset metadata, validated against the MEDS schema, including the WeavEHR ETL version and creation timestamp.
- `metadata/codes.parquet` — every distinct code in the dataset. Browse this file to discover what was extracted; it is also the natural starting point for writing [concept mappings](concepts.md).

## Logging

WeavEHR uses standard Python logging under the `weavehr` logger. Like any library, it only attaches a `logging.NullHandler` and leaves output to your application: records propagate to the root logger, so `logging.basicConfig(level=logging.INFO)` or pytest's `caplog` work as usual. For a quick console setup, WeavEHR provides a helper:

```python
from weavehr.logging import configure_logging, set_log_level

configure_logging(level="INFO")  # console logging to stdout (stops propagation to the root logger)
set_log_level("DEBUG")  # change verbosity later
```

For each dataset, `INFO` reports how many tables were selected for extraction, how many source
files were selected for persistence, and how many concepts are mapped or unmapped. Mapping counts describe configuration
coverage. Individual unmapped concept names appear at `DEBUG`. A missing source file produces a warning.
A release or table filter that selects no table configurations raises an error.

Each completed step reports its elapsed time and output directory. A reused step reports
its existing output. Set `overwrite: true` in the step configuration to rerun it.
Use `DEBUG` for individual tables, joins, events, and file writes.

Install `weavehr[progress]` for a live row at `INFO` in interactive terminals. It shows elapsed
time, the current item, and the number of sources, tables, or mapped concepts processed.
Sharding shows its current phase. The row clears on success, failure, or interruption.

Without Rich, in notebooks or batch jobs, with redirected output, or with application-managed
logging, long steps log their current status once per minute at `INFO` by default. To log every five minutes, call
`configure_logging(progress_interval=300)`. The terminal row refreshes independently. Short steps keep their
usual summaries. Progress runs only at `INFO`. Use `configure_logging(live_progress=False)` to disable both forms
of progress. Applications managing their own logging can silence periodic updates with
`logging.getLogger("weavehr.progress").setLevel(logging.WARNING)`.

While the row is active, writes to a terminal stderr appear above it, including when stderr points
to a second terminal. Writes to a file or pipe keep their destination. Earlier handlers such as those from
`logging.basicConfig()` and native
file-descriptor writes can overwrite the row. If this happens, disable live progress or redirect those writes.
