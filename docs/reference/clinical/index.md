# Clinical definitions

WeavEHR ships a handful of clinical scores and derived states as *complex*
concepts: Python transformers that combine other concepts over time. These
pages explain what each one computes, which knobs it has, and where it
deliberately differs from the implementations we learned from (mostly
[ricu](https://github.com/eth-mds/ricu), [mimic-code](https://github.com/MIT-LCP/mimic-code)
and [YAIB-cohorts](https://github.com/rvandewater/YAIB-cohorts)).

| Definition | Output concepts | What to check |
| --- | --- | --- |
| [GCS](gcs.md) | `gcs` | Component timing, recorded totals and correction flags |
| [SOFA](sofa.md) | `sofa` and six `sofa_*` components | Measurement alignment and expiry of pressor and ventilation states |
| [Sepsis-3](sepsis.md) | `suspected_infection`, `sepsis3` | Evidence of infection, confirmation time and SOFA baseline |
| [AKI](aki.md) | `aki`, `aki_creatinine`, `aki_urine_output` | Observed baseline, urine collection coverage and fallback weight |
| [Respiratory support](respiratory.md) | `respiratory_support`, `airway_start`, `airway_end` | Distinction between an airway and evidence of ventilation |

Consult the [concept catalogue](../concepts.md) for each release. Some sources
supply individual components without a mapping for the total.

## Interpreting the outputs

**Timing and missingness.** Scores are evaluated at input timestamps and
carry measurements forward for configurable windows. A missing input can
prevent a component assessment. Some scores impute missing components or
combine the available criteria. Check the rules on each method page.

**Sepsis labels are retrospective.** Sepsis onset is the first qualifying
SOFA rise within a suspected-infection window. The evidence confirming
infection can arrive after the reported onset. When using these labels as
prediction targets, account for when that evidence would have been available.

The `subject_id` these scores partition by is whatever the dataset mapping
defines; in eICU that is a hospital admission, not an ICU stay. None of the
scores reset at ICU admission on their own (see
[identity and time](../dataset-notes.md)).

## Precision at score cutoffs

Windowed transformers round their numeric inputs to six significant digits and
calculate in 64-bit floating point. For AKI and SOFA, a calculated value within
`1e-9` of a cutoff relative to its magnitude counts as equal. A creatinine rise
from 1.0 to 1.3 mg/dL therefore meets the inclusive 0.3 cutoff, while a urine
rate of exactly 0.5 mL/kg/h stays outside the strict six-hour AKI criterion.
For a cutoff on a computed grid value, use the operator from
`weavehr.steps.concept.transformer.threshold`, for example
`threshold.greater_equal(rise, 0.3)`. The YAML comparison callbacks use exact
operators. The rounding applies only inside the transformer.
