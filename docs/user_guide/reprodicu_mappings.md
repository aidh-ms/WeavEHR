# reprodICU mappings

Use the [coverage table](reprodicu_coverage.md) to look up a measurement, its WeavEHR concept and the datasets that map it. It covers the five upstream measurement dictionaries and lists the additional medication, microbiology, encounter, procedure and device concepts. The source is [reprodICU at 1dfb0c2](https://github.com/CUB-CORR/reprodICU/tree/1dfb0c2bf5ce020ecb3d9f863ff82530c583e974/src/reprodICU).

Direct mappings select a table, event, source code and, for measurements, a compatible unit. Row-level mappings can also convert units, parse a charted value or look up a source label in a fixed dictionary. A recorded ventilator setting and a measured value have separate concepts. Blood and urine specimens can also have separate concepts. A single entry can support both a broad concept and a more specific one, such as gastric and nasogastric drainage. Summing both would count the same volume twice.

Diagnosis and procedure mappings keep the original ICD code and revision. The optional `crosswalk_code` holds the other revision when the corresponding directional reprodICU table supplies one identifiable target. ICD-10 diagnoses also expose the chapter, subchapter and APACHE diagnosis group where the dictionary has a match. MIMIC categorical events include care site, insurance, marital status, religion, note type, DRG and antibiotic susceptibility. The [coverage table](reprodicu_coverage.md#other-event-mappings) identifies the source releases for each.

Medication mappings retain the source event so that a consumer can select administrations, infusions or orders. A documented fluid class describes the recorded product. Inferring an additional carrier volume requires further evidence. Recorded severity scores retain the time supplied by the source. A stay-level score with unknown availability should be used as a stay-level observation.

## Measurements that need more than a row

| Upstream result | Evidence needed |
| --- | --- |
| Confusion Assessment Method (CAM-ICU) | For eICU, match the delirium result to its assessment scale. MIMIC-III and MIMIC-IV combine acute change/fluctuation, inattention, disorganized thinking and level of consciousness. The MIMIC-III item 999999 is synthetic. AmsterdamUMCdb supplies the final result directly. Its unmapped list item survives in OMOP as an observation with the original item name and Dutch answer. SICdb lists the variable in its reference but reports no recorded values upstream. |
| Fluid balance | Align intake and output over the same period. Distinguish interval amounts, cumulative counters, counter resets, totals, and overlapping drain or urine subcategories. |
| Uncharted intake, infusion and carrier volumes | In HiRID, reconcile the input balance counter with charted fluids and medications. In SICdb, identify a carrier using case and infusion start/end or an explicit link. For multi-ingredient infusions, count the volume once. |
| Urine volume or rate reconstructed from multiple records | A rate needs an interval, and a running counter needs reset handling. WeavEHR already estimates HiRID urine volume from 10020000 over the preceding interval with a 12-hour cap. Its total-output counter 30005110 represents a separate source signal. |
| Differential percentages derived from absolute counts | Basophils, eosinophils, lymphocytes, monocytes, neutrophils, bands and segmented neutrophils need the corresponding leukocyte count. Reticulocytes need the erythrocyte count. Preserve specimen and collection-time alignment. Recorded percentages can be mapped directly. |
| Composite or missing observations | Computing a GCS total, carrying forward a non-testable component, predicting an absent blood gas, or substituting an hourly SICdb series for missing higher-frequency observations each requires an explicit time or fallback rule. |

## Episodes, scores and outcomes

These are upstream derivations that consume multiple records or concepts. Some already have WeavEHR implementations. Existing definitions apply when selecting the corresponding WeavEHR concept. Reproducing the upstream algorithm would require comparing the window, eligibility and missingness rules.

| Upstream outputs | Work beyond a source mapping |
| --- | --- |
| CODE_STATUS, RECEIVED_ANY_ANTIBIOTICS | Reconcile chart and order entries, resolve simultaneous updates and collapse repeats for code status. Aggregate qualifying antibiotic exposure over the stay for the antibiotic flag. |
| VENTILATION_DURATION, RENAL_REPLACEMENT_THERAPY_DURATION, vasopressor exposure | Establish starts, stops, allowable gaps and modality changes. Renal support includes continuous techniques, intermittent hemodialysis and peritoneal dialysis where the source distinguishes them. |
| VENTILATOR_FREE_DAYS, RENAL_REPLACEMENT_THERAPY_FREE_DAYS, VASOPRESSOR_FREE_DAYS | Intersect treatment episodes with an observation window and account for discharge and death. |
| SEVERITY_SCORES, GCS with carry-forward, qSOFA, SOFA, SOFA2, APACHE II/III, acute physiology scores (APS/APS III), SAPS II, LODS/mLODS, OASIS, EWS/MEWS/NEWS/NEWS2, VIS, SCAI and MELD | Align inputs, select values over score-specific windows, apply component and missingness rules. Derive mortality estimates separately for APACHE, LODS and OASIS. Recorded scores such as APACHE IV are available as observations where the source supplies them. |
| AKI_KDIGO, AKI_FB, ARDS and respiratory failure | Establish a creatinine baseline, urine windows and fluid adjustment for AKI, or align oxygenation, respiratory support and applicable imaging criteria. |
| SIRS, suspected infection, Sepsis, Rhee criteria and Angus/Martin sepsis | Establish infection timing, culture/antibiotic order, antibiotic escalation/duration and organ dysfunction. Coded phenotypes require grouping combinations of diagnoses by encounter. |
| Charlson, Elixhauser and Gagne comorbidity indices, mortality within a specified horizon | Group diagnoses or link outcome, discharge, follow-up and index times. |
| Blood-pressure estimates, PaO₂/FiO₂ and SpO₂/FiO₂, alveolar–arterial gradient, P50, static/dynamic compliance and mechanical power | Match pressure, gas, oxygen delivery and ventilator observations at clinically compatible times. |
| Base excess/standard base excess, bicarbonate/standard bicarbonate, total CO₂, estimated creatinine and eGFR (CKD-EPI, Cockcroft–Gault, MDRD) | Match chemistry or gas-panel values and, where applicable, demographics, cystatin C or a baseline renal-function estimate. |
| Ideal/adjusted body weight, body surface area, BMI, hydrocortisone-, morphine- and norepinephrine-equivalent doses | Match anthropometry to a patient or dose. Dose equivalents may also require route, formulation, concentration, coadministered agents or overlapping infusions. |

See the upstream [registered derived concepts](https://github.com/CUB-CORR/reprodICU/tree/1dfb0c2bf5ce020ecb3d9f863ff82530c583e974/src/reprodICU/helpers/Y_MAGIC_CONCEPTS) and [clinical utilities](https://github.com/CUB-CORR/reprodICU/tree/1dfb0c2bf5ce020ecb3d9f863ff82530c583e974/src/reprodICU/utils) for the algorithms.

## Source and vocabulary gaps

| Source or mapping | Evidence needed to extend coverage |
| --- | --- |
| LOINC component/system/property selection | reprodICU follows OMOP vocabulary relationships for labs. The coverage table includes the self-contained matches and existing WeavEHR lab mappings. Further LOINCs require the source release's vocabulary relationships, with the correct property and specimen. |
| Product to ingredient, historical NDC, ATC ancestors, ICD and procedure crosswalks | Use a versioned terminology source when the bundled dictionary ends at the product or source code. For example, 15 MIMIC-IV infusion item IDs have multiple products. WeavEHR resolves all 15 by the recorded order category, which distinguishes oral suspensions or solutions from injectable products. A one-to-many ICD crosswalk, an ambiguous revision in eICU, or a procedure number whose leading zeros were lost in the crosswalk leaves the secondary code unknown. The original code is retained. |
| AmsterdamUMCdb | The mapped release is the OMOP 1.5.0 schema. The AMSTEL list-item conversion preserves the original item name and value. This supports direct CAM-ICU, oxygen-device and NICE APACHE diagnosis mappings. Choosing one APACHE diagnosis from competing chart entries requires the upstream ordering rule. Legacy item IDs need a verified translation to that schema. A route documented as a separate list item needs a link to the drug administration before it can qualify that dose. |
| NWICU D-dimer | Item 100075 is assigned to both FEU and DDU. A unit that identifies the calibration disambiguates it. A bare mass concentration cannot. |
| eICU volumes and pressure | Urine counts have no volume, and intake totals may overlap individual entries. A pressure reading without a verified unit needs source documentation before conversion. |
| Admission specialty, diagnoses, microbiology and notes at stay level | Extracting a documented event preserves its source time. Choosing the primary or first specialty, assigning hospital-level events to a particular ICU stay, parsing note sections or constructing an infection episode requires additional rules. |

The Amsterdam mappings use the [AMSTEL list-item conversion](https://github.com/AmsterdamUMC/AMSTEL/blob/9e91acc04cba52a713713be933435cdca683730d/inst/sql/insert_stem_table_from_listitems.sql).

Cross-dataset resampling, imputation, winsorization and calculation of time-weighted means are downstream analysis choices. The mapping inventory describes source coverage before those steps.
