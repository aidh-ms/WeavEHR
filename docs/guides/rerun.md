# Rerun and reproduce a pipeline

WeavEHR tracks completed outputs separately for each dataset release and
step. Repeating the same command reuses completed releases and retries
incomplete ones. Changes to the step settings trigger a rebuild on the next
run. Changes to raw files or mapping definitions need an explicit rebuild.

| What changed? | What to run again |
| --- | --- |
| Source data or table configuration | Extraction, then concept, then sharding if used |
| Concept mapping, unit, or score parameter | Concept, then sharding if used |
| Shard size or selection | Sharding |
| Nothing; previous run was interrupted | Run the script again; the incomplete step starts over |

For the CLI, `weavehr build output/project mimic-iv/3.1=/data/mimiciv/3.1 --overwrite`
rebuilds extraction and concepts for the listed release. To reuse extraction
after a mapping change, run only the concept step in Python. Set
`overwrite: true` on the affected release in `concept.yml`.

```yaml
name: Concept
version: 1.0.0
config:
  extraction_step: Extraction
  mapping_configs:
    - name: mimic-iv
      version: "3.1"
      overwrite: true
```

A top-level `overwrite: true` applies to all selected releases unless an
entry overrides it. Rebuilding extraction invalidates dependent concepts.
Run the concept step again, followed by any exports that used those inputs.
Remove the overwrite setting when you are done.

!!! warning "Project overwrite removes the entire project"
    `WeavEHRProject(path, overwrite=True)` removes the whole project,
    including its locks. Stop all jobs first. Use release-level overwrite
    for selective recomputation.

## Keep the ingredients of a reproducible run

Each completed release stores `configs/step.yml` and configuration snapshots
under `datasets/<dataset>/<version>/<step>/`. Each export records the
selected releases in `exports/<step>/configs/step.yml`. Reusing an output keeps
its original snapshot. Keep the runner, custom configuration roots, code
revision, dependency versions, raw-data checksums and release identifiers
with the study. Config identifiers and UUIDs describe names and versions,
so they cannot detect changes to file contents.

If a missing table was skipped, restoring its file requires an explicit
rebuild. See [completion and recovery](../user_guide/pipeline.md#adding-retrying-and-rebuilding-releases)
for details and [cluster jobs](../user_guide/pipeline.md#running-jobs-on-a-cluster)
for concurrent runs.
