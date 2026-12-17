# Select and override configs

Most studies want a subset of the bundled tables and concepts, and many want
to change a mapping or two. Both go through the registries, which hold every
loaded config for the lifetime of the Python process. Load the bundled set
explicitly to inspect it. For [custom mappings](#replace-one-concept-mapping),
start a fresh process and pass the custom root on the first call.

```python
from weavehr import load_configs, concept_config_registry, dataset_config_registry

load_configs()
```

## Select source tables

In `extraction.yml`, use full table identifiers (the `weavehr.config.table.` prefix
is optional). These are exact matches, not glob patterns:

```yaml
name: Extraction
version: 1.0.0
config:
  data:
    - name: mimic-iv
      version: "3.1"
      path: /data/mimiciv/3.1
      includes:
        - mimic-iv.3.1.chartevents
        - mimic-iv.3.1.labevents
```

Look up identifiers instead of guessing:

```python
for table in dataset_config_registry.filter("mimic-iv", "3.1"):
    print(table.identifier, table.path)
```

`excludes` uses the same format and wins over `includes`. Empty or omitted lists
mean no restriction. A selected table can still need its lookup/join files.

## Select concepts

There is currently no concept-selection field in the concept-step YAML. The step
processes the registered concepts for the datasets in `mapping_configs`.
For a small run of two independent measurements, narrow the registry before
creating the step:

```python
wanted = {"heart_rate", "creatinine"}
for concept in concept_config_registry.values():
    if concept.name not in wanted:
        concept_config_registry.unregister(concept.identifier)
```

Use a fresh Python process for each differently configured pipeline. Registry
changes also affect later steps in the same process, including notebook cells.
For a derived or complex concept, keep its full dependency chain as well; for
example, retaining only `sofa` removes the organ scores it needs. The
[concept reference](../user_guide/concepts.md#combining-mappings) explains dependency identifiers.

## Replace one concept mapping

Place the modified mapping at
`study-configs/datasets/mimic-iv/3.1/mappings/heart_rate.yml`. To keep
the other bundled files, add `study-configs/datasets/mimic-iv/3.1/extends.yml`
with the same release as its base.

```yaml
dataset: mimic-iv
version: "3.1"
```

In a fresh process, load the custom root **before** creating any steps.

```python
from pathlib import Path
from weavehr import load_configs

load_configs(custom_config_path=Path("study-configs"))
```

The CLI equivalent is `weavehr build output/project mimic-iv/3.1=/data/mimiciv/3.1 --config-root study-configs`.
Without `extends.yml` the custom release directory replaces the entire
bundled release. Single-document overrides merge dictionaries, while lists
and multi-document mappings replace their inherited counterparts. See
[inheritance](../user_guide/versioning.md) and
[configuration precedence](../user_guide/pipeline.md#loading-configurations).

Use `load_configs(load_bundled=False, custom_config_path=Path("study-configs"))`
for a standalone collection. Subsequent calls in the same process ignore new
arguments. After changing a mapping, [rebuild the affected output](rerun.md).

Before running the changed mapping over a full database,
[test it on a few rows](debug.md).
