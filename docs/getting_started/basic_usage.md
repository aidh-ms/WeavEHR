# Basic Usage

This walkthrough extracts MIMIC-IV into MEDS format and harmonises it into clinical concepts. It assumes you have [installed WeavEHR](installation.md), cloned the repository (for the bundled configs in `configs/`), and downloaded MIMIC-IV 3.1 from PhysioNet.

A complete, runnable version of this walkthrough is in [`example/pipeline.ipynb`](https://github.com/aidh-ms/WeavEHR/blob/main/example/pipeline.ipynb).

## 1. Configure the extraction step

Create `config/extraction.yml` in your working directory. It tells WeavEHR which table configurations to load and where your raw data lives:

```yaml
name: Extraction
version: 1.0.0

config:
  data:
    - name: mimic-iv
      version: "3.1"
      path: /path/to/physionet.org/files/mimiciv/3.1
```

Each `config.data` entry selects a dataset version and its raw input directory. WeavEHR loads its bundled table definitions automatically.

## 2. Configure the concept step

Create `config/concept.yml`:

```yaml
name: Concept
version: 1.0.0

config:
  extraction_step: Extraction
  mapping_configs:
    - name: mimic-iv
      version: "3.1"
```

`extraction_step` names the input step. Each entry in `mapping_configs` selects the release to harmonise using its registered mappings.

## 3. Run the pipeline

```python
from pathlib import Path

from weavehr import WeavEHRProject, ExtractionStep, ConceptStep

config_path = Path.cwd() / "config"
project_path = Path.cwd() / "output" / "project"

with WeavEHRProject(project_path) as project:
    extraction_step = ExtractionStep.load(project, config_path / "extraction.yml")
    extraction_step.run()

    concept_step = ConceptStep.load(project, config_path / "concept.yml")
    concept_step.run()
```

The `weavehr` command does steps 1–3 in one go, for one or more releases with all their concepts:

```bash
weavehr build output/project mimic-iv/3.1=/path/to/physionet.org/files/mimiciv/3.1 eicu-crd/2.0=/path/to/eicu-crd/2.0
```

Each release is given as `<name>/<version>=<raw files>`. The command names the steps Extraction and Concept as
above, skips completed releases unless given `--overwrite`, and takes
`--config-root` for your own [configuration root](../user_guide/pipeline.md#loading-configurations).

Extraction and concepts skip completed releases by default. Adding a release processes just that release. To rebuild one, select it in the step YAML and set `overwrite: true`.

To see what is happening during a run, enable logging:

```python
from weavehr.logging import configure_logging

configure_logging(level="INFO")  # or "DEBUG"
```

## 4. Explore the output

For MIMIC-IV 3.1, the results are in `datasets/mimic-iv/3.1/extraction/` and `datasets/mimic-iv/3.1/concept/`. Each directory contains its Parquet data, metadata and saved configuration.

All data files share the MEDS event schema — `subject_id`, `time`, `code`, `numeric_value`, `text_value` — plus any extension columns the configs define (e.g. `hadm_id`, `stay_id`). Query one release with `scan_events()`:

```python
from weavehr import scan_events

heart_rate = scan_events(project_path, "heart_rate.1.0.0", dataset="mimic-iv/3.1").collect()
```

`metadata/codes.parquet` lists every distinct code in a dataset — useful for discovering what was extracted and for building concept mappings of your own.

## Next steps

- [The pipeline in depth](../user_guide/pipeline.md) — projects, steps, registries, and the output layout
- [Extraction configuration](../user_guide/extraction.md) — add or adapt source tables and events
- [Concept configuration](../user_guide/concepts.md) — define and map clinical concepts
- [Expression language](../user_guide/expressions.md) — the callback expressions used throughout the configs
