# Suspected infection and Sepsis-3

`suspected_infection` is the shared output concept. Each dataset's
`suspected_infection.yml` selects its evidence rule, as YAIB-cohorts does
([sepsis.R at 74ac699](https://github.com/rvandewater/YAIB-cohorts/blob/74ac699f5d4117613f9c48bdc4e0852099c42e19/R/sepsis.R)):
sustained antibiotic treatment paired with body-fluid sampling for MIMIC-IV and
AUMCdb (`si_mode = "and"`), or sustained antibiotic treatment alone for eICU and
HiRID (`si_mode = "abx"`).

MIMIC-III also pairs antibiotics with cultures. Its mapping omits
`antibiotic_window` and accepts individual antibiotic events. Check
[coverage](../concepts.md) separately for suspicion and onset.

## Evidence of infection

`AntibioticsWithCultureTransformer` pairs antibiotic treatment with body-fluid sampling:
sampling follows antibiotics within 24 hours, or antibiotics follow sampling
within 72 hours. The earlier event dates the suspicion. Both boundaries are
inclusive; positive culture results are not required. With
`kwargs.antibiotic_window`, only the starts of sustained treatment pair, as
`SustainedAntibioticsTransformer` dates them (below, with `kwargs.max_gap` and
the optional `death` events); without it every antibiotic pairs, as in ricu's
`susp_inf`. The MIMIC-IV and AUMCdb mappings set `antibiotic_window: 72h` and
`max_gap: 24h`, YAIB's `abx_cont`.

`antibiotics` tells an `order` (a prescription, from its start) from an
`administration` (an infusion or a charted administration).
`kwargs.antibiotic_levels` keeps only the antibiotics with one of the listed
levels; by default every antibiotic counts. The MIMIC-IV mapping sets
`antibiotic_levels: [administration]`: as YAIB's `abx_duration`, its treatment
is the antibiotic infusions (`inputevents`, with their end), not the
prescriptions, which also reach back before the ICU stay.

`body_fluid_sampling` can tell cultures taken on suspicion of infection
(`diagnostic`) from cultures taken by protocol (`screening`, e.g. surveillance
or research cultures); a mapping that does not tell them apart sets no level.
`kwargs.sampling_levels` keeps only the cultures with one of the listed levels;
by default every culture counts, as in ricu. The AUMCdb mapping sets
`sampling_levels: [diagnostic]`, leaving out its selective digestive
decontamination (SDD) surveillance, MRSA screening and research cultures; see
the AUMCdb README.

## Sepsis-3 onset

`sepsis3` assesses **every** suspected-infection window independently. Within
the inclusive interval from 48 hours before suspicion to 24 hours after it,
the first observed SOFA rise of at least `kwargs.sofa_increase` (default: 2)
above the running minimum produces an onset event. An elevated first score
alone does not qualify, and observations outside that window do not establish
its baseline.

Several windows can produce several events for the same patient. Overlapping
windows can produce identical onset timestamps; `Sepsis3Transformer` collapses
these copies by `subject_id` and `time` after assessing every window. Later
distinct onsets are retained. Selecting a first onset per patient or episode
belongs downstream; the transformer no longer takes an `infection_window`
selector. This deliberately differs from ricu's default selection of only its
first infection window, as YAIB-cohorts uses it. That default matches the design
of the Sepsis-3 validation, which took the first episode of suspected infection
per encounter
([Seymour et al., JAMA 2016](https://pmc.ncbi.nlm.nih.gov/articles/PMC5433435)).
Restricted to the first window, a patient whose first suspected infection leads
to no SOFA rise has no Sepsis-3 event, even if a later infection leads to
sepsis; here, every suspected infection can.
Pairing, window lengths and the cumulative-minimum baseline follow
[ricu at c0efac7](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/R/callback-sep3.R).

## Baseline and observation period

The mapping lists the SOFA components, not the `sofa` total. Each takes its
worst score in `[t - kwargs.sofa_window, t]` (default 24 hours) at the times the
total is evaluated, as `SofaTransformer` sums them, and the rise is measured on
their sum.

A component without a score in its SOFA window counts 0, as in the SOFA total,
but only once the patient has been observed long enough to have it recorded.
Observation starts at the patient's first SOFA score, also before the ICU, and
`kwargs.observation_period` (default 1 hour) sets how long it must have lasted:

- A component first scored within the observation period takes that score at
  the times before it, so the order in which organs are first recorded raises
  nothing.
- A component first scored after it counts 0 until then, so its first abnormal
  score is a rise. So is a score that returns after expiring from its SOFA
  window.
- A change in a scored component counts at any time.

Observation starts again at the first score after `kwargs.observation_gap`
(default 72 hours) without any; an ICU admission alone does not start it.

For example, cardiovascular SOFA 1 at minute 2, CNS SOFA 1 at minute 15 and
respiratory SOFA 2 at minute 40 of a patient's first scores raise nothing, and a
first coagulation SOFA 2 at hour 7 is a rise of 2. Counting every unscored
component 0 from the start (`observation_period: 0h`, as the SOFA total does)
would date an onset at minute 40, from the order of charting alone. ricu
evaluates the total on an hourly grid from the ICU admission, so the first hour
of a stay is its baseline; the observation period has no hour boundaries and
counts time observed before the ICU.

```yaml
type: complex
concept_transformer: weavehr.steps.concept.transformer.sepsis.Sepsis3Transformer
concepts:
  - suspected_infection.1.0.0
  - sofa_respiratory.1.0.0
  - sofa_coagulation.1.0.0
  - sofa_liver.1.0.0
  - sofa_cardiovascular.1.0.0
  - sofa_cns.1.0.0
  - sofa_renal.1.0.0
kwargs:
  observation_period: 1h  # the default
  observation_gap: 72h  # the default
```

The shipped mappings (MIMIC-IV, eICU-CRD, HiRID, AUMCdb and the demos that
inherit them) use the defaults. Use one setting for every dataset that is
compared.

## Source mappings

The MIMIC-IV antibiotic mapping extends ricu's prescription regex with
ceftriaxone, meropenem and linezolid, which also appear in
[mimic-code at 303d26c](https://github.com/MIT-LCP/mimic-code/blob/303d26c623dcc9c49cc0f204468d4acc2f063797/mimic-iv/concepts/medication/antibiotic.sql),
plus ertapenem, imipenem and daptomycin. Its prescription exclusions follow
mimic-code: `BASE` records, eye/ear and topical routes, and drug names containing
`cream`, `gel`, `ophth oint` or `desensitization` are excluded. Prescriptions
without a recorded route or drug type do not qualify. Drug-name exclusions inspect
the original prescription code. Prescription markers (`order`) use the prescribed treatment
start and end the coverage at the prescribed stop; infusion markers
(`administration`) use the infusion start and end at the infusion end. MIMIC-IV 3.1
and demo 2.2 inherit these mappings.

The AUMCdb antibiotic mapping selects ricu's aumc antibiotic items by their OMOP
drug concepts, adds the antibacterials of the MIMIC-IV list that ricu lacks for
AUMCdb (meropenem, imipenem, ceftazidime, clarithromycin, chloramphenicol,
nitrofurantoin) and, like the MIMIC-IV mapping, excludes eye and skin products.
Markers (`administration`) use the administration start and end the coverage at
the administration end. Body-fluid sampling is ricu's culture
orders, dated at their registration. As in ricu, SDD surveillance cultures and the
intravenous cefotaxime of the SDD regimen count; see the AUMCdb README.

The eICU antibiotic inputs follow the drug selection and binary markers in
[YAIB-cohorts at 74ac699](https://github.com/rvandewater/YAIB-cohorts/blob/74ac699f5d4117613f9c48bdc4e0852099c42e19/ricu-extensions/configs/medications/concept-dict.json).
Medication markers use `prescribed_start`; infusion observations use their
recorded timestamps. Prescription starts and ends are native datetimes from
extraction and are used directly. Medication rows with missing starts are
excluded from antibiotic output; the original orders remain in extraction.
Both emit `numeric_value: 1`, including zero-rate infusion
observations as in the reference. Neither retains `stay_id`. Both mappings supply a
common `coverage_end` extension: the prescribed stop for medication (`order`), or
one minute after an infusion observation (`administration`). Infusion rates are not used to infer longer
coverage. eICU demo 2.0 inherits these mappings.

## Sustained treatment

For eICU, `suspected_infection` selects `SustainedAntibioticsTransformer`, following
[YAIB's continuity callback at 74ac699](https://github.com/rvandewater/YAIB-cohorts/blob/74ac699f5d4117613f9c48bdc4e0852099c42e19/ricu-extensions/callbacks/callback-sepsis.R).
Each antibiotic start is assessed over the following `kwargs.antibiotic_window`
(default: 72h). Every gap, including the final gap to the horizon, must be at most
`kwargs.max_gap` (default: 24h). Thus a single prescription covering exactly 48h
can qualify. Duplicate starts use the latest prescribed end unless any end is
missing; in that case the collapsed end is missing. Overlapping prescriptions
use the cumulative latest end. Recorded ends, including ends before the start,
are used without clamping. A missing end invalidates every window containing
that row, even if another interval covers the entire window. This preserves
YAIB's conservative handling of missing durations. Treatment is grouped by
`subject_id`, which identifies a hospital
admission in eICU. All available antibiotic records can contribute, including
across ICU stays or outside ICU admission/discharge times. This intentionally
extends YAIB's ICU-stay scope; complete ward treatment records may be unavailable.

The transformer requires a `coverage_end` extension column, independently
of the original source tables or fields. Coverage ends are naive ISO datetime
strings. Invalid non-null ends fail rather than silently removing
suspected-infection events. The dataset mapping defines each source's coverage.
The antibiotic window must be a positive Polars temporal duration string and
the maximum gap must be non-negative. Index-count units (`i`) are not supported;
invalid values fail at construction. All three sepsis-related transformers
reject unknown parameters at construction.
The eICU mapping reads `MEDS_DEATH` directly from the extracted `patient` table. Any recorded
death shortens the horizon and excludes antibiotics starting after death. This
intentionally extends YAIB's ICU-death exception to deaths after ICU discharge.
Death applies across the subject's hospital admission. Missing death events leave the full horizon.
Live discharge does not shorten it. No culture pairing is required
by this transformer. Every qualifying start feeds the existing `sepsis3` SOFA-rise rule;
YAIB's additional cohort and prediction-label rules are not applied.
The MIMIC-IV mapping reads `MEDS_DEATH` from `patients`, the AUMCdb mapping from `death`. eICU demo
inherits both mappings. Calculations retain continuous timestamps rather than
reproducing ricu's time-grid rounding.

HiRID records no microbiology, so ricu has no HiRID body-fluid sampling and
HiRID uses the same transformer and parameters, as YAIB-cohorts does
(`si_mode = "abx"`). Each record of one of ricu's HiRID antibiotics is a marker
covering one minute, YAIB's window for a HiRID record, so treatment is sustained
while records are at most `max_gap` apart. The HiRID mapping reads `MEDS_DEATH`
directly from `general`. Extraction places this event at the end of monitoring
of a patient discharged dead. A HiRID subject is one ICU admission.

For the missing eICU death events described in
[issue #84](https://github.com/aidh-ms/WeavEHR/issues/84), we use the earliest
recorded death timestamp. ICU discharge is eligible when `unitdischargestatus`
is `Expired`; hospital discharge is eligible when `hospitaldischargestatus` is
`Expired`. `min` selects the earliest non-null death timestamp within each row,
then `first_distinct(subject_id, order_by=[time, stay_id])` retains exactly one event per MEDS
subject, using the lowest ICU stay ID to break equal-time ties. In eICU the MEDS
subject is a hospital admission (`patienthealthsystemstayid`), so several ICU
stays share one death event. Death events have no numeric measurement value.
eICU demo inherits this extraction. Existing extractions need rerunning to expose it.

## Interpretation

These are retrospective labels. The culture, antibiotic or sustained treatment
confirming suspicion can occur after the reported onset. Calculations use continuous timestamps
and patient timelines. Partial SOFA scores and changes in measurement coverage
can affect the apparent rise; no additional SOFA completeness or washout rule
is applied here.
