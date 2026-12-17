# Extract events without harmonising

Extraction writes timestamped MEDS events with source-specific codes. This
output is useful wherever an analysis or model should retain a dataset's
native vocabulary. EHR foundation models may use these events alone, selected
harmonised concepts, or a mix of both.

## Run extraction

Use an installed WeavEHR environment and the source files on disk. Check the
dataset name, version and data root as described in [Run a dataset](run-dataset.md).
Save `extraction.yml`, replacing the data path:

```yaml
name: Extraction
version: 1.0.0
config:
  data:
    - name: mimic-iv
      version: "3.1"
      path: /data/mimiciv/3.1
```

Save `extract.py` beside it and run it in the WeavEHR environment:

```python
from pathlib import Path
from weavehr import ExtractionStep, WeavEHRProject
from weavehr.logging import configure_logging

configure_logging(level="INFO")
config_dir = Path(__file__).resolve().parent
with WeavEHRProject(config_dir / "output") as project:
    ExtractionStep.load(project, config_dir / "extraction.yml").run()
```

Only table configurations are used; there is no concept step or mapping
configuration to supply. To limit the run to selected tables, see
[Select and override configs](configure.md).

## Files and codes

Files appear under the project at
`datasets/<dataset>/<version>/extraction/data/<table>/<EVENT>.parquet`.
Each file contains `subject_id`, `time`, `code`, `numeric_value` and
`text_value`, plus any configured extension columns. A subject's events may
span several files.

Codes retain source identifiers and units, for example
`CHART//220045//Heart Rate//bpm` in MIMIC-IV or `OBSERVATION//HR//bpm` in the
synthetic tutorial. The table configuration defines their components; the
dataset, version and table are recorded in the file path. Extraction performs
the configured joins, timestamp reconstruction and transformations, but does
not map these codes to a shared vocabulary such as `heart_rate//bpm`.

The extraction dataset also contains two metadata files:

| File below `datasets/<dataset>/<version>/extraction/` | Contents |
| --- | --- |
| `metadata/codes.parquet` | Distinct codes present in the output. The `description` and `parent_codes` columns are currently null. |
| `metadata/dataset.json` | Values supplied in the step's `dataset.metadata`, plus the WeavEHR and MEDS versions, ETL name and creation timestamp. |

## Group events by subject

Use `extraction_step` in the [sharding configuration](../user_guide/sharding.md)
to group native events without running harmonisation. For the
[synthetic tutorial](../getting_started/basic_usage.md), save this as `sharding.yml`.

```yaml
name: Native
version: 1.0.0
config:
  extraction_step: Extraction
  datasets: [tutorial/1.0]
  events: [tutorial/observations/OBSERVATION]
  subjects_per_shard: 1
```

```python
from pathlib import Path
from weavehr import ShardingStep, WeavEHRProject

with WeavEHRProject(Path("output/quickstart")) as project:
    ShardingStep.load(project, Path("sharding.yml")).run()
```

The two subjects produce two files under `output/quickstart/exports/native/data/`.
Each row retains its dataset and subject namespace. Increase `subjects_per_shard`
for larger studies.

## Combine native events and selected concepts

Running a concept step leaves the extraction output available. An event
stream can therefore use harmonised heart rates, for example, while retaining
native codes for other observations. Derived concepts such as clinical scores
can also be included. [Select concepts](configure.md#select-concepts) explains
how to restrict the concept step and retain the dependencies of derived scores.

After running the [synthetic tutorial](../getting_started/basic_usage.md),
this example combines native temperature events with harmonised heart rates:

```python
from weavehr import scan_events

events = scan_events(
    "output/quickstart",
    dataset="tutorial/1.0",
    concepts="heart_rate",
    codes="OBSERVATION//TEMP//degC",
).sort(["subject_id", "time", "code"])
print(events.collect())
```

The result has four events: three `heart_rate//bpm` measurements and one
`OBSERVATION//TEMP//degC`. Native heart-rate rows are excluded here so the
same measurement is not included twice. The choice of which events and
representations to retain belongs to the study.
