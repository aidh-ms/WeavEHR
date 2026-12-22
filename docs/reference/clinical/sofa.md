# SOFA

Six organ sub-scores (`sofa_respiratory`, `sofa_coagulation`, `sofa_liver`,
`sofa_cardiovascular`, `sofa_cns`, `sofa_renal`) and their total `sofa`, from
[`sofa.py`](https://github.com/aidh-ms/WeavEHR/blob/main/src/weavehr/steps/concept/transformer/sofa.py).
The thresholds are the standard ones and follow ricu; the timing is our own.
Each component is re-evaluated at every one of its input events, using the
latest value of each input within an alignment window, and emits nothing when
none of its inputs is currently known.

## Thresholds

| Component | Inputs (unit) | 1 | 2 | 3 | 4 |
| --- | --- | --- | --- | --- | --- |
| Respiratory | PaO₂ (mmHg) / FiO₂ (%) × 100, ventilation state | < 400 | < 300 | < 200 and ventilated | < 100 and ventilated |
| Coagulation | Platelets (10³/µL) | < 150 | < 100 | < 50 | < 20 |
| Liver | Bilirubin (mg/dL) | ≥ 1.2 | ≥ 2.0 | ≥ 6.0 | ≥ 12.0 |
| Cardiovascular | MAP (mmHg); dopamine, dobutamine, epinephrine, norepinephrine (µg/kg/min) | MAP < 70 | dopamine ≤ 5 or any dobutamine | dopamine > 5 or epinephrine ≤ 0.1 or norepinephrine ≤ 0.1 | dopamine > 15 or epinephrine > 0.1 or norepinephrine > 0.1 |
| CNS | `gcs` | < 15 | < 13 | < 10 | < 6 |
| Renal | Creatinine (mg/dL); urine output (mL over 24h) | creatinine ≥ 1.2 | ≥ 2.0 | ≥ 3.5 or urine < 500 | ≥ 5.0 or urine < 200 |

Renal takes the worse of its two criteria. Respiratory degrades to the
ventilation-independent tiers (at most 2) when ventilation status is unknown,
which mirrors ricu's `is_true(pafi < x & vent)` with a missing `vent`.
Respiratory emits no score unless both PaO₂ and FiO₂ are current; a missing
FiO₂ is not assumed to be 21%.

## Timing

| Parameter (`kwargs`) | Default | Applies to |
| --- | --- | --- |
| `window` | `1h` (`2h` for respiratory) | How long a point measurement stays current, boundary inclusive |
| `pressor_window` | `48h` (eICU mapping: `6h`) | Fallback expiry of a vasopressor rate with no recorded stop |
| `ventilation_window` | `null` (MIMIC-III and eICU `6h`, HiRID `12h`) | Fallback expiry of ventilation with no recorded end |
| `ventilation_id_column` | `orderid` | Native column that links a ventilation start to its end |
| `urine_output_gap` | `24h` | Largest recording gap across which a urine stream is still continuous |
| `window` on `sofa` | `24h` | Total SOFA sums each component's worst score in `[t − 24h, t]` |

Urine output is a trailing 24-hour sum, recomputed at every urine or
creatinine event; a window is only graded when it was observed end to end
and its stream has not broken (see `SegmentedRollingSum`). A recorded 0 is
anuria; an unobserved window contributes nothing.

Total SOFA is evaluated at component event timestamps and treats a component
with no score in its 24-hour window as 0. It does not track how old the raw
inputs behind a component score are, and no event is created merely because
a score expires.

| Situation | Rule |
| --- | --- |
| Two values of one input at the same timestamp | The worse one: max for creatinine, bilirubin, FiO₂; min for platelets, MAP, GCS, PaO₂; urine volumes are summed; pressors and ventilation follow the episode rules below |
| `NaN` or ±infinity | Ignored for assessment, carry-forward and urine coverage; the mapped concept itself keeps the row |
| Finite 0 | A real value (anuria, a stopped pressor) |
| Later measurement | Replaces the carried value as usual |

A null urine volume restarts the observation window. Renal SOFA counts a
volume in full when charted. [Urine-output AKI](aki.md#urine-output-criterion)
allocates it across the interval since the last record.

## Cardiovascular SOFA

`sofa_cardiovascular` reassesses at every MAP or pressor input event, including
recorded stops. It uses the **latest MAP within one hour**, rather than the
worst MAP in that hour. The `window` mapping argument controls this lookback.

Pressor rates have a separate `pressor_window` timeout. The rate concepts are
[state streams](../../user_guide/concepts.md#state-streams): within each dataset, patient, stay and drug, their
`stream_id` values identify independent infusions across rate changes, and a zero
stops only its matching infusion. A subsequent positive rate restarts it; a positive
rate at the same timestamp as a zero takes precedence. Concurrent infusions contribute their
**maximum rate**,
not their sum, following the overlap aggregation in
[ricu at c0efac7](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/R/callback-cncpt.R#L486)
and [mimic-code at 303d26c](https://github.com/MIT-LCP/mimic-code/blob/303d26c623dcc9c49cc0f204468d4acc2f063797/mimic-iv/concepts/score/sofa.sql#L140).
This does not reproduce their time grids, and the component does not apply
ricu's separate minimum administration duration of one hour.

A linked infusion with a matching zero-rate stop is retained until that stop,
even if its duration exceeds `pressor_window`. When a matching stop is absent,
the latest rate remains current through `last_record_time + pressor_window`,
inclusive. Each new numeric rate refreshes its own stream's timeout. An explicit unknown rate ends that state.
Events for other drugs do not refresh it. Without an infusion identifier, observations
form one stream per patient/stay/drug and always use the timeout, including when
a later stop is recorded. A stop without identity cannot stop an identified
infusion. A newly observed stay prevents rates from the previous stay carrying
into its assessments; this cannot detect a stay change absent from all inputs.

Timeout makes a rate unknown at the next input event; it does not generate an
event at the timeout itself. A recorded stop or zero rate is observed, whereas
expiry is missing information. No component score is emitted when all inputs
are unknown. With a current normal MAP, an expired pressor can yield a component
score of zero. Total SOFA still uses each component's worst emitted score over
its own trailing 24-hour window.

### Choice of pressor timeouts

These configurable defaults came from a review of public demos, before
the switch to [infusion events](../../user_guide/vasopressor_events.md).
They have not been clinically validated.

- **MIMIC-IV** uses 48 hours as a fallback above the durations of linked
  episodes in the [2.2 demo](https://physionet.org/content/mimic-iv-demo/2.2/).
  The review grouped `inputevents` by stay and `linkorderid`, treating
  simultaneous stops and restarts as continuation. Linked episodes with
  known ends cannot validate the timeout for missing stops.
- **eICU** uses six hours based on gaps after positive per-kilogram rates
  within a stay and drug name in the [2.0 demo](https://physionet.org/content/eicu-crd-demo/2.0/).
  A gap can contain a stop or restart. The review predated conversion of
  rates reported per minute without weight normalisation.
- **AUMCdb** segments use their recorded stops. **HiRID** rates hold until
  the next infusion record or an explicit stop or unknown value. Both use a
  48-hour fallback. HiRID omits dopamine from the component inputs.

## Respiratory SOFA ventilation state

Respiratory SOFA consumes `ventilation_start` and `ventilation_end` markers.
It combines them into 1/0 events only inside the transformer and uses `ActiveState`
to align ventilation with the gas measurements. No intermediate state concept is written.
Gas alignment defaults to **two hours**, following
[ricu's default matching window](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/R/callback-cncpt.R#L192).
The latest PaO₂ and FiO₂ must each be within that window; no score is emitted
without both, and missing FiO₂ is not replaced with 21%. Assessments still use
the input event timestamps rather than ricu's hourly grid. Scoring thresholds
and ventilation-state rules are unchanged.

The MIMIC-IV mappings select procedure items 225792 and 225794, preserving native
`orderid` and `stay_id` to pair each procedure's start and end. Both markers carry
the ventilation level in the code: `ventilation_start//invasive` (225792) or
`ventilation_start//noninvasive` (225794), and likewise for `ventilation_end`.
Respiratory SOFA does not use the level, so noninvasive ventilation counts as
ventilated.

The eICU mappings treat each recorded sign of ventilation as a start marker:

- the episode start in `respiratoryCare` (`ventstartoffset`); a zero offset means
  "not recorded" and is dropped during extraction, and repeated reports of the
  same start within a stay become one marker;
- `RT Vent On/Off` charted as `Start` or `Continued`;
- `O2 Device` charted as `Ventilator`, `Bi-PAP` or `CPAP`;
- the nurse-charted `O2 Admin Device` (free text) naming a ventilator (`ventilator`,
  `vent`, or a tracheostomy on a ventilator such as `trach to vent`) or BiPAP,
  CPAP or NIV; `venturi mask` does not count;
- positive ventilator settings (`PEEP`, `PEEP/CPAP`, `CPAP`, `Pressure Control`,
  `Pressure Support`, `Tidal Volume (set)`, `Vent Rate`) and measurements
  (`Exhaled MV`, `Exhaled TV (patient)`, `Exhaled TV (machine)`,
  `Mean Airway Pressure`, `Peak Insp. Pressure`, `Plateau Pressure`, `B1: IPAP`,
  `B2: EPAP`).

End markers are `RT Vent On/Off` charted as `Off` or `Suspended` and the episode
end in `respiratoryCare` (`ventendoffset`, zero dropped). Text values match
regardless of case. Prior episodes recorded in `respiratoryCare`
(`priorventstartoffset`, `priorventendoffset`) are not used. The markers preserve
`stay_id`; they have no shared episode identifier and no level, so their codes
stay `ventilation_start` and `ventilation_end`.

ricu at c0efac7
([`vent_start`](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/inst/extdata/config/concept-dict.json#L6498),
[`vent_end`](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/inst/extdata/config/concept-dict.json#L6411))
also uses the prior episodes, every row in the `respFlowPtVentData` category and
any value `off` or `Suspended`. The WeavEHR selection is deliberately narrower:
patient observations such as `RR (patient)` and `SaO2`, FiO2 and oxygen flow
settings, and oxygen devices other than ventilators, BiPAP and CPAP (including
high-flow nasal cannula) are not evidence of ventilation.

An end stops its matching episode; overlapping identified episodes keep ventilation
on until all have ended. Identifiers are scoped to patient and stay. A new stay
observed in any input prevents ventilation from the old stay carrying into that
assessment; a stay change absent from all inputs cannot be detected.

`kwargs.ventilation_window` sets fallback expiry after the latest start/update.
A linked recorded end confirms the episode until that end, even beyond the timeout;
unidentified observations always use the configured fallback. Its boundary is
inclusive. Expiry is evaluated at the next input event; it creates no timestamp.
The default is `null` (no forced expiry), preserving the previous default until a
ventilation-specific timeout is agreed. `kwargs.ventilation_id_column` can select
a native linking field other than the default `orderid`.

The eICU mapping sets `ventilation_window: 6h`, so each start marker keeps
ventilation on for six hours unless an end stops it first. This matches the
six hours within which
[ricu's `vent_ind`](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/R/callback-cncpt.R#L280)
matches a start to the next end; ricu's additional minimum duration of 30 minutes
is not applied. MIMIC-IV links procedure episodes by `orderid` and leaves
the fallback unset. MIMIC-III uses a six-hour fallback.

The AUMCdb mappings select ricu's `mech_vent` process items: Beademen and
Tracheostoma (invasive) and Beademen non-invasief (noninvasive), each record
with its own start and stop. The markers carry `record_id`, the record's
`procedure_occurrence_id` or `device_exposure_id`, and the AUMCdb mapping
sets `ventilation_id_column: record_id` with no fallback expiry, as ricu
uses these windows as they are. See the AUMCdb README.

HiRID's ventilation comes from the charted airway code (variableid 15001552,
"Ventilator Airway Code" in the HiRID-ICU-Benchmark variable reference), ricu's
only HiRID source of `mech_vent`. As in ricu, codes 1-2 start invasive and 3-6
noninvasive ventilation; any other charted code is an end. The benchmark's
ventilation endpoint reads 3-6 as no airway instead, and the code labels are not
checked yet (see the HiRID README). Each code holds until the next one, and the
HiRID mapping sets `ventilation_window: 12h`. ricu's `hirid_vent` holds a code
until the next one if that is at most 12 hours later and otherwise for four
hours, so the two agree between codes charted up to 12 hours apart, but the last
code of a run is held for up to 12 hours rather than four. The same codes supply
HiRID's `gcs_unable` (ricu's `ett_gcs`): 1 for invasive ventilation, 0 for any
other code. Its `gcs` mapping sets `gcs_unable_window: 12h`, so the correction
holds as long as ventilation does here, and a sedated GCS is not scored while
respiratory SOFA counts the patient as invasively ventilated.

## Compared with the references

| Rule | ricu / mimic-code | WeavEHR |
| --- | --- | --- |
| Time grid | Hourly resampling | Source timestamps; measurements carried for `window` |
| Thresholds | As tabled above | Identical |
| Concurrent pressor infusions | Maximum rate | Maximum rate |
| Minimum pressor duration | 1h (ricu) | Not applied |
| Total SOFA window | Worst of each component over 24h, left boundary inclusive (`sofa_score`) | Same, measured from component events |

Provenance for these rules is pinned in [sources and credit](../sources.md).
