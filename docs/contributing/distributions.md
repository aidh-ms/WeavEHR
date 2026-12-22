# Review concept distributions

Run a distribution check after changes in units, mappings, extraction or concept
limits. A shift may reflect case mix or recording practice. Inspect the source
items before concluding that a mapping is wrong. Agreement alone cannot establish
clinical validity.

## Preview without data access

After [installing development dependencies](../getting_started/contributing.md), start the local preview from the repository root.

```sh
uv run --frozen mkdocs serve
```

Open **Reference → Concept distributions**. Expand the three synthetic examples and
filter the matrix by concept or unit. The site uses the bundled configurations and
the fixed `--demo` command. It accepts no clinical input. Real summaries have no
publication path in this build.

## Run inside the approved environment

Use a read-only, completed WeavEHR project with the default Concept step and a
separate Parquet file of index stays. Prepare these in restricted local storage
outside any checkout. Keep temporary files, logs and reports there too. Install
dependencies before entering the offline environment.

```sh
umask 077
export POLARS_TEMP_DIR=/secure/tmp
uv run --frozen --offline python scripts/concept_distributions.py \
    --verified-person-keys \
    --source mimic-iv/3.1 /secure/mimic/project /secure/mimic/index.parquet \
    --source aumc/1.5.0 /secure/aumc/project /secure/aumc/index.parquet \
    --source hirid/1.1.1 /secure/hirid/project /secure/hirid/index.parquet \
    --output /secure/review/icu-concepts.restricted.html
```

Use one or more `--source` arguments. Each takes a configured database/release,
a project directory and its index file. Use a new name ending in
`.restricted.html` in a private directory. Open the self-contained HTML locally. It contains restricted
statistics even after suppression. Never upload it to GitHub, CI, an issue,
a shared preview or a public file store.

### Define the denominator first

Choose one eligible ICU stay per patient key using a prespecified rule, for
example the first eligible stay when ordering is reliable. Include stays
without measurements. Resolve ambiguous or overlapping windows before the run.
The index needs these fields on each row.

| Field | Contract |
| --- | --- |
| `dataset`, `version` | Separate strings matching the requested release |
| `person_id` | Unique integer linking a person's admissions within the source. Omit for HiRID. |
| `subject_id` | Unique integer MEDS subject for the selected stay |
| `start`, `end` | Non-null, timezone-naive microsecond datetimes on the same clock as the events, with start before end |

**HiRID** counts each `patientid` as a separate patient. Use one row per
`subject_id`, which already contains `patientid`. The script ignores any
`person_id` column. A HiRID-only run needs no `--verified-person-keys` flag.
Readmissions receive new IDs, so the thresholds below count ICU admissions
and cannot establish how many distinct people contributed.

**All other sources** require `person_id` and `--verified-person-keys`, including
in a mixed report with HiRID. Verify linkage within each authorised source
before setting the flag. The script checks uniqueness and completeness only.
For example, eICU uses a hospital admission as the MEDS subject. Skip a source
if you cannot verify its person key. Never try to identify people or link
identities across databases. See [identity and time](../reference/dataset-notes.md).

### Read the results

The script scans harmonised Parquet one concept at a time for the fixed numeric
codes, units and bin edges in
[`BINS`](https://github.com/aidh-ms/WeavEHR/blob/main/scripts/concept_distributions.py).
It reads concept version 1.0.0. Absent files are omitted. Each in-stay event must
match the expected code. Unreviewed concepts, free text, categories, drugs and
scores have no empirical display. The breaks are for visual comparison only.

- **Coverage** uses all index stays. A usable observation has a finite value
  without a true `out_of_range` flag and occurs at or after admission and
  strictly before discharge.
- **Repeated** is the share of measured stays with at least two usable
  observations, including repeats at the same timestamp.
- **Flagged** uses stays with a usable result or a true flag. A stay counts once
  if any measurement was flagged. Without complete Boolean limit flags the
  statistic is withheld. This includes outputs produced without a flag column.
  An output that already replaced values with nulls
  cannot recover the original distribution.
- **First value** uses the first usable observation per measured stay, with
  the smaller value breaking exact time ties. Fixed outer bins include both
  tails. Inspect all measurements and the pre-limit output separately inside
  the secure environment when investigating conversions.

### Interpret suppression conservatively

These are proposed screening defaults for a **restricted review**. They do
not establish anonymity, satisfy every agreement or provide differential privacy.

- Require at least 200 distinct patient keys in the cohort. Require 20 keys
  in each reported cell and its complement. Withhold the full source/concept
  profile if coverage fails, including zero and near-complete coverage.
- Withhold the entire histogram if any bin fails, including an empty bin.
  Coarsen eligible percentages to five-point bands before rendering. No exact
  counts, population totals, observed extrema, individual values, quantiles,
  source strings from records, dates, sites or subgroups go into the report.
- Withhold the repeat rate if its intersections with displayed bins include
  a group of 1–19 patient keys. Apply the same check to flags against the retained
  bins and repeat groups. Check flagged-only and unassessed stays separately.
  These within-concept checks cannot cover linkage across concepts or releases.
- Missing files, withheld results and absent mappings have different meanings.
  An empty result and a small nonempty result share the same withheld state.
  Suppression itself can convey information. Do not infer a zero.

## When to refresh

| Trigger | Who runs what |
| --- | --- |
| Documentation build | CI regenerates mappings and synthetic examples only. |
| Relevant configuration, transformer, source, cohort or bin change, or release candidate | A credentialed analyst reruns affected sources privately and checks changes with the mapping maintainer. Record the Git revision, source and concept versions, resolved config and bin hashes, cohort rule, limits setting and checks in the restricted run log. |
| Quarterly | The maintainer reviews outstanding changes with the data custodian and an independent disclosure reviewer. Skip unchanged results. No scheduled upload. |
| Suspected harmful error | Flag the affected reference immediately, withdraw any affected published summary and investigate privately before considering replacement. |

## Before any empirical publication

A separate reviewed change would be needed. Check each signed agreement and
the permitted form of dissemination with the data custodian. Check the proposed
output **together** with public denominators, papers, mapping details, past
releases, other concepts and overlapping database populations. Review small
intersections, dominance, linkage, subtraction and changes in suppression.
Treat MIMIC-III and MIMIC-IV as potentially overlapping. The local script rejects
multiple releases of one family in a single report. Separate runs still need
joint review.

Prefer one fixed, coarsened view. Keep additional slices, exact counts,
cross-tabs, time trends and before/after comparisons private. Where repeat
releases are needed, assess a formally bounded person-level disclosure
mechanism and cumulative privacy loss across releases. Replacing a file
cannot erase Git history, caches, forks or prior downloads. Record the decision
and the exact approved output digest privately **before** any push. Withhold
the result whenever permission or disclosure risk remains unresolved.

See [PhysioNet data sharing](https://physionet.org/about/publish/),
[AmsterdamUMCdb access](https://amsterdammedicaldatascience.nl/),
[ONS guidance on linked tables and differencing](https://www.ons.gov.uk/methodology/methodologytopicsandstatisticalconcepts/disclosurecontrol/policyonprotectingconfidentialityintablesofbirthanddeathstatistics)
and [NIST SP 800-226](https://csrc.nist.gov/pubs/sp/800/226/final).
