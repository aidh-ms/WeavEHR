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
