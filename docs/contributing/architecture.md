# Architecture for contributors

Read [how it fits together](../getting_started/overview.md) for the user model.
The engine separates configuration, transformation, and storage:

| Responsibility | Code | Main contract |
| --- | --- | --- |
| Configuration identity and loading | `config/`, `utils/loader.py` | Pydantic models; dataset identity from paths; inherited dictionaries merge, lists replace |
| YAML expressions | `callbacks/` | Parsed Python expression subset becomes Polars expressions; unknown columns fail |
| Step lifecycle | `steps/base/` | Reset/recompute or reuse completed output; marker written last |
| Source extraction | `steps/extraction/` | Scan → prepare/join → map event → cast → write |
| Concept processing | `steps/concept/` | Simple mappings first, dependent concepts in topological order |
| Time-dependent calculation | `steps/concept/transformer/` | Pure frame transforms separated from I/O |
| Output management | `storage/` | Project directories, Parquet files, MEDS metadata |
| Subject sharding | `steps/sharding/` | Group native or harmonised events by subject namespace and ID |

## Configuration lifecycle

Importing `weavehr` does not load the config collection. The first step calls
`ensure_configs_loaded()`; `load_configs()` can load it explicitly. The loader
registers table configs and shared concepts with attached dataset mappings.
Registries are process-wide singletons. First registration wins unless the caller
passes `overwrite=True`. `WEAVEHR_AUTO_LOAD_CONFIGS=0` disables lazy loading, but
an explicit `load_configs()` still loads configs.

Use isolated registries in tests and fresh processes for study runs. In notebooks,
replace registered configs explicitly when changing their definitions.
Each release stores the selected configurations and step settings with its output.

## Dataflow and extension points

Extraction's frame builders separate transformation from scanning and writing.
Concept processing exposes equivalent builders for simple and derived mappings.
Use these builders to debug transformations with small synthetic frames.

Simple mappings can share routed extraction sources. Filtered mappings or mappings
with extension patterns use their own reads. Derived mappings use exact-key joins;
complex transformers supply their own temporal logic. A transformer implementing
`transform(dependencies)` is testable without pipeline I/O.

`scan_events()` and sharding share input discovery in `storage/events.py`.
[Export](../user_guide/export.md) describes selectors and cohort handling.

Ordinary steps write workspace files, then move them to the MEDS dataset and
write metadata. Persistence retains its Parquet copies in the
workspace. See [lifecycle and recovery](../user_guide/pipeline.md#adding-retrying-and-rebuilding-releases).

## Implementation constraints

- Polars plans are lazy, but materialisation, routing, metadata scans, and sharding
  still have memory and I/O costs that depend on the input data and configuration.
- File layouts and identifiers are contracts used by downstream steps.
- Rebuilding extraction invalidates dependent concepts. Raw files and mapping definitions are not hashed.
- Config models can ignore unknown keys.
- Clinical timing, source identity, and missingness are part of the algorithm.
- `hooks()` is a no-op.

See the [Python API](../reference/api/steps.md) for the public entry points.
