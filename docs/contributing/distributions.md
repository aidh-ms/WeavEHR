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

Use a read-only WeavEHR project with a completed default Concept step. The
reviewer reads existing outputs. It does not run extraction or harmonisation.
Use the checkout that produced the project. Install dependencies before
entering the offline environment.

### Review every ICU database in one project

Prepare [one index of stays per release](#define-the-denominator-first) in
restricted storage outside any checkout. Keep temporary files, logs and
reports there too. Under the index directory, use the relative path
`<dataset>/<version>.parquet`, for example `hirid/1.1.1.parquet` and
`mimic-iv/3.1.parquet`.

Run this from the repository root with the paths for your project.

```sh
umask 077
export POLARS_TEMP_DIR=/secure/tmp
uv run --frozen --offline python scripts/concept_distributions.py \
    --project /secure/project \
    --index-dir /secure/indices \
    --verified-person-keys \
    --output /secure/review/icu-concepts.restricted.html
```

The command selects the latest completed, configured release of each ICU
database in the project. It checks every effective mapping, including inherited
ones. A missing index for a selected release stops the run. If MIMIC-III and
MIMIC-IV are both present, the main report includes MIMIC-IV and a second file,
`icu-concepts.mimic-iii.restricted.html`, contains MIMIC-III alone.

### Select releases or use separate projects

Use one or more `--source` arguments instead of `--project` and `--index-dir`.
Each takes a configured database/release, a project directory and its index
file. Every mapped concept is included automatically. Select at most one
release per database. As in project mode, MIMIC-III is written separately
when both MIMIC databases are requested.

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

For either command, use a new name ending in `.restricted.html` in an existing
private directory. Open the self-contained HTML locally. It contains restricted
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

Use the letter links or find the concept by name, then expand it to compare
releases. The script scans one harmonised Parquet file at a time, using the
concept version from the configuration. An unexpected in-stay code, unit or
level stops the run. All results use events at or after the index stay's
start and strictly before its end. Events outside this window, including
demographics recorded before ICU admission, do not contribute.

| Histogram | What each measured stay contributes |
| --- | --- |
| First value | First finite, unflagged number in the harmonised unit, including scores and rates. A tie uses the smaller value. |
| First category | First unflagged event's configured level. A tie uses the first level in declaration order. This can distinguish an antibiotic order from an administration. |
| Events per stay | Number of unflagged occurrences, grouped into 1, 2, 3–4 or 5+. Used for markers, single-level mappings, notes, admission type, sex and race. No text or demographic category is displayed. |

Only levels defined by the mapping can label a category. The reviewer never
reads `text_value`. A source mapping just one category shows event counts
separately. A recorded event need not indicate exposure. For example, an
infusion record can indicate a stop.

Numeric breaks are fixed in `scripts/concept_distribution_bins.yml` and shared
across releases. They have open tails and serve visual comparison only. New
numeric concepts without a preset use five equal intervals across their
configured limits, with open tails. Without two distinct limits the breaks
are 1, 10 and 100. Inspect all measurements and the pre-limit output separately
inside the secure environment when investigating conversions.

- **Coverage** is the share of all index stays with a usable result or event.
  An event with a true `out_of_range` flag never contributes to coverage.
- **Repeated** is the share of measured stays with at least two usable
  observations, including repeats at the same timestamp.
- **Flagged** uses stays with a usable result or a true flag. A stay counts once
  if any measurement was flagged. Without complete Boolean limit flags the
  statistic is withheld. This includes outputs produced without a flag column.
  An output that already replaced values with nulls
  cannot recover the original distribution.
- **Not mapped** means that the release has no effective mapping for this
  concept or level. **Missing output** means that a mapping exists but the
  configured Parquet file is absent. **Withheld** means that a statistic did
  not pass screening or could not be assessed.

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
