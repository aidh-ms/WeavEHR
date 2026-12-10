# AmsterdamUMCdb (AUMCdb)

Configurations for [AmsterdamUMCdb](https://github.com/AmsterdamUMC/AmsterdamUMCdb),
the freely-accessible ICU database from Amsterdam UMC, in its original format
or after conversion to OMOP CDM 5.4 by the [AMSTEL ETL](https://github.com/AmsterdamUMC/AMSTEL).

## Versions

- `1.0.2/` — original release: seven native CSV table configs and 120 concept
  mappings keyed on the original item IDs. It has its own configs because its
  schema differs from the OMOP release.
- `1.5.0/` — **extends `omop` 5.4** (see `1.5.0/extends.yml`). AUMCdb is read
  through its OMOP CDM 5.4 export, so the table configs are inherited from
  [`omop` 5.4](../omop/). This directory adds the AUMCdb-specific concept
  `mappings/`, the paths of the partitioned tables and the timing of
  `MEDS_DEATH` (see [Death](#death)).

## ICU stays

Every AUMCdb admission is one OMOP `visit_occurrence` (32037, Intensive Care).
Its start and end are therefore emitted as `ICU_ADMISSION` and `ICU_DISCHARGE`
(`1.5.0/tables/visit_occurrence.yml`), the ICU stay events of every ICU dataset,
instead of OMOP's `VISIT_START` and `VISIT_END`, with the admission
(`visit_occurrence_id`) as `stay_id`.

## Death

`MEDS_DEATH` comes from AMSTEL's `death` table (`1.5.0/tables/death.yml`), but
not with AMSTEL's time:

- AMSTEL (`inst/sql/insert_death.sql`) fills `death_datetime` from AUMCdb's
  `dateofdeath`, falling back to the ICU discharge. `dateofdeath` mostly holds
  only the day of death. AMSTEL adds AUMCdb's time offsets to a synthetic
  admission date, so such a value becomes the start of the day of death at an
  arbitrary time of day, not 00:00, and cannot be recognised by its time.
- On the full AUMCdb 1.5.0 export (2026-11-29), of 2,281 ICU stays with
  discharge destination "Overleden" and a death record, the recorded death lay
  at the ICU discharge for 51, 0–1 h before it for 25, 1–6 h before for 252,
  6–24 h before for 1,672, more than 24 h before for 271 and after it for 10.
- A death in the ICU (destination "Overleden") is therefore timed at the ICU
  discharge (`ICU_DISCHARGE`), as ricu-extensions' `aumc_death_icu` does, unless
  the recorded death is more than 24 h later. Any other death is put at the end
  of its recorded day (`death_datetime` + 23:59:59), like a bare `death_date`
  in [`omop`](../omop/), so a death later on the day of an ICU discharge falls
  after it. A value that holds a real time of death is then up to a day late.
- AMSTEL writes a death record only from a patient's first admission
  (`admissioncount = 1`), so a patient who died in the ICU on a later admission
  without a `dateofdeath` has none. The "Overleden" visits are full-joined, so
  such a death still gets `MEDS_DEATH`.

## Original release (1.0.2)

Point extraction at the directory containing the seven uncompressed source CSVs:

```yaml
name: Extraction
version: 1.0.0
config:
  data:
    - name: aumc
      version: "1.0.2"
      path: /data/AmsterdamUMCdb-1.0.2
```

Select `name: aumc`, `version: "1.0.2"` in the concept step's
`config.mapping_configs` as for any other dataset version. No OMOP conversion
or external dictionary file is required at runtime.

| Source file | Events |
| --- | --- |
| `admissions.csv` | ICU admission/discharge, gender, age/weight/height groups, admission type, `MEDS_DEATH` |
| `numericitems.csv` | `NUMERIC`, including the original unit, sign/comparison tag and fluid volume |
| `listitems.csv` | `LIST`, retaining the answer label and `valueid` |
| `freetextitems.csv` | `TEXT`, retaining the result and comment |
| `drugitems.csv` | `DRUG_START`, `DRUG_END`, with dose, dose units, pump rate, order and route/category |
| `processitems.csv` | `PROCESS_START`, `PROCESS_END`, linked by a stable interval ID |
| `procedureorderitems.csv` | `PROCEDURE_ORDER`, dated at registration |

`subject_id` is `patientid`; every other table joins admissions on `admissionid`
to recover it. `admissionid` remains an extension, and the harmonised concepts
that need stay identity expose it as `stay_id`. Codes retain native item IDs
and labels: `aumc//numericitems//NUMERIC//<itemid>//<item>//<unit>` with the
default extraction settings.

### Time and demographics

All native timestamps are **milliseconds since the patient's first ICU
admission**, including events in repeat admissions. Extraction adds them once
to a fixed synthetic origin, **2000-01-01 00:00:00**; it does not add the current
admission's `admittedat` or reconstruct calendar years from year groups.
Negative offsets and millisecond precision are preserved. These dates support
within-patient timing, not calendar-year analyses or temporal holdouts. Observation
`available_time` is `registeredat`; `updated_at` retains the final update time.

Age, weight and height are admission-specific groups. Harmonisation uses ricu's
representatives: age 18–39 → 30, 40–49 → 45, …, 80+ → 90 years; weight 59- →
50, 60–69 → 65, …, 110+ → 120 kg; height 159- → 150, 160–169 → 165, …,
190+ → 200 cm. The original group remains in `text_value`. Unknown groups stay
unmapped. These are approximations, and differ from AMSTEL's representatives,
particularly at open-ended groups. No birth date is inferred.

`MEDS_DEATH` uses the reported `dateofdeath`, once per patient/date even when
repeated across admissions. It is a date of death, not an exact death time.
The source provides ICU/MCU admission and discharge, not hospital boundaries.

### Clinical mappings

All 118 concepts mapped for 1.5.0 have native counterparts, with height and RDW
added from ricu. Numeric source selection and conversions follow the 1.5.0
mappings, traced to original items using the legacy dictionary and the curated
AMSTEL mappings distributed with reprodICU. In particular, the corrected kPa,
HbA1c, fractional saturation/hematocrit and device-volume conversions also
apply to the native release. Differences specific to the original format:

- A separate `-` tag makes a positive base-excess magnitude negative; an
  already-negative value stays negative.
- Native urine volumes are kept individually. The deduplication needed for
  AMSTEL's duplicated urine rows does not apply; bladder-irrigation output
  (`8767`, Spoelblaas Uit) is excluded.
- GCS maps the bedside items `6732/6734/6735` and `13077/13072/13066` using
  their different `valueid` encodings. Intubated verbal assessments set
  `gcs_unable`. Retrospective APACHE/NICE summary scores are not substituted
  for bedside assessments. RASS uses `5 - valueid`, preserving +4 through -5.
- Ventilation windows use ricu's `9328` (Beademen), `10740` (noninvasive) and
  `12635` (Tracheostoma), with their recorded endpoints. Like 1.5.0 and ricu,
  a tracheostomy counts as invasive support while in place. Airway intervals
  use the active tube/tracheostomy processes `12634/12635`. Ventilator modes
  and oxygen devices use list-item answers; a source answer with several
  OMOP targets emits one support level, preferring noninvasive, then invasive,
  then unspecified ventilator support.
- The four SOFA vasopressors use syringe-pump category `65`. The dose rate is
  formed from `dose`, `doseunit`, `doserateperkg` and `doserateunit`; `rate`
  describes fluid flow and is not substituted. Boluses and incomplete rates
  are excluded. Each source segment has a stable `record_id` from admission,
  order, item and endpoints, so rate changes sharing an order and overlapping
  pumps keep separate stops. Conversion uses only that admission's weight
  recorded at or before the segment. The 1.5.0 mapping allows a prior stay's
  weight; the native mapping does not.
- Antibiotics use the same systemic drug products as 1.5.0, including route
  restrictions. SDD/MRSA/research culture orders remain `screening`; only
  `diagnostic` sampling feeds suspected infection. SOFA and Sepsis-3 use the
  existing shared transformers, including the component-based SOFA-rise rule.
- Pressures recorded in mbar are converted to cmH2O with a factor of 1.019716;
  the 1.5.0 mappings approximate these units as equal.

As for 1.5.0, differential percentages are read from percentage items; they are
not reconstructed from absolute counts and white blood cells. Other drug rates,
drug durations and hospital outcomes are not mapped. No prothrombin-time-in-seconds
mapping is added for item `6789`, whose values in the source review underlying
the 1.5.0 configs were INR-like. All source rows remain available in extraction.

### References and validation

The implementation was checked against these source revisions:

- [AmsterdamUMCdb legacy table definitions and dictionary, `5422b94`](https://github.com/AmsterdamUMC/AmsterdamUMCdb/tree/5422b94dbaba6c1d9b7c301f059c425ca1fc13ce),
  including the official `amsterdamumcdb/sql/common/legacy/gcs.sql`.
- [ricu native source schema and concepts, `c0efac7`](https://github.com/eth-mds/ricu/tree/c0efac720dbe72caaf63b361b6978a24383835bf/inst/extdata/config),
  and its AUMC callbacks in `R/callback-itm.R`.
- [reprodICU native extraction, `1dfb0c2`](https://github.com/CUB-CORR/reprodICU/blob/1dfb0c2bf5ce020ecb3d9f863ff82530c583e974/src/reprodICU/helpers/A_extract/A_extract_umcdb.py)
  and its curated mappings in `mappings/umcdb/AMSTEL_data_mappings/`.

Shipped-config checks validate every table/mapping, column reference, numeric-ID
boundary and duplicate-selection invariant. `tests/datasets/test_aumc_legacy.py`
exercises synthetic native CSVs, timestamp reconstruction, demographic groups,
unit conversions, GCS/RASS, support classification, infusion stops and SOFA,
and culture/antibiotic pairing. No credentialed 1.0.2 data was available for a
full-data comparison against ricu or reprodICU.

## OMOP concept mappings (1.5.0)

The shared concepts in `configs/concepts/` are ricu-derived. Because AUMCdb is
read as OMOP, each mapping keys on the **OMOP `*_concept_id`** that AMSTEL
assigned to the corresponding AUMCdb item — taken from AMSTEL's Usagi mapping
files (`data/mappings/*.usagi.csv`). A `simple` mapping therefore matches codes
of the form `aumc//<table>//<concept_id>`, e.g. heart rate:

```yaml
type: simple
mappings:
  - pattern:
      table: measurement
      event: MEASUREMENT
      code: "(3027018|21490872)(//.*)?$"   # OMOP "Heart rate" concept_ids
    columns:
      numeric_value: col(numeric_value)
      text_value: col(text_value)
```

Each file's header comment documents the relevant OMOP target and, where
source-specific disambiguation is required, the corresponding AmsterdamUMCdb
item. For analytes with several targets or several source items mapped to the
same OMOP concept, mappings are restricted to the source representation needed
for that clinical concept.

### Coverage

Currently mapped (`simple`, from the OMOP `measurement` table): the
laboratory panels (blood gas, chemistry, haematology), vital signs, the core
respiratory numerics (SpO2, respiratory rate, FiO2) and urine output. Sex,
age, height, the ventilation windows, GCS, suspected infection, the vasopressor rates,
SOFA, AKI and Sepsis-3 are described below.

The measurements from mimic-code that AUMCdb records are mapped too: further
blood gas and differential values, NT-proBNP, anion gap, total protein,
D-dimer, enzymes, ventilator settings and CRRT settings. AMSTEL has no mapped
item for the alveolar-arterial gradient, total CO2, atypical lymphocytes,
immature granulocytes, globulin, thrombin time, RDW, indirect bilirubin,
spontaneous tidal volume, or the CRRT citrate, dialysate, heparin and current
goal values.

Respiratory support and the airway markers (`respiratory_support`,
`airway_start`, `airway_end`) come from `procedure_occurrence` (ventilator
modes) and `device_exposure` (oxygen devices, tubes and tracheostomies). On
AUMCdb 1.5.0 they select the listed items as intended. Whether a heat-moisture
exchanger (Kunstneus) always means a tracheostomy is still open.

#### Sex, age and height

AUMCdb records sex, an age group and an admission-year group per admission,
but no dates. AMSTEL's `person` row takes sex and birth year from the
patient's first admission (`insert_person.sql`):

- `patient_sex`: `gender_concept_id` 8532 (Vrouw) is `Female` and 8507 (Man)
  is `Male`. Any other gender is 0 and gives no event, unless AMSTEL's
  corrections set it to female because a procedure on the female genital
  system is recorded; ricu leaves these patients missing.
- `patient_age`: AMSTEL replaces each group by its midpoint (age 18-39 = 30,
  40-49 = 45, ..., 80+ = 85; admission years 2003-2009 = 2006, 2010-2016 =
  2013). The birth year is the first admission's year midpoint minus its age
  midpoint, with no month or day, and each admission (`visit_occurrence`)
  starts on 1 January of its year midpoint plus its time since the patient's
  first admission.
- `patient_height`: the admission height, which AMSTEL writes to `measurement`
  like the admission weight (`insert_stem_table_from_admissions.sql`): one row
  per admission at its start, with source value `height`, in cm. The value is
  AMSTEL's midpoint of the height group (159- = 155, 160-169 = 165, ..., 190+ =
  195); ricu uses 150 and 200 cm for the open-ended groups. Other body height
  items are not read.

The age is therefore a `derived` mapping: it joins `MEDS_BIRTH` to each
admission's `ICU_ADMISSION` and counts the years completed in between
(`completed_years`), capped at 90. The first admission gets its group's
midpoint and a later admission the midpoint plus the years since the first.
These are midpoints, not exact ages. ricu reads each admission's own age
group and maps 80+ to 90, so ages differ for 80+ and for later admissions in
another age group. A later admission in 2010-2016 after a first one in
2003-2009 is dated from 2013, which makes it 7 years older than the time
since the first admission gives.

#### Ventilation windows

`ventilation_start` and `ventilation_end` map ricu's aumc `mech_vent` items.
These are AUMCdb process items, each record with its own start and stop:

| Item | AMSTEL target | Level |
| --- | --- | --- |
| 9328 Beademen | `procedure_occurrence` 4230167 | invasive |
| 10740 Beademen non-invasief | `procedure_occurrence` 40486624 | noninvasive |
| 12635 Tracheostoma | `device_exposure` 4044008 | invasive |

As in ricu, a tracheostomy counts as invasive ventilation for as long as it
is in place, whether or not a ventilator is attached. The mappings select the
source value too: 40486624 also holds the NIV ventilator modes (which
`respiratory_support` reads) and CPAP orders, and 4044008 holds the retired
tracheostomy items and the O2 route list value, none of which ricu reads.

OMOP has no end event for a procedure. The CDM 5.4 table writes the stop as
`procedure_end` on the `PROCEDURE` event, so `ventilation_end` is dated by
it, and a record without a stop has no end. The tracheostomy's stop is its
`DEVICE_END`. `record_id` links a start to its end: the record's
`procedure_occurrence_id` or `device_exposure_id`. AMSTEL numbers the rows of
both tables from one sequence, so the IDs don't clash. Respiratory SOFA
pairs the markers with `ventilation_id_column: record_id` and no
`ventilation_window`. That is how ricu reads these windows: it uses them as
they are, with no 6-hour matching or 30-minute minimum length.

#### GCS and CNS SOFA

The GCS components are AUMCdb list items. AMSTEL leaves their
`value_as_number` empty and stores the answer as a LOINC `value_as_concept_id`
(the Dutch label is in `text_value`), so `gcs_eye`, `gcs_motor` and
`gcs_verbal` score the answer concept as ricu scores the labels. The old items
(6732, 6734, 6735) and the newer ones (13077, 13072, 13066) share these answer
concepts. A verbal "Geïntubeerd" is no verbal score: it sets `gcs_unable` to 1,
as ricu's `ett_gcs` does, and any verbal score sets it to 0. AUMCdb records no
GCS total, so `gcs` sums the current components (complex mapping, as for
MIMIC-IV) and `sofa_cns` scores it.

#### Suspected infection

`suspected_infection` pairs the start of sustained `antibiotics` treatment
(no gap over 24 h in the 72 h after a start, shortened by death: YAIB-cohorts'
`abx_cont`) with `body_fluid_sampling` (`AntibioticsWithCultureTransformer`, as
for MIMIC-IV and in YAIB-cohorts).

- `antibiotics`: `drug_exposure` starts of ricu's aumc `abx` items, by the
  drug concept IDs AMSTEL assigned. ricu's list has 68 numbers, but 34 of them
  are the items' record counts in AMSTEL's mapping file (e.g. 25776, the
  vancomycin total), not itemids. Like the MIMIC-IV mapping, it adds the
  antibacterials of the MIMIC-IV drug list that ricu's aumc list lacks
  (meropenem, imipenem, ceftazidime, clarithromycin, chloramphenicol,
  nitrofurantoin) and drops the eye and skin products ricu keeps (tobramycin
  and dexamethasone/gentamicin eye ointment, ofloxacin eye drops, silver
  sulfadiazine cream). Each start is an `administration` covered until its
  `drug_exposure` end.
- `body_fluid_sampling`: ricu's aumc `samp` items are culture orders
  (`procedureorderitems`), which AMSTEL writes to `measurement` without a value
  under culture concepts (blood, sputum, urine, throat, ...), dated at the
  order's registration. Each order is `diagnostic` or `screening` (below);
  `suspected_infection` pairs antibiotics with the diagnostic ones only
  (`sampling_levels: [diagnostic]`).

Selective digestive decontamination (SDD) is routine in AUMCdb. When it
starts, inventory cultures are taken (SDD Inventarisatiekweken afnemen, 3,101
orders), followed by twice-weekly surveillance cultures for the rest of the stay
(SDD-kweken afnemen, 10,483 orders, against 5,439 blood culture orders), and
intravenous cefotaxime is given for the first days. Those cultures are taken by
protocol, not on suspicion of infection, and so are the MRSA screening and the
research cultures of the COUrSe study. `body_fluid_sampling` keeps them as
`screening` (they share their culture concepts with diagnostic orders and are
told apart by source value), and unlike ricu `suspected_infection` does not
pair them. ricu does, so paired with the regimen's cefotaxime they date a
suspected infection at every SDD start and twice a week after; on AUMCdb
1.5.0, 23,435 suspected infections in 4,446 patients rested on SDD cultures
alone, and leaving them out lowers the patients with Sepsis-3 from 31% to 24%
of all patients (measured before suspicion required sustained treatment). The cefotaxime still counts as an antibiotic: it cannot be told
apart from treatment, and with a clinical culture it forms a suspected
infection as any antibiotic does. The SDD decontamination products are no
antibiotics here, as in ricu. Throat, nose, rectal and perineal cultures
outside SDD (a few hundred orders) are diagnostic.

#### Vasopressors and cardiovascular SOFA

`norepinephrine_rate`, `epinephrine_rate`, `dopamine_rate` and
`dobutamine_rate` map ricu's aumc items (7229, 6818, 7179, 7178) in syringe
pumps (ordercategory 2. Spuitpompen); epinephrine injections are boluses and
not read. OMOP has no rate field, so AMSTEL writes the dose rate into
`drug_exposure.sig` from a fixed template:

```text
<amount> <unit> @ <dose> <doseunit>[/kg]/<min|uur> [= <pump rate> <unit>]
```

On AUMCdb 1.5.0 every syringe-pump segment of these four drugs gives a dose in
mg per hour, not per kg, e.g. `4 mg @ 0.5 mg/uur = 6 ml/uur`.

The OMOP `drug_exposure` table config therefore keeps `sig` as an extension,
and the `vasopressor_infusion` mapping reads the dose and its unit with
`sig.str.extract(...)`. The rate concepts then convert it like every dataset's
(see the [vasopressor guide](../../docs/user_guide/vasopressor_events.md)): mg to
µg, per hour (uur) to per minute, and a rate not per kg divided by the admission
weight, as ricu (`aumc_rate_kg`) and AmsterdamUMCdb's own SOFA code do.
`patient_weight` is that admission weight: AMSTEL's midpoint of the weight group
(55 to 115 kg; ricu uses 50 and 120 kg for the open-ended groups). A segment takes
the latest admission weight before it, even that of an earlier admission. A
segment without a dose rate or with another unit is dropped, and one not per kg
without any earlier weight loses its rate but keeps its end. On AUMCdb 1.5.0 the
admission weight is missing for 3 to 7% of the segments of each drug.

Each drugitems row is one rate segment with its own start and stop. AMSTEL
drops the source `orderid`, so `drug_exposure_id` identifies the segment: its
start maps to the rate and its end to 0, with `drug_exposure_id` as their
`stream_id`, which `sofa_cardiovascular` links. A rate change ends one segment
and starts the next at the same time, which keeps the new rate; a second
pump overlapping the first keeps counting after the first one stops.
The vasopressor durations (`*_duration`) are not mapped.

#### SOFA

`sofa` sums the six components, all complex mappings as for MIMIC-IV. CNS and
cardiovascular SOFA are described above. The other four read:

- `sofa_respiratory`: PaO2 (ricu's items, kPa converted to mmHg), FiO2 and the
  ventilation windows, paired by `record_id`. FiO2 reads O2 concentratie, as
  ricu does, and also Zephyros O2i and O2 Volume, which the AUMCdb medical
  review kept; O2 Volume's values lie in the same % range.
- `sofa_coagulation`: platelets.
- `sofa_liver`: total bilirubin, converted from µmol/L.
- `sofa_renal`: creatinine, converted from µmol/L, and the 24-hour urine
  output. `urine_output` reads more urine items than ricu (indwelling
  catheter only), such as spontaneous voids, incontinence, suprapubic
  catheter, ureteral splints and nephrostomies. It leaves out the bladder irrigation output (Spoelblaas
  Uit), which holds the irrigation fluid too, and keeps one of the two copies
  AMSTEL writes of each urine row (see below).

With global concept limits enabled, FiO2 values outside 21–100 % are flagged
and set to null before respiratory SOFA pairs them with PaO2. In AUMCdb 1.5.0,
21 rows (20 patients) exceed the upper bound.

#### Acute kidney injury

`aki` combines `aki_creatinine` and `aki_urine_output`. The urine criterion
uses the admission weight-group midpoint in kg, or 75 kg where an admission has
no weight (as ricu-extensions), and the deduplicated urine volumes in mL. Serum
creatinine can supply a stage when urine coverage is missing.

#### Sepsis-3

`sepsis3` pairs `suspected_infection` with the SOFA components as for every
dataset: a rise of their sum of at least 2 points over the lowest so far in the
window from 48 hours before to 24 hours after a suspected infection (see the
Sepsis-3 section of the user guide).

AUMCdb has many Sepsis-3 onsets at the start of the ICU stay, also in ricu: YAIB
(van de Water et al., ICLR 2024, Fig. 7 and Table 14) finds an onset before the
6th ICU hour in 19.7% of AUMCdb stays, against 11.4% in MIMIC-IV, and 72% of
AUMCdb admissions are surgical. Prediction tasks exclude such onsets.

In AUMCdb blood pressure arrives every minute, well before blood gases,
ventilation and laboratory values, so the first totals of a stay often hold the
cardiovascular score alone and the total rises as the other components arrive.
A component first scored within the observation period (1 hour from the first
score) is part of the baseline, so these first scores raise nothing.

### Validation against ricu

The AUMC mappings were validated against `ricu` over the first 168 hours of
each ICU admission. Both pipelines ultimately originate from the same
AmsterdamUMCdb source data, but they consume different representations:
WeavEHR reads the AMSTEL-derived OMOP CDM export, whereas `ricu` reads the
legacy AmsterdamUMCdb tables directly. Consequently, discrepancies can arise
from the AMSTEL ETL or from differences in admission-relative timestamp
handling even when the concept mapping itself is correct.

For FiO2, respiratory rate, and oxygen saturation, the mappings were aligned
to the exact source items used by `ricu`:

- FiO2: item `12279`.
- Respiratory rate: items `8874` and `12266`.
- Oxygen saturation: items `6709`, `8903`, and `12311`; item `12311` is
  multiplied by 100 to reproduce the `ricu` conversion.

On first admissions, their relative coverage differences are `-0.002%`,
`-0.013%`, and `-0.017%`, respectively, and their mean relative value
differences are below 1%. The remaining aggregate coverage differences are
isolated to repeat admissions. In these admissions, the AMSTEL-derived OMOP
timestamps and the legacy `ricu` AUMC loading path differ in their treatment of
admission-relative time. No further concept-mapping adjustment is therefore
applied: filtering or altering these mappings would compensate for a
source/timestamp representation difference rather than correct a mapping
error.

The same repeat-admission timing difference explains the remaining >=1% value
differences for CRP, base excess, troponin T, and band-form neutrophils.

Urine output is a separate AMSTEL ETL case. AMSTEL writes every urine row
twice, because the unit `ml` occurs twice in its source-to-concept mapping;
the copies differ only in `measurement_id`. This produced the urine coverage
and value discrepancy of the validation. A second copy doubles every urine
sum, and renal SOFA grades the 24-hour volume, so `urine_output` now keeps
one row per subject, time, code and value. Albumin, fibrinogen, INR and MCV
rows are doubled too; their values are not summed, so they are left as they
are.

Neutrophils and lymphocytes are intentionally not considered fully reproduced
by the current `simple` mappings. The corresponding `ricu` concepts can use
the cross-concept `blood_cell_ratio` calculation with white blood cell count.
Implementing that dependency requires derived/complex concept logic and is
deferred rather than approximated in a simple mapping.

Per-item distributions on AUMCdb 1.5.0 showed values on the wrong scale in
several mappings. The corrections below mostly depart from `ricu`'s AUMC
definitions:

- Hematocrit: some values are already in %, so only fractions (values up to 1)
  are multiplied by 100.
- End-tidal CO2: the largest item, EtCO2 (%), is in % and is converted to mmHg
  with `ricu`'s factor of 7.6. Unlike `ricu`, values above 15 are kept as mmHg,
  because End Tidal CO2 % also holds mmHg values.
- HbA1c: the mmol/mol item is converted to %.
- Direct bilirubin: item `18361` (µmol/l) replaces item `6812`, whose values
  don't fit µmol/l.
- pO2 and pCO2: the kPa items are converted to mmHg.
- Prothrombin time: item `6789` is labelled seconds but mostly holds INR
  values, so the concept is not mapped (INR is mapped separately).

Not yet mapped / not cleanly mappable from OMOP:
- **Other infusion rates and durations** (`phenylephrine_rate`,
  `vasopressin_rate`, `*_duration`): readable from `drug_exposure.sig` like the
  four SOFA vasopressors above; pending.
- **Outcomes / length-of-stay**: derived from `visit_occurrence`/`death`; need
  `derived`/`complex` mappings.
- **RASS**: the item is a list item, so its `value_as_number` is empty and the
  current mapping yields no values. AMSTEL maps "+3 erg geagiteerd" and
  "+2 geagiteerd" to one answer concept, so the score has to come from the
  label (ricu reads its first two characters); pending.
- Admission type, other drug *presence* and microbiology results
  (`drug_exposure`/`specimen`): pending.
- **troponin_I**, **erythrocyte_distribution_width**, **totcal_CO2**: no
  approved AMSTEL target in AUMCdb.
- **prothrombine_time** (seconds): the only item holds INR values (see above).
