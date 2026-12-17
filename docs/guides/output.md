# Read and shard output

Use [`scan_events()`](../user_guide/export.md) to select events from one
completed release or `ShardingStep` to export a study population. For direct
Parquet access see the [project layout](../user_guide/pipeline.md#the-project).

## Read one concept

After the [tutorial](../getting_started/basic_usage.md), open Python from the
repository root.

```python
from weavehr import WeavEHRProject, scan_events

project = WeavEHRProject("output/quickstart", read_only=True)
print(project.available_inputs())
heart_rate = scan_events(project, "heart_rate", dataset="tutorial/1.0")
print(heart_rate.sort(["subject_id", "time"]).collect())
```

The result contains three measurements. Sort explicitly when you need trajectories.
The measurement time and the time a result becomes available may differ. Check the
source and request any [extension columns](../user_guide/export.md#choosing-inputs)
needed for the prediction task.

## Combine datasets while preserving identity

For a project containing two completed releases, keep the dataset and
version returned by each query.

```python
import polars as pl
from weavehr import scan_events

combined = pl.concat([
    scan_events("output/project", "heart_rate", dataset=release)
    for release in ["mimic-iv/3.1", "eicu-crd/2.0"]
])
print(combined.group_by("dataset", "version").agg(pl.col("subject_id").n_unique()).collect())
```

Use `(dataset, version, subject_id)` to identify a subject within a release.
The same individual may appear in several releases. Check
[identity and time](../reference/dataset-notes.md) before pooling or splitting
data, especially where a subject represents an admission.

## Write subject-based shards

Save `sharding.yml`:

```yaml
name: Sharding
version: 1.0.0
config:
  concept_step: Concept
  datasets: [mimic-iv/3.1]
  concepts: [heart_rate, creatinine]
  subjects: []
  subjects_per_shard: 1000
```

```python
from pathlib import Path
from weavehr import ShardingStep, WeavEHRProject

with WeavEHRProject(Path("output/project")) as project:
    ShardingStep.load(project, Path("sharding.yml")).run()
```

Files appear under `exports/sharding/data/`. Use `(subject_namespace, subject_id)`
as the subject key. By default each dataset has a separate namespace.
The [sharding reference](../user_guide/sharding.md) explains how to select
versions, carry extension columns and link sources sharing one identifier space.

## Nulls, duplicates and limits

A null `numeric_value` can indicate a categorical event, an unavailable value
or a measurement outside the configured limits. Check `out_of_range` on the
concept output. [Concept limits](../user_guide/concepts.md#concept-definitions)
apply across mapping types by default. Multiple observations at one timestamp
can be valid. The [clinical pages](../reference/clinical/index.md) describe
how the bundled scores resolve ties.
