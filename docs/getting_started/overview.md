# How it fits together

WeavEHR separates two jobs that are usually tangled together in extraction
scripts: *syntactic alignment*, which puts source events into a common layout,
and *semantic alignment*, which maps them to shared clinical concepts and
units. Extraction and harmonisation each produce an output that is usable on
its own or in combination with the other. Keeping them separate also allows
changes to clinical mappings and definitions without reading the original
source tables again.

## The vocabulary

| Term | What it is | Example |
| --- | --- | --- |
| Project | A directory holding a run's outputs and the configs that produced them | `runs/study-01/` |
| Step config | Selects datasets and wires one pipeline stage to the previous one | `extraction.yml`, `concept.yml` |
| Table config | How to read one source table and emit events from it | `chartevents.yml` |
| Concept | A shared clinical variable with a name and a target unit | `heart_rate`, `bpm` |
| Mapping | How to find or compute that concept in one dataset version | MIMIC item `220045` → heart rate |
| Registry | The in-memory collection of loaded configs: bundled ones plus yours | `concept_config_registry` |

The bundled configs under `configs/` cover the public ICU datasets and the
concepts listed in the [dataset reference](../reference/datasets.md) and the
[concept catalogue](../reference/concepts.md), both generated from the configs.

## Two steps, two outputs

**Extraction** reads CSV, gzipped CSV or Parquet, does the joins and
timestamp reconstruction a source needs, and writes one Parquet file per
event type in a common column layout. The codes still describe source
events, `CHART//220045//Heart Rate//bpm` for instance; the dataset, version
and table live in the file path, not in the code.
This output retains the dataset's native vocabulary for analysis or model
training; [extraction without harmonisation](../guides/extract-only.md)
shows how to use it on its own or alongside selected concepts.

**Harmonisation** (the concept step) reads those files and writes one file
per concept and dataset version, with shared codes like `heart_rate//bpm`. A
concept can be a *simple* mapping (match source codes, convert the unit), a
*derived* one (an exact-time join of other concepts) or a *complex* one (a
Python transformer, for anything that needs windows or state, such as SOFA).
This output provides shared variables and derived scores for analysis or
model training, including EHR foundation models that mix these concepts with
native events from extraction.

Each release has its own output directories, configuration snapshots and
completion markers. A concept can [combine several mappings](../user_guide/concepts.md#combining-mappings)
for a release.

**Export** lets you query one release with `scan_events()`, or write
subject-oriented MEDS shards with `ShardingStep`. See
[reading and sharding](../guides/output.md) for how to keep subjects separate
when combining sources.

```
project/
  datasets/<dataset>/<version>/
    extraction/data/<table>/<EVENT>.parquet
    concept/data/<concept>/<concept version>.parquet
  exports/<sharding step>/data/shard_00000.parquet
```

## Time and identity

WeavEHR keeps source timestamps. Nothing is resampled to hours; a measurement
at 08:05 stays at 08:05, and the clinical scores carry inputs forward for
windows that are stated on their [method pages](../reference/clinical/index.md).
Some sources only give offsets from admission (eICU, SICdb); the table config
reconstructs a timestamp from them, and the result is as precise as the
offset, not as precise as the datetime type suggests.

`subject_id` means whatever the dataset's mapping says it means: a patient in
MIMIC-III or MIMIC-IV, a hospital admission in eICU, a person in OMOP. IDs are not unique
across datasets. When you build a cohort, keep the dataset and release as part of the key
and decide for yourself where a patient, an admission and an ICU stay begin
and end. [Identity and time](../reference/dataset-notes.md) lists the choice
for each bundled source.

## What harmonisation decides, and what it leaves to you

A mapping can select items, convert units, filter rows and null values
outside plausibility limits. Look at those choices for the variables your
study depends on; they are short YAML files and the
[catalogue](../reference/concepts.md) links to each one.

What a mapping cannot do is make two hospitals measure the same thing. A
shared code says the values are comparable in name and unit, not that they
were recorded with the same frequency, device or indication. And when a
concept is missing for a patient, that can mean no mapping, no source file,
no matching rows, or a calculation that lacked an input; it never means the
value was normal.

Ready to run something? [Run a dataset](../guides/run-dataset.md) uses the
same two step configs as the tutorial, and the
[pipeline reference](../user_guide/pipeline.md) has every field.
