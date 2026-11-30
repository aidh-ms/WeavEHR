# reprodICU coverage by dataset

The table covers all enabled names in the five upstream measurement dictionaries at the [pinned revision](https://github.com/CUB-CORR/reprodICU/tree/1dfb0c2bf5ce020ecb3d9f863ff82530c583e974/src/reprodICU/configs/RELEVANT_VALUES). Conversion-only inputs are represented under their target where applicable. The final section includes other event mappings added or extended in this import.

**New** denotes a new dataset mapping. **Ext.** denotes an existing mapping changed by this import. **Yes** denotes an existing mapping. A dot denotes no mapping for that concept in the listed base release. Each cell describes the presence of a configuration. Individual item IDs and observed records can differ across releases. See the [remaining derivations and exclusions](reprodicu_mappings.md).

| Dataset | Base release | New mappings | Existing mappings extended |
| --- | --- | ---: | ---: |
| MIMIC-III | 1.4 | 112 | 9 |
| MIMIC-IV | 2.2 | 101 | 31 |
| eICU | 2.0 | 94 | 4 |
| HiRID | 1.1.1 | 72 | 0 |
| SICdb | 1.0.6 | 80 | 1 |
| NWICU | 0.1.0 | 47 | 4 |
| AUMC | 1.5.0 | 85 | 3 |

MIMIC-IV 3.1 and SICdb 1.0.7/1.0.8 inherit their base mappings. AmsterdamUMCdb uses the OMOP release.

## Vitals

| reprodICU measurement | WeavEHR concept | MIMIC-III | MIMIC-IV | eICU | HiRID | SICdb | NWICU | AUMC |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Temperature | `temperature` | Ext. | Ext. | Yes | Yes | Yes | Yes | Ext. |
| Heart rate | `heart_rate` | Yes | Yes | Ext. | Yes | Yes | Yes | Yes |
| Heart rate rhythm | `heart_rhythm` | New | Yes | · | New | · | · | New |
| Peripheral oxygen saturation | `oxygen_saturation` | Yes | Yes | Ext. | Yes | Yes | Yes | Yes |
| Mixed venous oxygen saturation | `mixed_venous_oxygen_saturation` | New | New | · | New | · | · | New |
| Respiratory rate | `respiratory_rate` | Ext. | Yes | Yes | Yes | Yes | Yes | Ext. |
| Invasive systolic arterial pressure | `invasive_systolic_arterial_pressure` | New | New | New | New | New | New | New |
| Invasive diastolic arterial pressure | `invasive_diastolic_arterial_pressure` | New | New | New | New | New | New | New |
| Invasive mean arterial pressure | `invasive_mean_arterial_pressure` | New | New | New | New | New | · | New |
| Non-invasive systolic arterial pressure | `non_invasive_systolic_arterial_pressure` | New | New | New | New | New | New | New |
| Non-invasive diastolic arterial pressure | `non_invasive_diastolic_arterial_pressure` | New | New | New | New | New | New | New |
| Non-invasive mean arterial pressure | `non_invasive_mean_arterial_pressure` | New | New | New | New | New | · | New |
| Central venous pressure | `central_venous_pressure` | New | New | New | New | New | · | New |
| Pulmonary artery systolic pressure | `pulmonary_artery_systolic_pressure` | New | New | New | New | New | · | New |
| Pulmonary artery diastolic pressure | `pulmonary_artery_diastolic_pressure` | New | New | New | New | New | · | New |
| Pulmonary artery mean pressure | `pulmonary_artery_mean_pressure` | New | New | New | New | New | · | New |
| Pulmonary artery wedge pressure | `pulmonary_artery_wedge_pressure` | New | New | New | New | · | · | New |
| Cardiac output | `cardiac_output` | New | New | New | New | · | · | New |
| Cardiac index | `cardiac_index` | New | New | · | · | · | · | New |
| Intracranial pressure | `intracranial_pressure` | Yes | Yes | New | New | · | · | New |
| Glasgow coma score total | `gcs_total` | Yes | · | Yes | · | · | · | · |
| Glasgow coma score eye opening | `gcs_eye` | Yes | Yes | Yes | Yes | · | · | Yes |
| Glasgow coma score verbal | `gcs_verbal` | Yes | Yes | Yes | Yes | · | · | Yes |
| Glasgow coma score motor | `gcs_motor` | Yes | Yes | Yes | Yes | · | · | Yes |
| Richmond Agitation-Sedation Scale | `Richmond_agitation_sedation_scale` | Yes | Yes | Yes | Yes | New | · | Yes |
| Numeric Pain Rating Scale | `numeric_pain_rating_scale` | New | New | New | · | New | · | · |
| Confusion Assessment Method | `confusion_assessment_method` | · | · | · | · | · | · | New |

## Respiratory

| reprodICU measurement | WeavEHR concept | MIMIC-III | MIMIC-IV | eICU | HiRID | SICdb | NWICU | AUMC |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Airway pressure delta setting Ventilator | `ventilator_driving_pressure_set` | · | · | · | · | New | · | New |
| Breath rate setting Ventilator | `ventilator_respiratory_rate_set` | New | New | New | New | New | · | New |
| Breath rate spontaneous --on ventilator | `ventilator_respiratory_rate_spontaneous` | New | New | New | New | New | · | New |
| Breath rate spontaneous and mechanical --on ventilator | `ventilator_respiratory_rate_total` | New | New | New | New | · | · | New |
| Carbon dioxide [Partial pressure] in Exhaled gas --at end expiration | `endtidal_CO2` | Yes | Yes | New | Yes | · | · | Yes |
| Dynamic lung compliance | `dynamic_lung_compliance` | · | · | · | · | New | · | New |
| Expiratory hold time setting Ventilator | `expiratory_hold_time_setting_ventilator` | · | · | · | · | · | · | New |
| Expired minute Volume during Mechanical ventilation | `ventilator_expired_minute_volume` | New | New | New | · | New | · | New |
| High pressure hold time setting Ventilator | `high_pressure_hold_time_setting_ventilator` | · | · | · | · | · | · | New |
| Inspiration/Expiration time Ratio | `inspiratory_expiratory_time_ratio` | New | · | New | · | New | · | New |
| Inspiratory flow setting Ventilator | `inspiratory_flow_setting_ventilator` | · | · | New | · | · | · | · |
| Inspiratory time setting Ventilator | `inspiratory_time_setting_ventilator` | New | · | · | · | · | · | New |
| Inspired minute Volume during Mechanical ventilation | `ventilator_inspired_minute_volume` | · | · | · | · | · | · | New |
| Low pressure hold time setting Ventilator | `low_pressure_hold_time_setting_ventilator` | · | · | · | · | · | · | New |
| Mean airway pressure | `mean_airway_pressure` | New | New | · | New | New | · | New |
| Minute volume setting Ventilator | `ventilator_minute_volume_set` | · | · | New | · | New | · | New |
| Oxygen/Gas total [Pure volume fraction] Inhaled gas | `fraction_of_inspired_oxygen` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Oxygen/Total gas setting [Volume Fraction] Ventilator | `ventilator_inspired_oxygen_fraction_set` | New | New | New | · | · | · | New |
| Oxygen delivery system | `oxygen_delivery_system` | New | New | New | · | · | · | New |
| Oxygen gas flow Oxygen delivery system | `oxygen_flow_rate` | Ext. | Ext. | New | New | New | · | New |
| PEEP Respiratory system | `positive_end_expiratory_pressure` | Ext. | Yes | New | New | · | · | Ext. |
| Positive end expiratory pressure setting Ventilator | `ventilator_peep_set` | New | New | · | New | New | · | New |
| Pressure support setting Ventilator | `pressure_support_setting_ventilator` | New | New | New | · | New | · | New |
| Pressure.max Respiratory system airway --on ventilator | `ventilator_peak_airway_pressure` | New | New | New | New | New | · | New |
| Pressure.plateau Respiratory system airway --on ventilator | `ventilator_plateau_pressure` | Yes | Yes | New | New | · | · | Yes |
| Tidal volume.expired | `ventilator_expired_tidal_volume` | · | · | New | · | New | · | New |
| Tidal volume.inspired | `ventilator_inspired_tidal_volume` | · | · | New | · | New | · | New |
| Tidal volume setting Ventilator | `ventilator_tidal_volume_set` | Yes | Yes | New | New | · | · | Yes |
| Tidal volume.spontaneous --on ventilator | `ventilator_tidal_volume_spontaneous` | Ext. | Ext. | New | · | · | · | · |
| Tidal volume.spontaneous+mechanical --on ventilator | `ventilator_tidal_volume_observed` | Yes | Yes | New | · | · | · | Yes |
| Ventilation mode Ventilator | `ventilator_mode` | New | New | New | · | · | · | New |
| Ventilator type | `ventilator_type` | New | New | New | · | · | · | · |

## Laboratory

| reprodICU measurement | WeavEHR concept | MIMIC-III | MIMIC-IV | eICU | HiRID | SICdb | NWICU | AUMC |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Alanine aminotransferase | `alanine_aminotransferase` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Albumin | `albumin` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Alkaline phosphatase | `alkaline_phosphatase` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Ammonia | `ammonia` | New | New | New | New | New | New | New |
| Amylase | `amylase` | Yes | Yes | New | New | New | New | Yes |
| Anion gap | `anion_gap` | Yes | Ext. | New | New | New | New | Yes |
| aPTT | `partial_thromboplastin_time` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Aspartate aminotransferase | `aspartate_aminotransferase` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Base excess | `base_excess` | Yes | Ext. | Ext. | Yes | Ext. | · | Yes |
| Basophils/leukocytes | `basophils` | Yes | Yes | Yes | New | Yes | Yes | Yes |
| Bicarbonate | `bicarbonate` | Ext. | Ext. | Yes | Yes | Yes | · | Yes |
| Bilirubin | `total_bilirubin` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Bilirubin.glucuronidated+Bilirubin.albumin bound | `bilirubin_direct` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| C reactive protein | `C_reactive_protein` | Yes | Ext. | Yes | Yes | New | Ext. | Yes |
| Calcium | `calcium` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Calcium.ionized | `calcium_ionized` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Carbon dioxide | `CO2_partial_pressure` | Yes | Ext. | Yes | Yes | Yes | · | Yes |
| Carboxyhemoglobin/Hemoglobin.total | `carboxyhemoglobin` | Yes | Yes | Yes | Yes | New | New | Yes |
| Chloride | `chloride` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Cholesterol | `cholesterol` | New | New | New | New | New | New | · |
| Cobalamin | `cobalamin` | New | New | New | New | New | New | · |
| Creatine kinase | `creatine_kinase` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Creatine kinase.MB | `creatine_kinase_mb_activity` | · | · | New | New | New | · | New |
| Creatinine | `creatinine` | Ext. | Ext. | Yes | Yes | Yes | Yes | Yes |
| Eosinophils/leukocytes | `eosinophils` | Yes | Yes | Yes | New | Yes | Yes | Yes |
| Erythrocytes | `red_blood_cell_count` | Yes | Ext. | Yes | New | Yes | Yes | Yes |
| Erythrocyte mean corpuscular hemoglobin | `mean_corpuscular_hemoglobin` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Erythrocyte mean corpuscular hemoglobin concentration | `mean_corpuscular_hemoglobin_concentration` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Erythrocyte mean corpuscular volume | `mean_corpuscular_volume` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Erythrocyte/Blood | `hematocrit` | Yes | Ext. | Yes | New | Yes | Yes | Yes |
| Ferritin | `ferritin` | New | New | · | New | New | New | New |
| Fibrin D-dimer DDU | `fibrin_d_dimer_ddu` | New | New | · | New | New | New | New |
| Fibrinogen | `fibrinogen` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Folate | `folate` | New | New | New | New | New | New | · |
| Gamma glutamyl transferase | `gamma_glutamyl_transferase` | Yes | Yes | · | New | New | New | Yes |
| Glucose | `glucose` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Haptoglobin | `haptoglobin` | New | New | New | New | New | New | New |
| Hemoglobin | `hemoglobin` | Ext. | Ext. | Yes | Yes | Yes | Yes | Yes |
| INR | `prothrombin_time_international_normalized_ratio` | Yes | Ext. | Yes | Yes | · | Yes | Yes |
| Iron | `iron` | New | New | New | New | New | New | New |
| Ketones | `urine_ketones` | New | New | · | New | New | New | · |
| Lactate | `lactate` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Lactate dehydrogenase | `lactate_dehydrogenase` | Yes | Yes | New | New | New | New | Yes |
| Leukocytes | `white_blood_cell_count` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Lipase | `lipase` | New | New | New | New | New | New | New |
| Lymphocytes/leukocytes | `lymphocytes` | Ext. | Ext. | Yes | Yes | Yes | Yes | Yes |
| Magnesium | `magnesium` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Microalbumin | `urine_microalbumin` | New | New | · | New | New | New | New |
| Methemoglobin/Hemoglobin.total | `methemoglobin` | Yes | Yes | Yes | Yes | New | Yes | Yes |
| Monocytes/leukocytes | `monocytes` | Yes | Ext. | New | New | New | New | Yes |
| Natriuretic peptide.B prohormone N-Terminal | `nt_pro_bnp` | Yes | Yes | · | New | New | New | Yes |
| Neutrophils/leukocytes | `neutrophils` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Neutrophils.band form/leukocytes | `band_form_neutrophils` | Yes | Yes | Yes | Yes | · | · | Yes |
| Neutrophils.segmented/leukocytes | `segmented_neutrophils` | · | · | · | New | · | · | · |
| Osmolality | `serum_osmolality` | New | New | New | New | New | New | New |
| Osmolality (other specimen) | `urine_osmolality` | New | New | New | New | New | New | New |
| Oxygen | `O2_partial_pressure` | Yes | Ext. | Yes | Yes | Yes | · | Yes |
| Oxygen (other specimen) | — | · | · | · | · | · | · | · |
| Oxygen saturation | `arterial_oxygen_saturation` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| pH | `pH_of_blood` | Yes | Ext. | Yes | Yes | Yes | Ext. | Yes |
| pH (other specimen) | `urine_pH` | New | New | · | New | New | New | New |
| Phosphate | `phosphate` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Platelets | `platelet_count` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Potassium | `potassium` | Yes | Ext. | Yes | Yes | Yes | Ext. | Yes |
| Protein | `total_protein` | Yes | Yes | New | New | New | New | Yes |
| Protein (other specimen) | `urine_protein` | New | New | · | New | New | New | New |
| Reticulocytes/Erythrocytes | `reticulocytes` | · | New | New | New | New | · | New |
| Sodium | `sodium` | Yes | Ext. | Yes | Yes | Yes | Ext. | Yes |
| Specific gravity | `urine_specific_gravity` | New | New | New | New | New | New | · |
| Thyrotropin | `thyrotropin` | New | New | New | New | New | New | New |
| Thyroxine | `thyroxine` | New | New | New | New | New | New | · |
| Thyroxine free | `thyroxine_free` | New | New | New | New | New | New | New |
| Transferrin | `transferrin` | New | New | New | New | New | New | · |
| Triglyceride | `triglyceride` | New | New | New | New | New | New | · |
| Triiodothyronine | `triiodothyronine` | New | New | New | New | New | New | · |
| Troponin I.cardiac | `troponin_I` | Yes | Yes | Yes | New | New | Yes | · |
| Troponin T.cardiac | `troponin_t` | Yes | Yes | Yes | Yes | Yes | Yes | Yes |
| Urate | `urate` | New | New | New | New | New | New | · |
| Urea nitrogen | `blood_urea_nitrogen` | Yes | Ext. | Yes | Yes | Yes | Yes | Yes |
| Urea nitrogen (other specimen) | `urine_urea_nitrogen` | New | New | · | New | New | New | New |

## Intake and output

| reprodICU measurement | WeavEHR concept | MIMIC-III | MIMIC-IV | eICU | HiRID | SICdb | NWICU | AUMC |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Blood loss | `blood_loss` | · | · | New | · | · | · | New |
| Blood loss.total intraoperative | `blood_loss_total_intraoperative` | New | New | · | · | · | · | · |
| Fluid output biliary drain | `fluid_output_biliary_drain` | New | New | · | · | · | · | New |
| Fluid output cerebral ventricle drain | `fluid_output_cerebral_ventricle_drain` | New | New | New | · | · | · | New |
| Fluid output chest tube | `fluid_output_chest_tube` | New | New | New | · | New | · | New |
| Fluid output emesis | `fluid_output_emesis` | New | New | New | · | · | · | New |
| Fluid output gastric tube | `fluid_output_gastric_tube` | New | New | New | · | · | · | New |
| Fluid output gastrointestinal drain | `fluid_output_gastrointestinal_drain` | · | · | · | · | · | · | New |
| Fluid output gastrointestinal ostomy | `fluid_output_gastrointestinal_ostomy` | · | · | · | · | · | · | New |
| Fluid output miscellaneous | `fluid_output_miscellaneous` | · | · | New | · | New | · | New |
| Fluid output neurological drain | `fluid_output_neurological_drain` | · | · | · | New | · | · | New |
| Fluid output pericardial drain | `fluid_output_pericardial_drain` | New | New | · | · | · | · | New |
| Fluid output peritoneal drain | `fluid_output_peritoneal_drain` | New | New | · | · | · | · | New |
| Fluid output subarachnoid drain | `fluid_output_subarachnoid_drain` | New | New | · | · | · | · | New |
| Fluid output urine in and out urethral catheter | `fluid_output_urine_in_and_out_urethral_catheter` | · | · | New | · | · | · | New |
| Fluid output urine nephrostomy | `fluid_output_urine_nephrostomy` | · | · | New | · | · | · | New |
| Fluid output wound drain | `fluid_output_wound_drain` | New | New | New | · | · | · | New |
| Output.colostomy | `output_colostomy` | · | · | New | · | · | · | · |
| Output.ileostomy | `output_ileostomy` | · | · | New | · | · | · | · |
| Output.stool | `output_stool` | New | New | New | · | · | · | New |
| Urine output | `urine_output` | Yes | Yes | Ext. | Yes | Yes | · | Yes |
| Fluid intake | `fluid_intake` | New | New | New | · | · | · | · |
| Fluid intake enteral tube | `fluid_intake_enteral_tube` | New | New | New | · | · | · | · |
| Fluid intake intravascular | `fluid_intake_intravascular` | New | New | New | · | · | · | · |
| Fluid intake nasogastric tube | `fluid_intake_nasogastric_tube` | New | · | New | · | New | · | New |
| Fluid intake oral | `fluid_intake_oral` | New | New | New | · | · | · | · |
| Fluid intake peritoneal | `fluid_intake_peritoneal` | · | · | · | · | · | · | New |
| Fluid intake urinary bladder irrigation | `fluid_intake_urinary_bladder_irrigation` | New | New | · | · | · | · | New |
| Fluid balance | — | · | · | · | · | · | · | · |

## Extracorporeal therapy

| reprodICU measurement | WeavEHR concept | MIMIC-III | MIMIC-IV | eICU | HiRID | SICdb | NWICU | AUMC |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Access pressure Renal replacement therapy circuit | `crrt_access_pressure` | Yes | Yes | · | · | · | · | Yes |
| Effluent pressure Renal replacement therapy circuit | `crrt_effluent_pressure` | Yes | Yes | · | · | · | · | Yes |
| Filter pressure Renal replacement therapy circuit | `crrt_filter_pressure` | Yes | Yes | · | · | · | · | Yes |
| Transmembrane pressure Renal replacement therapy circuit | `crrt_transmembrane_pressure` | · | · | · | · | · | · | New |
| Return pressure Renal replacement therapy circuit | `crrt_return_pressure` | Yes | Yes | · | · | · | · | Yes |
| Continuous renal replacement therapy mode Renal replacement therapy circuit | `crrt_mode` | New | · | · | · | · | · | New |
| Blood flow rate Renal replacement therapy circuit | `crrt_blood_flow` | Yes | Yes | · | · | New | · | Yes |
| Dialysate flow rate Renal replacement therapy circuit | `crrt_dialysate_rate` | Yes | Yes | · | · | New | · | · |
| Post-filter replacement fluid rate Renal replacement therapy circuit | `crrt_postfilter_replacement_rate` | Yes | Yes | · | · | New | · | Yes |
| Pre-filter replacement fluid rate Renal replacement therapy circuit | `crrt_prefilter_replacement_rate` | Yes | Yes | · | · | New | · | Yes |
| Continuous renal replacement therapy fluid removal goal [Volume] 1 hour | `crrt_hourly_fluid_removal_goal` | New | · | · | · | New | · | New |
| Hemodialysis fluid removed | `hemodialysis_fluid_removed` | New | · | · | · | · | · | · |
| Ultrafiltrate volume removed | `crrt_ultrafiltrate_output` | Yes | Yes | · | · | · | · | Yes |

## Other event mappings

Nasogastric tube drainage also appears in the upstream intake/output vocabulary outside the default measurement set. Its source events can overlap the broader gastric tube concept.

| WeavEHR concept | MIMIC-III | MIMIC-IV | eICU | HiRID | SICdb | NWICU | AUMC |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `admission_diagnosis_standard_concept_id` | New | · | · | · | · | · | · |
| `admission_urgency` | New | New | New | · | · | New | · |
| `apache_admission_diagnosis` | · | · | New | New | · | · | New |
| `care_site_standard_concept_id` | New | New | · | · | · | · | · |
| `chart_observation_concept_id` | New | · | · | · | · | · | · |
| `clinical_specialty` | New | New | New | New | · | · | · |
| `culture_antibiotic_rxnorm_code` | New | · | · | · | · | · | · |
| `culture_antibiotic_standard_concept_id` | · | New | · | · | · | · | · |
| `culture_organism` | · | · | New | · | · | · | · |
| `culture_organism_snomed_code` | New | · | · | · | · | · | · |
| `culture_organism_standard_concept_id` | · | New | · | · | · | · | · |
| `culture_specimen` | · | · | New | · | · | · | · |
| `culture_specimen_standard_concept_id` | New | New | · | · | · | · | · |
| `culture_susceptibility_standard_concept_id` | New | New | · | · | · | · | · |
| `culture_test_standard_concept_id` | · | New | · | · | · | · | · |
| `diagnosis_icd10_group` | · | New | · | · | New | New | · |
| `diagnosis_icd_code` | New | New | New | · | New | New | · |
| `diagnosis_sequence_type_concept_id` | New | · | · | · | · | · | · |
| `diagnosis_standard_concept_id` | · | · | · | · | · | · | New |
| `documented_airway_type` | · | · | New | · | · | · | · |
| `documented_device` | · | · | · | · | New | · | · |
| `documented_fluid_class` | New | New | New | New | New | New | New |
| `documented_procedure` | New | New | · | · | · | New | · |
| `documented_treatment` | · | · | New | · | · | · | · |
| `drg_standard_concept_id` | New | New | · | · | · | · | · |
| `ethnicity_standard_concept_id` | New | · | · | · | · | · | · |
| `fluid_output_nasogastric_tube` | New | New | · | · | · | · | · |
| `hospital_admission_location` | New | New | New | · | · | New | · |
| `hospital_admission_location_standard_concept_id` | New | New | · | · | · | · | · |
| `hospital_admission_type_standard_concept_id` | New | New | · | · | · | · | · |
| `hospital_discharge_location` | New | New | New | · | · | New | · |
| `hospital_discharge_location_standard_concept_id` | New | New | · | · | · | · | · |
| `insurance_standard_concept_id` | New | New | · | · | · | · | · |
| `intensive_care_unit_type` | · | · | New | · | · | · | · |
| `lab_loinc_code` | New | New | · | · | · | New | · |
| `marital_status_standard_concept_id` | New | New | · | · | · | · | · |
| `medication_class` | New | New | · | New | · | · | · |
| `medication_ingredient` | New | New | New | New | New | New | New |
| `medication_route` | New | New | New | New | New | New | · |
| `medication_route_standard_concept_id` | New | New | · | · | · | · | · |
| `medication_standard_concept_id` | New | New | · | New | New | · | New |
| `note_category_standard_concept_id` | New | · | · | · | · | · | · |
| `patient_ethnicity` | New | New | New | · | · | New | · |
| `procedure_icd_code` | New | New | · | · | · | · | · |
| `procedure_standard_concept_id` | New | New | · | · | · | · | New |
| `race_standard_concept_id` | New | New | · | · | · | · | · |
| `recorded_apache_iv` | · | · | New | · | · | · | · |
| `recorded_aps_iii` | · | · | New | · | · | · | · |
| `recorded_datetime_observation_concept_id` | New | · | · | · | · | · | · |
| `recorded_saps_iii` | · | · | · | · | New | · | · |
| `recorded_sofa` | · | · | · | · | New | · | · |
| `religion_standard_concept_id` | New | · | · | · | · | · | · |
| `service_admission_type` | New | New | · | · | · | · | · |
| `service_standard_concept_id` | New | New | · | · | · | · | · |
