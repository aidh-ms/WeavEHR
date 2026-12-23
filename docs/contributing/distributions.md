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

To preview the full page, choose a new HTML filename and open it in a browser.
Share this file, never a restricted one, when you want feedback on the design.

```sh
uv run --frozen python scripts/concept_distributions.py --demo --output preview.html
```

Choose **All values excluded** under **Worth a closer look**. In the simulated
heart rate example, limits excluded every measurement in Example B.

## Run inside the approved environment

Use a read-only WeavEHR project with a completed default Concept step. The
reviewer reads existing outputs. It does not run extraction or harmonisation.
Use the checkout that produced the project. Install dependencies before
entering the offline environment.

### Review every ICU database in one project

Run this from the repository root. Replace `/secure/project` with the project
root that contains `datasets/`. Use an existing, approved private directory
outside any Git checkout in place of `/secure/review`. Create a fresh folder
for each run to keep earlier reports intact.

```sh
umask 077
REVIEW=$(mktemp -d /secure/review/run.XXXXXX) &&
POLARS_TEMP_DIR="$REVIEW" uv run --frozen --offline python scripts/concept_distributions.py \
    --project /secure/project \
    --output "$REVIEW/icu-concepts.restricted.html"
```

The command selects the latest completed, configured release of each ICU
database in the project. It checks every effective mapping, including inherited
ones. The concept files supply the subject IDs directly. If MIMIC-III and
MIMIC-IV are both present, the main report includes MIMIC-IV and a second file,
`icu-concepts.mimic-iii.restricted.html`, contains MIMIC-III alone.

### Select releases or use separate projects

Use one or more `--source` arguments instead of `--project`.
Each takes a configured database/release and a project directory.
Every mapped concept is included automatically. Select at most one
release per database. As in project mode, MIMIC-III is written separately
when both MIMIC databases are requested.

```sh
umask 077
export POLARS_TEMP_DIR=/secure/tmp
uv run --frozen --offline python scripts/concept_distributions.py \
    --source mimic-iv/3.1 /secure/mimic/project \
    --source aumc/1.5.0 /secure/aumc/project \
    --source hirid/1.1.1 /secure/hirid/project \
    --output /secure/review/icu-concepts.restricted.html
```

For either command, use a new name ending in `.restricted.html` in an existing
private directory. Open the self-contained HTML locally. It contains restricted
statistics even after suppression. Never upload it to GitHub, CI, an issue,
a shared preview or a public file store.

### If the review stops

The script checks both report destinations before opening concept files.
If either report already exists, use a fresh directory or a different base
name. Git worktrees and links to a checkout also count as locations inside Git.

If no completed releases are found, check the project root and the default
Concept step's `.complete` marker. For a schema, code or unit error, check the
indicated release against the checkout that produced the Concept files.
Diagnostics omit local paths, observed values and raw reader errors.

### How subjects are counted

For each release the reviewer counts distinct MEDS `subject_id` values across
all available mapped concept files. This is the coverage denominator for every concept
in that release. A subject with only unusable values still counts. Subjects
absent from every mapped output are outside the denominator, so changing the
set of generated files can change coverage.

Each subject contributes once per histogram across their full record. The
reviewer uses no stay boundaries or additional linkage. Each HiRID `patientid`
counts separately, as does each eICU `patienthealthsystemstayid`. A person
can have several IDs. The same ID in two databases counts independently.
See [identity and time](../reference/dataset-notes.md).

### Use the page

The page documents what each concept looks like in every release. It opens with an
introduction and lists all concepts by category. Each cell shows the shape of the
distribution or, after switching, the coverage. Select a concept to compare
releases and see its limits, source items and unit conversions. Every concept has
its own address, such as `#creatinine`. Filter by release to see what a database offers.

The same page supports a mapping review. Sort by largest difference or use the
filters under **Worth a closer look**. A difference is the gap in the share of
subjects below a break, or in one category, that remains after allowing for the full
width of every band. Only releases with matching scales are compared. For a
numeric break, at least one side must be completely visible in each release.
For categories, the category itself must be visible in both. The ranking
includes gaps below the 20 percentage points needed for highlighting.
Other filters find missing output, fully or partly withheld distributions,
coverage that differs by at least 50 points and flag rates of at least 10%.
The **All values excluded** filter finds concepts where at least one release
lost every measurement to limits. A × in the shape view marks that release.
These checks use the displayed bands alone. Review the underlying mappings
before interpreting a difference.

The page contains one script. Its content security policy allows that script
by hash and blocks external resources and network connections. Without scripts
the page shows all concepts in one long document.

### Read the results

After counting subjects, the script scans one harmonised Parquet
file at a time, using the configured concept version. Missing or noninteger
IDs and unexpected codes, units, levels or AKI stages stop the review.
For first values and categories, dated observations take precedence.
Undated observations still count and can supply the first usable value
when no dated value is usable.

| Histogram | What each measured subject contributes |
| --- | --- |
| Highest recorded AKI stage per subject | Highest usable stage (0, 1, 2 or 3) across the entire record, separately for each of the three AKI concepts. |
| First value | First finite, unflagged number in the harmonised unit, including other scores and rates. A tie uses the smaller value. |
| First category | First unflagged event's configured level. A tie uses the first level in declaration order. This can distinguish an antibiotic order from an administration. |
| Events per subject | Number of unflagged occurrences, grouped into 1, 2, 3–4 or 5+. Used for markers, single-level mappings, notes, admission type, sex and race. No text or demographic category is displayed. |

