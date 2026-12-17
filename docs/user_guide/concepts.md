# Concept configuration

The concept step turns dataset-specific event streams into **harmonised clinical concepts**. After this step, a heart rate is `heart_rate//bpm` regardless of whether it came from MIMIC's `chartevents` item 220045 or eICU's `vitalperiodic` table — so analysis code becomes dataset-agnostic.

Concepts are configured in two parts:

1. a **concept definition** — dataset-independent, shared by everyone (`configs/concepts/<category>/<name>.yml`), and
2. one **mapping file per release**, with one or more mapping documents — how to find that concept in a specific dataset (`configs/datasets/<dataset>/<version>/mappings/<name>.yml`).

The two are connected by file name: when a concept named `heart_rate` is loaded, WeavEHR looks for `heart_rate.yml` under each release's `mappings/` directory in the [configuration roots](pipeline.md#loading-configurations).

## Step configuration

```yaml
name: Concept
version: 1.0.0

config:
  extraction_step: Extraction            # which step's output to read
  mapping_configs:
    - name: mimic-iv                     # dataset name used during extraction
      version: "3.1"
    - name: eicu-crd
      version: "2.0"
```

## Concept definitions

A concept definition is deliberately small:

```yaml
name: heart_rate
version: 1.0.0
unit: bpm
extension_columns:           # optional extra output columns
  dataset: col("dataset")    # provenance columns added automatically per row
  table: col("table")
# limits: {min: 0}           # optional inclusive numeric bounds
```

The output code for every matched event becomes `<name>//<unit>` (e.g. `heart_rate//bpm`). Unitless concepts omit `unit` and their code is just `<name>`: categories such as `patient_sex`, binary markers such as `antibiotics` (values mapped to `1`/`"true"`), dimensionless values such as pH, file paths and free text. `unit: None` is rejected, because YAML reads it as the string `"None"`.

A unitless concept can declare `levels`, the allowed sub-types of its events, e.g. `levels: [invasive, noninvasive]` for `ventilation_start`. A simple or derived mapping sets one with `level`, and its events get the code `<name>//<level>` (e.g. `ventilation_start//invasive`). Events without a level keep the code `<name>`, so matching the prefix `<name>` finds every level. Levels are not supported for concepts with a unit.

A concept can declare `limits`, an inclusive `min` and/or `max`,
in its global concept definition. Limits apply to simple, derived and complex
concepts after harmonisation.

The concept step controls whether limits are applied through `apply_limits`,
which defaults to `true`. Setting `config.apply_limits` to `false` disables
global concept limits for all datasets and concepts processed by the step.

Changing `apply_limits` rebuilds the concept outputs for the selected dataset
releases on the next run.

When enabled, numeric values outside their configured bounds become null;
the events themselves are retained. Non-finite values are also considered
invalid when bounds are configured.

Concept outputs carry a nullable Boolean column, `out_of_range`:

| Flag | Meaning |
| --- | --- |
| `true` | A value was invalidated by concept limits. |
| `false` | No limit violation was detected, including originally missing values. |
| `null` | No local limit validation was performed and no upstream violation was propagated. |

This distinguishes originally missing numeric values from values invalidated
by concept limits without changing the numeric column's data type.

To inspect the flag alongside a value, request it as an extension column.

```python
scan_events(project, "creatinine", dataset="mimic-iv", extension_columns=["out_of_range"])
```

To include the flag in exported shards, add `out_of_range` to the sharding
step's `config.extension_columns` list.

Upstream limit violations are not propagated by default. Each transformer
output is validated independently against its own concept limits.

Transformers performing direct conversions can opt in by setting
`propagate_out_of_range = True` on the transformer class and returning the
corresponding `out_of_range` column from `transform`.

Transformers that recover valid values from alternative inputs should leave
propagation disabled so that an invalid primary measurement does not
invalidate a valid fallback value.

The `out_of_range` column is reserved for limit validation and cannot be
configured as a custom extension column.

Limits are defined globally rather than in dataset-specific mappings.
Dataset-specific event selection, unit conversion, structural validity
checks and source-specific exclusions remain independent of this setting.

