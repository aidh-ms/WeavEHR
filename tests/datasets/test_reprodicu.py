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


def test_eicu_urine_volume_excludes_counts_and_counts_a_matching_catheter_once() -> None:
    prefix = "INTAKE_OUTPUT//flowsheet|Flowsheet Cell Labels|I&O|Output (ml)|"
    result = map_rows(
        "urine_output",
        dataset="eicu-crd",
        version="2.0",
        table="intakeoutput",
        event="INTAKE_OUTPUT",
        rows=[{"code": prefix + label, "numeric_value": 25} for label in ("Foley Cath", "Urine", "Urine Count")],
    )
    assert result["numeric_value"].to_list() == [25, 25]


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