The [AKI calculation](../reference/clinical/aki.md) uses the first creatinine
reading as its initial baseline. A subject with stages 0, 2 and 0 contributes
once to stage 2, even after recovery. The reviewer takes the maximum of the
recorded stages, never the maximum creatinine concentration. Longer records
can give more opportunities to observe a higher stage.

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

- **Coverage** is the share of subjects with a usable result or event for this concept.
  An event with a true `out_of_range` flag never contributes to coverage.
- **Repeated** is the share of measured subjects with at least two usable
  observations, including repeats at the same timestamp.
- **Not mapped** means that the release has no effective mapping for this
  concept or level. **Missing output** means that a mapping exists but the
  configured Parquet file is absent. **Withheld** means that a statistic did
  not pass screening or could not be assessed.
- **0%** means the group is empty. **100%** means its complement is empty.
  **<5%** means a positive share below 5% that passed screening.
  At 0% coverage the distribution has no denominator. The page distinguishes
  **All values excluded by limits** from **No usable results** when the flags
  and subject support allow it. A dash means the rate is unavailable.
- **An asterisk (`*`)** hides either a small positive bin or another bin needed to
  prevent subtraction. Other bars keep their original boundaries and use
  all measured subjects as the denominator. The visible bars need not add
  up to 100%.

### Check the effect of limits

The report uses the [Concept limit flags](../user_guide/concepts.md) in the existing
outputs. A measurement is either a retained numeric value or an event with
`out_of_range` set to true, even if its value is now null. Originally missing
values do not count. An assessed subject had at least one such measurement
before limits for this concept and release.

| Metric | Numerator | Denominator |
| --- | --- | --- |
| Flagged | Subjects with at least one excluded measurement | Assessed subjects |
| Values excluded | All excluded measurements, including repeats | All measurements before limits |
| Subjects lost | Subjects whose every measurement was excluded | Assessed subjects |

If every subject loses one of ten measurements, **Flagged** is 100%,
**Values excluded** falls in the 10–15% band and **Subjects lost** is 0%.
If every measurement is excluded, all three rates are 100% and a numeric
concept has 0% coverage. An absent file or an empty denominator cannot
trigger the warning.

**No limits** means there are no configured bounds. **Limit data unavailable**
indicates missing measurement data or incomplete Boolean flags, including
when `apply_limits` was disabled. The report cannot recover values before filtering or
measure upstream exclusions that left no flag in this concept's output.

### Interpret suppression conservatively

These are proposed screening defaults for a **restricted review**. They do
not establish anonymity, satisfy every agreement or provide differential privacy.

- Require at least 200 distinct subject IDs in the release. Withhold the full
  source/concept profile if 1–9 subjects have a usable result or 1–9 lack one.
- Mask bins with 1–9 subjects and bins with 1–9 subjects outside them. Leave
  empty bins visible. Mask an additional positive bin if available, moving
  backwards from the first masked bin and then forwards in configured order.
  Keep masking until the hidden group contains at least 19 subjects for two
  bins plus one for each additional hidden bin, or until no positive bin
  remains visible. This reserves room for a count of 9, a protective count
  of 10 and a positive count in each other hidden bin.
- Keep true denominators and show eligible percentages between the two
  endpoints in five-point bands. No positive counts, population totals, observed extrema, individual values, quantiles,
  source strings from records, dates, sites or subgroups go into the report.
- Check the repeat rate against the visible bins and the hidden bins pooled
  together. Withhold it if an intersection contains 1–9 subject IDs or if it
  would reveal a masked single-event bin. Apply the same intersection check to
  flags against the retained bins and repeat groups. Screen subjects with only
  retained values, only excluded values, both, or neither separately so
  subtraction between the subject rates cannot expose a small group.
- Withhold **Values excluded** for a mixed result when one ID supplies over
  10% of the retained or excluded measurements. At 0% and 100% the percentage
  is independent of the number of measurements per subject. The subject
  checks still apply to both endpoints.
  These within-concept checks cannot cover linkage across concepts or releases.
- Missing files, withheld results and absent mappings have different meanings.
  Exact endpoints reveal absence or universal presence. Review that information
  together with the suppression pattern before considering any disclosure.

## When to refresh

| Trigger | Who runs what |
| --- | --- |
| Documentation build | CI regenerates mappings and synthetic examples only. |
| Relevant configuration, transformer, source, cohort or bin change, or release candidate | A credentialed analyst reruns affected sources privately and checks changes with the mapping maintainer. Record the Git revision, source and concept versions, resolved config and bin hashes, cohort rule, limits setting and checks in the restricted run log. |
| Quarterly | The maintainer reviews outstanding changes with the data custodian and an independent disclosure reviewer. Skip unchanged results. No scheduled upload. |
| Suspected harmful error | Flag the affected reference immediately, withdraw any affected published summary and investigate privately before considering replacement. |

## Before any empirical publication

A separate reviewed change would be needed. Subject counts alone cannot
establish support in distinct people across all databases. Check each signed agreement and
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
