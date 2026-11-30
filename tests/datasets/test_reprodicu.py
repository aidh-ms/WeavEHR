"""Regression cases for units, source identity and exclusions in the reprodICU crosswalks."""

import pytest

from .support import map_rows


def test_free_thyroxine_converts_only_known_units() -> None:
    result = map_rows(
        "thyroxine_free",
        dataset="mimic-iv",
        version="2.2",
        table="labevents",
        event="LAB",
        rows=[
            {"code": "LAB//50995//Free T4//ng/dL", "numeric_value": 2},
            {"code": "50995//Free T4//pmol/L", "numeric_value": 11},
            {"code": "LAB//50995//Free T4//unknown", "numeric_value": 99},
            {"code": "LAB//150995//Different test//pmol/L", "numeric_value": 99},
        ],
    )
    assert sorted(result["numeric_value"]) == pytest.approx([11, 25.74])


@pytest.mark.parametrize(("concept", "expected"), [("pH_of_blood", [7.4]), ("urine_pH", [5.5, 6.0])])
def test_nwicu_ph_uses_the_specimen_from_the_item_dictionary(concept: str, expected: list[float]) -> None:
    result = map_rows(
        concept,
        dataset="nwicu",
        version="0.1.0",
        table="labevents",
        event="LAB",
        rows=[
            {"code": "LAB//100064//pH//pH", "numeric_value": 5.5},
            {"code": "LAB//100262//pH", "numeric_value": 6.0},
            {"code": "LAB//100339//pH", "numeric_value": 7.4},
        ],
    )
    assert sorted(result["numeric_value"]) == pytest.approx(expected)


def test_sic_lab_uses_the_corrected_specimen() -> None:
    result = map_rows(
        "urine_pH",
        dataset="sic",
        version="1.0.6",
        table="laboratory",
        event="LAB",
        rows=[
            {
                "code": "LAB//559//Laboratory//pH//pH",
                "loinc_name": "Thyrotropin in Serum or Plasma",
                "numeric_value": 6,
            },
            {"code": "LAB//700//Laboratory//pH//pH", "loinc_name": "pH of Urine", "numeric_value": 7},
        ],
    )
    assert result["numeric_value"].to_list() == [6]


def test_ventilator_ratio_reads_both_limbs() -> None:
    result = map_rows(
        "inspiratory_expiratory_time_ratio",
        dataset="eicu-crd",
        version="2.0",
        table="respiratorycharting",
        event="RESPIRATORY_CHART",
        rows=[
            {"code": "RESPIRATORY_CHART//ventilator//PD I:E RATIO", "text_value": text}
            for text in ("1:2", "2:1", "1:0", "unknown")
        ],
    )
    assert result["numeric_value"].to_list() == [0.5, 2.0]


def test_ventilator_fio2_preserves_the_explicit_percent_sign() -> None:
    result = map_rows(
        "ventilator_inspired_oxygen_fraction_set",
        dataset="eicu-crd",
        version="2.0",
        table="respiratorycharting",
        event="RESPIRATORY_CHART",
        rows=[
            {"code": "RESPIRATORY_CHART//ventilator//FiO2", "text_value": text}
            for text in ("0.5", "50%", "0.5%", "unclear")
        ],
    )
    assert result["numeric_value"].to_list() == [50, 50, 0.5]


def test_nwicu_d_dimer_requires_the_calibration_for_its_dual_mapped_item() -> None:
    result = map_rows(
        "fibrin_d_dimer_ddu",
        dataset="nwicu",
        version="0.1.0",
        table="labevents",
        event="LAB",
        rows=[
            {"code": f"LAB//100075//D-Dimer//{unit}", "numeric_value": 100}
            for unit in ("ng/mL", "ng/mL FEU", "ng/mL (DDU)")
        ],
    )
    assert sorted(result["numeric_value"]) == [50, 100]


def test_mimic_iv_drug_product_depends_on_order_category() -> None:
    result = map_rows(
        "medication_standard_concept_id",
        dataset="mimic-iv",
        version="2.2",
        table="inputevents",
        event="INFUSION_START",
        rows=[
            {"code": "INFUSION_START//225798//Vancomycin", "ordercategorydescription": category}
            for category in ("Drug Push", "Non Iv Meds", "unknown")
        ],
    )
    assert set(result["text_value"]) == {"40221349", "40087256"}


def test_icd_groups_preserve_version_and_use_the_longest_matching_prefix() -> None:
    result = map_rows(
        "diagnosis_icd10_group",
        dataset="mimic-iv",
        version="2.2",
        table="diagnoses_icd",
        event="DIAGNOSIS",
        rows=[{"code": "DIAGNOSIS//ICD//10//H60.1//Otitis"}, {"code": "DIAGNOSIS//ICD//9//0010//Cholera"}],
    )
    assert result["text_value"].to_list() == ["H601"]
    assert result["chapter"].to_list() == ["Diseases of the ear and mastoid process"]


def test_billing_subsection_can_identify_a_procedure_without_free_text() -> None:
    result = map_rows(
        "procedure_standard_concept_id",
        dataset="mimic-iii",
        version="1.4",
        table="cptevents",
        event="CPT",
        rows=[
            {
                "code": "CPT//99231",
                "costcenter": "ICU",
                "cpt_section": "Evaluation and management",
                "cpt_subsection": "Hospital inpatient services",
            }
        ],
    )
    assert result["text_value"].to_list() == ["45888919"]


def test_recorded_base_deficit_is_negative_base_excess() -> None:
    result = map_rows(
        "base_excess",
        dataset="eicu-crd",
        version="2.0",
        table="lab",
        event="LAB",
        rows=[
            {"code": "LAB//Base Deficit//mEq/L", "numeric_value": 4},
            {"code": "LAB//Base Deficit//unknown", "numeric_value": 42},
        ],
    )
    assert result["numeric_value"].to_list() == [-4]


def test_icd_crosswalk_keeps_source_code_and_omits_ambiguous_targets() -> None:
    result = map_rows(
        "diagnosis_icd_code",
        dataset="mimic-iv",
        version="2.2",
        table="diagnoses_icd",
        event="DIAGNOSIS",
        rows=[
            {"code": "DIAGNOSIS//ICD//9//0010//Cholera"},
            {"code": "DIAGNOSIS//ICD//9//00589//Other bacterial food poisoning"},
        ],
    )
    rows = dict(result.select("text_value", "crosswalk_code").iter_rows())
    assert rows == {"0010": "A000", "00589": None}


def test_amsterdam_cam_uses_the_label_of_the_documented_assessment() -> None:
    result = map_rows(
        "confusion_assessment_method",
        dataset="aumc",
        version="1.5.0",
        table="observation",
        event="OBSERVATION",
        rows=[
            {"code": "OBSERVATION//0//CAM-ICU score", "text_value": "POSITIEF"},
            {"code": "OBSERVATION//0//CAM-ICU score", "text_value": "NEGATIEF"},
            {"code": "OBSERVATION//0//Other assessment", "text_value": "POSITIEF"},
        ],
    )
    assert result["text_value"].to_list() == ["CAM-ICU positive", "CAM-ICU negative"]