The shipped definitions use the inclusive bounds from the
[ricu concept dictionary](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/inst/extdata/config/concept-dict.json)
in each concept’s harmonised unit. A lower bound alone leaves the upper end open.
For example, creatinine uses 0–15 mg/dL. Urine output has no global bounds
because a single event can represent the volume collected over several hours.
These bounds reproduce ricu’s filtering choices. A flagged value can be a
correctly recorded extreme. To assess those values under different study
criteria, regenerate the concept step with `apply_limits: false`.
WeavEHR also defines limits for phenylephrine, vasopressin and source infusion rates.
See [Vasopressor rates](vasopressor_events.md#weights-units-and-limits).

During processing, each row is annotated with `dataset`, `version`, `table`, and `event` columns describing where it came from; `extension_columns` chooses which of these (or any other [expression](expressions.md)) to keep in the output.

## Concept mappings

A mapping file declares its `type` — `simple`, `derived`, or `complex`. A file may also hold several YAML documents separated by `---`, whose mappings are [combined](#combining-mappings).

### Simple concepts

Simple concepts select rows from the extraction output by matching event codes. Remember that extraction codes have the form `dataset//table//<code parts>`:

```yaml
type: simple
mappings:
  - pattern:
      table: chartevents        # which extraction output file to read
      event: CHART
      code: (220045//Heart Rate)   # regex matched against the code column
    columns:
      numeric_value: col(numeric_value)
      text_value: col(text_value)
    # filters:                     # optional row filters
    #   - col(numeric_value) > 0
```

- `pattern.table` and `pattern.event` locate the Parquet file(s) to read (omit `event` to scan all events of the table). The dataset and version are filled in automatically from the mapping file's location.
- `pattern.code` is a regular expression fragment matched against the full code, so alternations select multiple items at once: `(225792//Invasive Ventilation|225794//Non-invasive Ventilation)`. A fully custom regex can be given as `pattern.regex` instead.
- `columns.numeric_value` / `columns.text_value` are expressions evaluated on the matched rows; constants work too (`numeric_value: const(1)` for flag-style concepts).
- `columns.extension` maps extra output column names to expressions evaluated on the source rows. Use it for dataset-specific metadata, such as an infusion identifier. These expressions override same-named concept and dataset-wide extension expressions. Extension values are written as strings; mappings without a particular extension produce null for that column when their outputs are combined.
- `level` (optional) is one of the concept's `levels`, written as a literal, not an expression. It applies to every row of the mapping; source values with different levels need separate mappings, each selecting its rows with `pattern.code` or `filters`. A level that the concept doesn't declare skips that dataset's mapping with a warning; the other datasets keep the concept.
- `callbacks` (optional) compute helper columns, in order, on every matched row before `columns` and `filters`; each names its result with `output=`, and none is written out. Use them for values from other rows, which `filters` would no longer see once an earlier filter has dropped rows, e.g. HiRID's `next_record(numeric_value, time, by=[subject_id, infusion_id, code], output=next_dose)`.
- `filters` see the mapped timestamps, values and extensions while `code` still contains the source extraction code. After filtering, `code` is replaced with the harmonised concept code (`<name>//<unit>`, `<name>`, or `<name>//<level>`).

A concept may have any number of mappings; their results are concatenated. See the bundled `antibiotics.yml` mappings for a larger real-world example combining prescriptions and infusions. To combine simple mappings with derived or complex ones, place each in its own YAML document in the mapping file (see [Combining mappings](#combining-mappings)).

For example, the MIMIC-IV mapping of `vasopressor_infusion` keeps the unit and identifiers of an
infusion segment start:

```yaml
- level: norepinephrine
  pattern: {table: inputevents, event: INFUSION_START, code: '^221906(?:$|//)'}
  columns:
    numeric_value: col(originalrate)
    extension:
      rate_unit: col(rateuom)
      stay_id: col(stay_id)
      stream_id: concat_str("inputevents:", linkorderid)
```

The native `linkorderid` links an infusion across rate changes. Match identifiers within the
relevant dataset, patient, stay and drug; an identifier is not evidence that the infusion was
uninterrupted between records. eICU's `infusiondrug` supplies rate observations rather than
paired start/end records, so its mapping does not invent an infusion identifier. The rate
concepts convert these events with one shared transformer; see
[Vasopressor rates](vasopressor_events.md).

### State streams

Some concepts describe a state that holds until it changes: an infusion rate, ventilation, oxygen
therapy. They share one form, so that one consumer, `ActiveState` in
`steps/concept/transformer/windowed.py`, can rebuild the state of any of them:

- `numeric_value` is the state from the event's time on: a rate, or 1 for "on". 0 means off,
  whether a documented stop or a charted zero.
- A null `numeric_value` means the state is unknown from the event's time on, e.g. a HiRID
  interval whose dose can't be read, or a value nulled by the concept's `limits`. It ends the
  value before it without saying off; `ActiveState` treats the stream like an expired one. A
  mapping emits a null only for a state it knows to be unknown, and drops source rows that
  change no state, such as a CareVue row with only an amount.
- `stream_id` links the events of one stream (one infusion, one ventilation run), prefixed
  with the source table; null where the source records none. Without it, a subject's events of
  one concept form one stream per stay.
- `stay_id` scopes streams to an ICU stay; `available_time` says when an event was documented.

Nothing else is stored per event, besides the `dataset` and `table` every concept carries. A
source-unit layer below a stream, such as `vasopressor_infusion`, may add what its conversion
needs. Whether a value was set or charted follows from the source and is documented with its
mapping. A value averaged over an interval is dated at the interval's start, with
`available_time` when the interval's end was documented: dated at its end, an infusion's last
average would fall on the infusion's stop, and `ActiveState` lets an update win over a stop at
the same time. Carrying the last value
forward therefore gives the state, also in tools that read only the core MEDS columns. The
vasopressor rates follow this form; the ventilation start and end markers do not yet.

AUMCdb's OMOP export has no rate field, so its `vasopressor_infusion` mapping reads
the dose rate and its unit from the text in `drug_exposure.sig`. Each `drug_exposure`
row is one rate segment: its start maps to the rate and its end to zero, with
`drug_exposure_id` as `stream_id` because the export drops the source order ID. See
the AUMCdb README.

### Derived concepts

Derived concepts are computed **from other concepts** rather than from raw events. WeavEHR resolves the dependency graph automatically (topological ordering), so derived concepts can build on other derived concepts.

```yaml
type: derived
table:
  concept: <concept identifier>     # the primary input concept
  columns: [subject_id, time, numeric_value]
  callbacks: []                     # expressions applied to the input
join:                               # further concepts to join in
  - concept: <other concept identifier>
    columns: [subject_id, time, numeric_value]
    both_on: [subject_id, time]     # default join keys (or left_on/right_on)
    how: full                       # default; inner, left, right, full, semi, anti
    maintain_order: left_right      # default; keeps the main table's row order
    suffix: _right                  # default suffix for overlapping column names
event:                              # mapping to the output MEDS columns
  numeric_value: <expression>
filters: []
```

`event` accepts `subject_id`, `time`, `numeric_value`, `text_value` and an `extension` mapping (output column name → expression); omitted `subject_id`/`time` are passed through from the joined table. Each output column is evaluated independently, so several columns may use the same expression. The output `code` is the concept code (`name//unit`, or `name` without a unit) and cannot be set here; an optional top-level `level` (one of the concept's `levels`, as for simple mappings) extends it to `name//level` — unknown keys such as `code` make the mapping invalid, and it is skipped with a warning.

Joins use the same keys, `how` and `maintain_order` options as [extraction joins](extraction.md#joins); cross joins are not supported.

This is how composite scores or ratios (e.g. concepts that combine two measurements) are expressed declaratively.

#### Reading extracted events

A table or join can read extracted events instead of a concept: replace `concept` with a `pattern`, written exactly as in a simple mapping. This combines source events without wrapping each one in a concept of its own. For example, the age in completed years at each OMOP visit:

```yaml
type: derived
table:
  pattern: {table: visit_occurrence, event: VISIT_START, code: ^.*$}
  columns: [subject_id, time, dataset, table]
join:
  - pattern: {table: person, event: MEDS_BIRTH, code: ^MEDS_BIRTH$}
    columns: [subject_id, time]
    both_on: [subject_id]
    how: left
event:
  numeric_value: completed_years(time_right, time)
```

`completed_years` counts whole years up to the birthday itself; `datetime_diff(..., "years")` divides by 365.25-day years and can be one year short on or shortly after a birthday. The AUMCdb age mapping (`configs/datasets/aumc/1.5.0/mappings/patient_age.yml`) is built this way.

Each table reads exactly one of `concept` and `pattern`. A `pattern` table holds the matching rows of the extracted event files with all their columns (`subject_id`, `time`, `code`, `numeric_value`, `text_value` and the extension columns of the event), plus `dataset`, `version`, `table` and `event` as simple mapping expressions see them; as for concept tables, `columns` selects the ones to keep. Select the columns that the concept's extension expressions use, such as `dataset` and `table`. `pattern` tables are not dependencies, because extraction finishes before any concept runs. If none of the selected event files was extracted, the derived concept is skipped with a warning, as when an input concept has no output.

### Complex concepts

When declarative YAML is not enough, a complex concept delegates to a Python callable referenced by dotted path:

```yaml
type: complex
concept_transformer: my_package.transformers.VentilationWindows
concepts:                           # dependencies, processed first
  - ventilation_start.1.0.0
  - ventilation_end.1.0.0
events:                             # optional: extracted events, by input name
  ventilator_mode:
    table: chartevents
    event: CHART
    code: ^(?:CHART//)?223849(?:$|//)
kwargs: {}                          # extra arguments for the transformer
```

The transformer class is instantiated with the concept, the mapping and the running `ConceptStep`, plus the mapping's `kwargs`, and is then called without arguments to write its output. Subclasses of `BaseConceptTransformer` only implement `transform`:

```python
class VentilationWindows(BaseConceptTransformer):
    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame: ...
```

`dependencies` holds each concept dependency's output under the concept name (`ventilation_start`) and each `events` input under its own name (`ventilator_mode`). An `events` input is selected by a pattern as in a simple mapping and holds the same columns as a `pattern` table of a derived concept, so a transformer can read source details that no concept carries, such as units or order identifiers. An `events` name must differ from the name of every concept in `concepts`, whether or not that concept has output (compared case-insensitively, like identifiers); otherwise the mapping is invalid and skipped with a warning when it is loaded. Without any selected event file, an `events` input is handled like a dependency without output: transformers with `strict_dependencies` fail, others receive it as absent.

A `WindowedConceptTransformer` (GCS, the SOFA components, AKI) treats a declared input that the mapping does not provide as never measured, and logs a warning, since this usually means a misnamed dependency. Inputs a concept can do without are exempt: the class declares some (GCS totals, renal replacement therapy for AKI), and a mapping names the inputs its dataset does not have in `kwargs.optional_inputs`, as HiRID does for `dopamine_rate` in `sofa_cardiovascular`. Each listed name must be one of the transformer's inputs, otherwise the transformer is not built. A test runs every shipped complex mapping on empty inputs and fails on any warning.

A transformer may declare `extension_columns` of its own, as expressions on its output, so
that every concept it computes carries them without repeating them in each concept file; the
concept's own `extension_columns` are added after these. A concept's `limits` apply to complex
concepts as to the others, according to the concept step's `apply_limits` setting. Out-of-range values become null and are flagged.

Complex concepts don't apply levels yet: a transformer built on `BaseConceptTransformer` writes the concept code without a level. A concept's `levels` can still describe the sub-types its transformer distinguishes, as metadata that is neither applied nor checked.

### Combining mappings

When one mapping cannot express a concept in a dataset, for example because some values are recorded directly and others must be calculated, the mapping file contains several YAML documents separated by `---`. Each document follows the syntax above, including its `type`, and their outputs are combined (a union of rows):

```yaml
---
type: simple                      # measured anion gap
mappings:
  - pattern:
      table: labevents
      event: LAB
      code: ^(?:LAB//)?(?:50868)(?:$|//)
    columns:
      numeric_value: col(numeric_value)
---
type: derived                     # calculated from its components
table:
  concept: sodium.1.0.0
  columns: [subject_id, time, numeric_value, dataset, table]
join:
  - concept: chloride.1.0.0
    columns: [subject_id, time, numeric_value]
    how: inner
    suffix: _chloride
  - concept: bicarbonate.1.0.0
    columns: [subject_id, time, numeric_value]
    how: inner
    suffix: _bicarbonate
event:
  numeric_value: col(numeric_value) - col(numeric_value_chloride) - col(numeric_value_bicarbonate)
```

- Each document runs as if it were the dataset's only mapping; their rows are concatenated, without deduplication. A column that only some documents produce is null in the others' rows.
- The concept waits for the dependencies of all its documents, and dependent concepts see the combined output.
- Every document must contain a mapping. An empty document, a YAML list, an invalid mapping or an undeclared level skips the dataset's whole mapping, with a warning naming the document (`document 2: ...`).
- The first `---` is optional. Existing single-document files continue to work unchanged.
- With [inheritance](versioning.md), multiple documents replace the inherited file as a whole. A single document overriding another single document still deep-merges. Use a standalone `deleted: true` document to remove an inherited file.

## Clinical calculations

See the [clinical definitions](../reference/clinical/index.md) for the
inputs, timing rules, missing values and source-specific assumptions.

### GCS

[Glasgow Coma Scale](../reference/clinical/gcs.md) covers component alignment,
recorded totals and correction flags.

### Precision at score cutoffs

[Precision rules](../reference/clinical/index.md#precision-at-score-cutoffs)
describe rounding inside windowed transformers.

### SOFA measurement alignment

[SOFA timing](../reference/clinical/sofa.md#timing) covers measurement windows
and ties. [AKI](../reference/clinical/aki.md) uses a different rule for allocating urine volumes.

### Respiratory SOFA ventilation state

[Ventilation markers](../reference/clinical/sofa.md#respiratory-sofa-ventilation-state)
identify starts and ends of support and determine when an observation expires.

### Cardiovascular SOFA

[Pressor streams](../reference/clinical/sofa.md#cardiovascular-sofa)
track rates and stops by infusion. See also [vasopressor rates](vasopressor_events.md).

### Suspected infection and Sepsis-3

[Sepsis-3](../reference/clinical/sepsis.md) explains the evidence rules and
the observation period used to detect a rise in SOFA.

### Respiratory support and airway

[Respiratory support](../reference/clinical/respiratory.md) describes the
device, mode and artificial airway observations.

### Heart rhythm and ectopy

`heart_rhythm` records each charted rhythm, grouped into the levels
`sinus_rhythm` (including sinus arrhythmia), `sinus_tachycardia`,
`sinus_bradycardia`, `atrial_fibrillation`, `atrial_flutter`,
`supraventricular_tachycardia`, `junctional`, `first_degree_av_block`,
`second_degree_av_block`, `third_degree_av_block`, `paced`,
`ventricular_tachycardia`, `ventricular_fibrillation` and `asystole`. Every
other label, such as a bundle branch block, is `other`, so no charted rhythm is
lost. `ectopy_type` groups ectopic beats by origin (`ventricular`, `atrial`,
`junctional`, `other`), and `ectopy_frequency` records how often they occur
(`rare`, `occasional`, `frequent`, or `runs` of ventricular tachycardia). Both
use `none` for an assessment that found no ectopy. Every row keeps the charted
label in `text_value`.

The MIMIC-IV mappings read Heart Rhythm and the first and second ectopy type
and frequency fields, which mimic-code's `rhythm.sql` reads too. A second type
or frequency of "None" means only that there is no second type, so it gives no
event. Ectopy rows keep `source_code`, the charted field, so a type can be
paired with the frequency charted alongside it. Unlike mimic-code, labels
charted at the same time are not joined into one value.

### Race

`patient_race` records race and ethnicity as the hospital recorded them,
grouped into the levels `white`, `black`, `hispanic`, `asian`,
`american_indian`, `pacific_islander`, `multiple` and `other`, with the recorded
value in `text_value`. An unknown, unobtained or declined value gives no event.
MIMIC-IV records race per hospital admission, at the admission time, so it can
differ between a patient's admissions. Its subgroups take their leading
category (`HISPANIC/LATINO - CUBAN` is `hispanic`); `PORTUGUESE` is `white` and
`SOUTH AMERICAN` is `hispanic`.

## Output layout

A concept step reads the completed extraction for each release in `mapping_configs`.
Each mapped concept produces a Parquet file with the MEDS event columns and that concept's extension columns:

```
datasets/<dataset>/<version>/concept/data/<concept name>/<concept version>.parquet
```

The concept definition is shared across datasets. Each release has its own mapping, output files and vocabulary.

## Adding a new concept

1. Define it in `configs/concepts/<category>/<your_concept>.yml` (name, version, and unit if it has one).
2. For each dataset, find the relevant source codes in `datasets/<dataset>/<version>/extraction/metadata/codes.parquet` and write a mapping (or several mapping documents separated by `---`) in `configs/datasets/<dataset>/<version>/mappings/<your_concept>.yml`.
3. [Rebuild the affected releases](../guides/rerun.md). To restrict the registry for a small test, see [selecting concepts](../guides/configure.md#select-concepts).
