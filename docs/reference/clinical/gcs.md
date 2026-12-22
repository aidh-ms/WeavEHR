# Glasgow Coma Scale

`gcs` is the total score reconstructed from the three components, with a
recorded total used where the source charted one, and an optional correction
to 15 for patients who cannot be assessed verbally. It is computed by
`GcsTransformer` in
[`gcs.py`](https://github.com/aidh-ms/WeavEHR/blob/main/src/weavehr/steps/concept/transformer/gcs.py).

## Inputs and parameters

| Input concept | Role |
| --- | --- |
| `gcs_eye`, `gcs_motor`, `gcs_verbal` | Components carried forward for `window` |
| `gcs_total` | Recorded total used at its own timestamp |
| `gcs_unable` | A value of `1` sets the total to 15 and `0` clears the correction |

`kwargs.window` defaults to six hours, including the boundary.
`kwargs.gcs_unable_window` defaults to that same duration. A mapping can
set the flag's duration independently.

## How the total is formed

At every numeric component or recorded-total observation, the transformer
takes the latest value of each input within `window` and emits a total:

1. If the latest `gcs_unable` flag is `1`, the total is **15**, whatever the
   components or recorded total say.
2. Otherwise, if a `gcs_total` was recorded at this exact timestamp, that
   value is used.
3. Otherwise the total is the sum of the current components, with a missing
   component imputed at its normal maximum (eye 4, motor 6, verbal 5).

A recorded total only wins at its own timestamp; a component measured later
reconstructs the total again from the components. MIMIC-IV has no
recorded-total mapping, so its totals are always reconstructed. Downstream,
CNS SOFA consumes `gcs` with its own one-hour window.

| Situation | Rule |
| --- | --- |
| Two values of one input at the same timestamp | Minimum (for `gcs_unable`, `1` wins over `0`) |
| Null or non-finite value | Ignored: it neither refreshes the carried value nor triggers an assessment |
| Only a flag arrives, or a value expires | No assessment; the flag or expiry takes effect at the next numeric input |
| Patient with no numeric GCS at all | No `gcs` timeline; total SOFA then treats CNS as 0 |

## The correction flag

`gcs_unable` is a separate boolean concept so that each dataset can decide
what "unable to assess" means. The dataset mapping must supply both the `1`
events and the `0` events that clear them: component measurements never
clear the flag on their own. Datasets without a `gcs_unable` mapping get the
plain calculation.

MIMIC-IV maps verbal item 223900 to 1 for `No Response-ETT`, including entries
without a numeric verbal value, and to 0 for other numeric verbal assessments.
Other null-valued entries produce no flag. `gcs_verbal` keeps the original
numeric value and text, including verbal 1 or null. MIMIC-IV 3.1 and the 2.2
demo inherit this mapping. AUMCdb maps the verbal answer "Geïntubeerd" to 1
and every verbal score to 0; there, `gcs_eye`, `gcs_motor` and `gcs_verbal`
score the list answers from their OMOP answer concepts, because the OMOP
export carries no numeric GCS value. No correction mapping is currently
supplied for eICU; RASS and ventilation status are not interpreted by
`GcsTransformer`.

MIMIC-III uses items 723 and 223900 for the flag and item 198 for recorded
totals. HiRID uses the [ventilation code](sofa.md#respiratory-sofa-ventilation-state)
and a 12-hour flag window. Check the [catalogue](../concepts.md) for the
individual inputs and their source mappings.

## Compared with the references

| Rule | ricu | mimic-code | WeavEHR |
| --- | --- | --- | --- |
| Component carry-forward | 6h, on an hourly grid ([callback-cncpt.R#L362](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/R/callback-cncpt.R#L362)) | — | 6h, at source timestamps |
| Missing component | Normal maximum | — | Normal maximum |
| Recorded total vs. components | Any still-current recorded total is preferred | — | Recorded total wins only at its own timestamp |
| ETT correction | Total set to 15 | Total set to 15 ([gcs.sql#L66](https://github.com/MIT-LCP/mimic-code/blob/303d26c623dcc9c49cc0f204468d4acc2f063797/mimic-iv/concepts/measurement/gcs.sql#L66)) | Total set to 15 while the latest flag within its configured window is `1` |
| Flag propagation | One-minute windows expanded onto the grid ([concept-dict.json#L2696](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/inst/extdata/config/concept-dict.json#L2696)) | — | Latest flag carried for the configured window (default 6h) |
| Charted verbal value under ETT | Kept as charted ([concept-dict.json#L6603](https://github.com/eth-mds/ricu/blob/c0efac720dbe72caaf63b361b6978a24383835bf/inst/extdata/config/concept-dict.json#L6603)) | — | Kept as charted |

`gcs_total` and `gcs_unable` keep source-table provenance; the computed `gcs`
keeps dataset provenance. If you change any of these mappings, rerun GCS and
everything downstream of it (CNS SOFA, total SOFA, sepsis).
