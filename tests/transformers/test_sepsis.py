"""Sepsis event semantics on small, hand-calculated timelines.

No clinical files or reference implementation are needed. The cases isolate
infection pairing, window-local baseline selection and retrospective onset.
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest

from weavehr.steps.concept.config.complex import ComplexDatasetConceptConfig
from weavehr.steps.concept.config.concept import ConceptConfig
from weavehr.steps.concept.step import ConceptStep
from weavehr.steps.concept.transformer.sepsis import (
    Sepsis3Transformer,
    AntibioticsWithCultureTransformer,
    SustainedAntibioticsTransformer,
)
from weavehr.steps.concept.transformer.sofa import SofaTransformer

T0 = datetime(2024, 1, 10)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def events(*rows: tuple[int, float | None, float | None]) -> pl.LazyFrame:
    return pl.LazyFrame(
        {
            "subject_id": [row[0] for row in rows],
            "time": [at(row[1]) if row[1] is not None else None for row in rows],
            "numeric_value": [row[2] for row in rows],
        },
        schema={"subject_id": pl.Int64, "time": pl.Datetime("us"), "numeric_value": pl.Float32},
    )


def make[T: Sepsis3Transformer | AntibioticsWithCultureTransformer | SustainedAntibioticsTransformer](
    cls: type[T], **kwargs: Any
) -> T:
    concept = ConceptConfig(name="sepsis", version="1.0.0")
    config = ComplexDatasetConceptConfig(
        name="sepsis", version="1.0", dataset="synthetic", concept_transformer="unused"
    )
    return cls(concept, config, cast(ConceptStep, None), **kwargs)


def onsets(frame: pl.LazyFrame) -> list[tuple[int, datetime, float]]:
    return frame.collect().sort("subject_id", "time").rows()


def scanned(frame: pl.LazyFrame, path: Path) -> pl.LazyFrame:
    """Read a frame back from parquet, as the concept step passes dependencies."""
    frame.sink_parquet(path)
    return pl.scan_parquet(path)


@pytest.mark.parametrize(
    ("antibiotic_hour", "sample_hour", "expected"),
    [(0, 24, 0), (0, 24 + 1 / 3600, None), (72, 0, 0), (72 + 1 / 3600, 0, None), (0, 0, 0)],
)
def test_infection_pairs_include_both_time_boundaries(
    antibiotic_hour: float, sample_hour: float, expected: float | None
) -> None:
    result = make(AntibioticsWithCultureTransformer).transform(
        {
            "antibiotics": events((1, antibiotic_hour, None)),
            "body_fluid_sampling": events((1, sample_hour, 1)),
        }
    )
    assert onsets(result) == ([] if expected is None else [(1, at(expected), 1.0)])


def test_each_earlier_event_can_pair_with_the_next_partner() -> None:
    # Both treatments precede the culture by <=24h; the earlier treatment
    # must not be lost by only finding the culture's most recent predecessor.
    result = make(AntibioticsWithCultureTransformer).transform(
        {
            "antibiotics": events((1, 10, 1), (1, 0, 1), (1, 0, 1)),
            "body_fluid_sampling": events((1, 20, None), (1, 20, None)),
        }
    )
    assert onsets(result) == [(1, at(0), 1.0), (1, at(10), 1.0)]


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_false_or_invalid_markers_do_not_create_infection(value: float) -> None:
    result = make(AntibioticsWithCultureTransformer).transform(
        {"antibiotics": events((1, 0, value)), "body_fluid_sampling": events((1, 1, 1))}
    )
    assert onsets(result) == []


def test_infection_pairs_do_not_cross_subjects_or_use_unknown_times() -> None:
    result = make(AntibioticsWithCultureTransformer).transform(
        {
            "antibiotics": events((1, 0, 1), (2, None, 1)),
            "body_fluid_sampling": events((2, 0, 1)),
        }
    )
    assert onsets(result) == []


@pytest.mark.parametrize("missing", ["antibiotics", "body_fluid_sampling"])
def test_missing_infection_input_is_not_a_case(missing: str) -> None:
    inputs = {"antibiotics": events((1, 0, 1)), "body_fluid_sampling": events((1, 0, 1))}
    del inputs[missing]
    assert onsets(make(AntibioticsWithCultureTransformer).transform(inputs)) == []


@pytest.mark.parametrize("empty", ["antibiotics", "body_fluid_sampling"])
def test_empty_infection_input_is_not_a_case(tmp_path: Path, empty: str) -> None:
    inputs = {"antibiotics": events((1, 0, 1)), "body_fluid_sampling": events((1, 0, 1))}
    inputs[empty] = scanned(events(), tmp_path / f"{empty}.parquet")
    assert onsets(make(AntibioticsWithCultureTransformer).transform(inputs)) == []


def cultures(*rows: tuple[int, float, str]) -> pl.LazyFrame:
    """body_fluid_sampling markers (subject, hour, code) with the level in their code."""
    return pl.LazyFrame(
        {
            "subject_id": [row[0] for row in rows],
            "time": [at(row[1]) for row in rows],
            "code": [row[2] for row in rows],
            "numeric_value": [1.0] * len(rows),
        },
        schema={"subject_id": pl.Int64, "time": pl.Datetime("us"), "code": pl.String, "numeric_value": pl.Float32},
    )


def test_sampling_levels_keep_only_the_named_culture_levels() -> None:
    """Subject 1's screening culture and subject 3's unclassified one pair only without ``sampling_levels``."""
    inputs = {
        "antibiotics": events((1, 0, 1), (2, 0, 1), (3, 0, 1)),
        "body_fluid_sampling": cultures(
            (1, 1, "body_fluid_sampling//screening"),
            (2, 1, "body_fluid_sampling//diagnostic"),
            (3, 1, "body_fluid_sampling"),
        ),
    }
    every = make(AntibioticsWithCultureTransformer).transform(inputs)
    assert onsets(every) == [(1, at(0), 1.0), (2, at(0), 1.0), (3, at(0), 1.0)]
    diagnostic = make(AntibioticsWithCultureTransformer, sampling_levels=["diagnostic"]).transform(inputs)
    assert onsets(diagnostic) == [(2, at(0), 1.0)]


@pytest.mark.parametrize("levels", [[], "diagnostic", [""], [1]])
def test_invalid_sampling_levels_fail_at_construction(levels: Any) -> None:
    with pytest.raises(ValueError, match="sampling_levels"):
        make(AntibioticsWithCultureTransformer, sampling_levels=levels)


def test_antibiotic_levels_keep_only_the_named_antibiotic_levels() -> None:
    """Subject 1's antibiotic order and subject 3's unclassified antibiotic pair only without ``antibiotic_levels``."""
    antibiotics = cultures((1, 0, "antibiotics//order"), (2, 0, "antibiotics//administration"), (3, 0, "antibiotics"))
    inputs = {"antibiotics": antibiotics, "body_fluid_sampling": events((1, 1, 1), (2, 1, 1), (3, 1, 1))}
    every = make(AntibioticsWithCultureTransformer).transform(inputs)
    assert onsets(every) == [(1, at(0), 1.0), (2, at(0), 1.0), (3, at(0), 1.0)]
    given = make(AntibioticsWithCultureTransformer, antibiotic_levels=["administration"]).transform(inputs)
    assert onsets(given) == [(2, at(0), 1.0)]


@pytest.mark.parametrize("levels", [[], "administration", [""], [1]])
def test_invalid_antibiotic_levels_fail_at_construction(levels: Any) -> None:
    with pytest.raises(ValueError, match="antibiotic_levels"):
        make(AntibioticsWithCultureTransformer, antibiotic_levels=levels)


def treatments(*rows: tuple[int, float, float | None]) -> pl.LazyFrame:
    """Treatment starts and harmonised coverage ends, as in concept output."""
    return events(*[(subject, start, 1) for subject, start, _ in rows]).with_columns(
        coverage_end=pl.Series([str(at(end)) if end is not None else None for _, _, end in rows], dtype=pl.String),
    )


def sustained(antibiotics: pl.LazyFrame, death: pl.LazyFrame | None = None, **kwargs: Any) -> pl.LazyFrame:
    inputs = {"antibiotics": antibiotics}
    if death is not None:
        inputs["death"] = death
    return make(SustainedAntibioticsTransformer, **kwargs).transform(inputs)


@pytest.mark.parametrize(
    ("end", "qualifies"), [(47, False), (48, True), (72, True), (0, False), (-1, False), (None, False)]
)
def test_sustained_treatment_includes_the_final_gap(end: float | None, qualifies: bool) -> None:
    assert onsets(sustained(treatments((1, 0, end)))) == ([(1, at(0), 1.0)] if qualifies else [])


@pytest.mark.parametrize("extra_gap_seconds", [0, 1])
def test_point_observations_cover_one_minute_and_allow_exactly_24_hour_gaps(extra_gap_seconds: int) -> None:
    # A 24h+1m separation leaves a 24h gap after the one-minute observation.
    step = 24 + (60 + extra_gap_seconds) / 3600
    observations = treatments(*[(1, start, start + 1 / 60) for start in (0, step, 2 * step)])
    result = sustained(observations)
    assert onsets(result) == ([(1, at(0), 1.0)] if extra_gap_seconds == 0 else [])


def test_overlapping_treatment_uses_the_cumulative_latest_end() -> None:
    # The short nested prescription must not hide the initial 60h coverage.
    result = sustained(treatments((1, 50, 72), (1, 10, 11), (1, 0, 60)))
    assert onsets(result) == [(1, at(0), 1.0)]


@pytest.mark.parametrize("missing_end_start", [10, 72])
def test_missing_end_invalidates_a_window_even_when_another_treatment_covers_it(missing_end_start: int) -> None:
    result = sustained(treatments((1, 0, 72), (1, missing_end_start, None)))
    assert onsets(result) == []


@pytest.mark.parametrize("end", ["2024-01-13 00:00:00", "2024-01-13T00:00:00", "2024-01-13 00:00:00.000000"])
def test_coverage_end_accepts_iso_datetimes(end: str) -> None:
    antibiotics = treatments((1, 0, None)).with_columns(coverage_end=pl.lit(end))
    assert onsets(sustained(antibiotics)) == [(1, at(0), 1.0)]


def test_invalid_non_null_coverage_end_fails_loudly() -> None:
    antibiotics = treatments((1, 0, None)).with_columns(coverage_end=pl.lit("not a datetime"))
    with pytest.raises(pl.exceptions.PolarsError):
        sustained(antibiotics).collect()


def test_sustained_treatment_reports_missing_coverage_end() -> None:
    with pytest.raises(ValueError, match="coverage_end"):
        sustained(treatments((1, 0, 72)).drop("coverage_end"))


def test_duplicate_starts_use_the_latest_end_independently_of_order() -> None:
    rows = [(1, 0, 1), (1, 0, 48), (1, 0, 48)]
    for ordered in (rows, list(reversed(rows))):
        assert onsets(sustained(treatments(*ordered))) == [(1, at(0), 1.0)]


def test_missing_end_at_a_duplicate_start_invalidates_the_window() -> None:
    rows = [(1, 0, None), (1, 0, 48)]
    for ordered in (rows, list(reversed(rows))):
        assert onsets(sustained(treatments(*ordered))) == []


def test_sustained_treatment_assesses_every_start() -> None:
    result = sustained(treatments((1, 0, 120), (1, 24, 120)))
    assert onsets(result) == [(1, at(0), 1.0), (1, at(24), 1.0)]


@pytest.mark.parametrize(
    ("death_hour", "flag", "qualifies"), [(25, 1, True), (25 + 1 / 3600, 1, False), (25, 0, False)]
)
def test_death_shortens_the_horizon_with_the_same_gap_boundary(death_hour: float, flag: float, qualifies: bool) -> None:
    death = events((1, death_hour, flag))
    result = sustained(treatments((1, 0, 1)), death)
    assert onsets(result) == ([(1, at(0), 1.0)] if qualifies else [])


def test_treatment_after_death_is_excluded() -> None:
    death = events((1, 20, 1))
    result = sustained(treatments((1, 0, 1), (1, 30, 120)), death)
    assert onsets(result) == [(1, at(0), 1.0)]


def test_valueless_death_markers_shorten_the_window_without_icu_metadata() -> None:
    death = events((1, 20, None))
    result = sustained(treatments((1, 0, 1)), death)
    assert onsets(result) == [(1, at(0), 1.0)]


def test_treatment_combines_subject_records_and_death_applies_to_the_entire_subject() -> None:
    antibiotics = treatments((1, 0, 24), (1, 24, 72), (2, 0, 1))
    assert onsets(sustained(antibiotics)) == [(1, at(0), 1.0), (1, at(24), 1.0)]
    death = events((1, 20, None))
    assert onsets(sustained(antibiotics, death)) == [(1, at(0), 1.0)]


def test_treatment_coverage_does_not_cross_subjects() -> None:
    assert onsets(sustained(treatments((1, 0, 24), (2, 24, 48)))) == []


def test_sustained_treatment_window_and_gap_are_configurable() -> None:
    antibiotics = treatments((1, 0, 36))
    assert onsets(sustained(antibiotics, antibiotic_window="48h", max_gap="12h")) == [(1, at(0), 1.0)]
    assert onsets(sustained(antibiotics, antibiotic_window="48h", max_gap="11h")) == []
    assert onsets(sustained(treatments((1, 0, 72)), max_gap="0h")) == [(1, at(0), 1.0)]


@pytest.mark.parametrize(
    ("parameter", "value"),
    [
        ("antibiotic_window", "invalid"),
        ("antibiotic_window", "72 h"),
        ("antibiotic_window", "0h"),
        ("antibiotic_window", "-1h"),
        ("antibiotic_window", "1i"),
        ("antibiotic_window", "1d1i"),
        ("antibiotic_window", 72),
        ("max_gap", "invalid"),
        ("max_gap", "-1h"),
        ("max_gap", "0i"),
        ("max_gap", "1i"),
        ("max_gap", "5i"),
        ("max_gap", "1i1h"),
        ("max_gap", 24),
    ],
)
def test_invalid_treatment_durations_fail_at_construction(parameter: str, value: str | int) -> None:
    with pytest.raises(ValueError, match=parameter):
        make(SustainedAntibioticsTransformer, **{parameter: value})


def test_sustained_treatment_handles_missing_and_empty_inputs(tmp_path: Path) -> None:
    transformer = make(SustainedAntibioticsTransformer)
    assert onsets(transformer.transform({})) == []
    assert onsets(sustained(scanned(treatments(), tmp_path / "antibiotics.parquet"))) == []


def test_empty_death_input_leaves_the_full_horizon(tmp_path: Path) -> None:
    death = scanned(events(), tmp_path / "death.parquet")
    assert onsets(sustained(treatments((1, 0, 48)), death)) == [(1, at(0), 1.0)]


def test_only_sustained_treatment_pairs_with_a_culture_given_an_antibiotic_window() -> None:
    """Subject 1's treatment covers 48 h of its 72 h window, subject 2's only 1 h; both have a culture 10 h later.

    Subject 3's 1 h course is sustained because death 2 h later shortens its window.
    """
    inputs = {
        "antibiotics": treatments((1, 0, 48), (2, 0, 1), (3, 0, 1)),
        "body_fluid_sampling": events((1, 10, 1), (2, 10, 1), (3, 1, 1)),
        "death": events((3, 2, None)),
    }
    assert onsets(make(AntibioticsWithCultureTransformer).transform(inputs)) == [
        (1, at(0), 1.0),
        (2, at(0), 1.0),
        (3, at(0), 1.0),
    ]
    sustained_only = make(AntibioticsWithCultureTransformer, antibiotic_window="72h").transform(inputs)
    assert onsets(sustained_only) == [(1, at(0), 1.0), (3, at(0), 1.0)]
    assert onsets(make(AntibioticsWithCultureTransformer, antibiotic_window="72h", max_gap="1h").transform(inputs)) == [
        (3, at(0), 1.0)
    ]


def test_sustained_pairing_reports_missing_coverage_end() -> None:
    inputs = {"antibiotics": events((1, 0, 1)), "body_fluid_sampling": events((1, 1, 1))}
    with pytest.raises(ValueError, match="coverage_end"):
        make(AntibioticsWithCultureTransformer, antibiotic_window="72h").transform(inputs).collect()


def test_max_gap_without_an_antibiotic_window_fails_at_construction() -> None:
    with pytest.raises(ValueError, match="max_gap applies only with antibiotic_window"):
        make(AntibioticsWithCultureTransformer, max_gap="24h")


@pytest.mark.parametrize(
    ("transformer", "kwargs"),
    [
        (SustainedAntibioticsTransformer, {"max_gaps": "1h"}),
        (SustainedAntibioticsTransformer, {"point_sources": "infusiondrug"}),
        (AntibioticsWithCultureTransformer, {"max_gaps": "1h"}),
        (Sepsis3Transformer, {"sofa_increse": 3}),
    ],
)
def test_unrecognised_infection_parameters_fail_at_construction(
    transformer: type[Sepsis3Transformer | AntibioticsWithCultureTransformer | SustainedAntibioticsTransformer],
    kwargs: dict[str, Any],
) -> None:
    with pytest.raises(TypeError):
        make(transformer, **kwargs)


def classify(sofa: pl.LazyFrame, infection: pl.LazyFrame | None = None, **kwargs: Any) -> pl.LazyFrame:
    return make(Sepsis3Transformer, **kwargs).transform(
        {"sofa": sofa, "suspected_infection": infection if infection is not None else events((1, 0, 1))}
    )


def test_sustained_treatment_feeds_the_existing_sepsis_rule() -> None:
    infection = sustained(treatments((1, 0, 48)))
    assert onsets(infection) == [(1, at(0), 1.0)]
    assert onsets(classify(events((1, -1, 1), (1, 4, 3)), infection)) == [(1, at(4), 1.0)]


def test_elevated_initial_sofa_does_not_imply_a_rise_from_zero() -> None:
    assert onsets(classify(events((1, -24, 5), (1, 0, 5), (1, 24, 5)))) == []


def test_baseline_is_the_running_minimum_not_the_first_score() -> None:
    result = classify(events((1, -24, 5), (1, -12, 3), (1, -1, 4), (1, 4, 5), (1, 8, 6)))
    assert onsets(result) == [(1, at(4), 1.0)]


def test_a_future_low_score_cannot_create_an_earlier_sepsis_onset() -> None:
    assert onsets(classify(events((1, -24, 5), (1, 0, 3), (1, 24, 4)))) == []


def test_baseline_does_not_leak_from_before_the_infection_window() -> None:
    assert onsets(classify(events((1, -49, 0), (1, -48, 5), (1, 0, 6)))) == []


@pytest.mark.parametrize("rise_hour", [-47, 24, 24 + 1 / 3600])
def test_infection_window_includes_minus_48_and_plus_24_hours(rise_hour: float) -> None:
    result = classify(events((1, -48, 0), (1, rise_hour, 2)))
    assert onsets(result) == ([(1, at(rise_hour), 1.0)] if rise_hour <= 24 else [])


def test_later_infection_is_assessed_when_the_first_window_does_not_qualify() -> None:
    result = classify(
        events((1, -1, 0), (1, 0, 0), (1, 60, 0), (1, 100, 2)),
        events((1, 100, 1), (1, 0, 1)),
    )
    assert onsets(result) == [(1, at(100), 1.0)]


def test_each_window_returns_its_first_onset_and_subjects_are_independent() -> None:
    result = classify(
        events((1, 100, 2), (1, 60, 0), (1, 0, 2), (1, -1, 0), (2, 0, 5), (2, 1, 5)),
        events((1, 100, 1), (1, 0, 1), (2, 0, 1)),
    )
    assert onsets(result) == [(1, at(0), 1.0), (1, at(100), 1.0)]


def test_overlapping_infection_windows_have_independent_baselines() -> None:
    result = classify(
        events((1, -1, 0), (1, 0, 2), (1, 1, 2), (1, 50, 4)),
        events((1, 0, 1), (1, 48, 1)),
    )
    assert onsets(result) == [(1, at(0), 1.0), (1, at(50), 1.0)]


def test_overlapping_windows_emit_one_copy_per_subject_and_onset() -> None:
    result = classify(
        events((1, -1, 0), (1, 2, 2), (1, 3, 3), (2, -1, 0), (2, 2, 2)),
        events((1, 0, 1), (1, 1, 1), (2, 0, 1)),
    )
    assert onsets(result) == [(1, at(2), 1.0), (2, at(2), 1.0)]


def test_duplicate_scores_are_order_independent_and_missing_scores_are_not_zero() -> None:
    rows = [(1, -24, None), (1, 0, 3), (1, 0, 5), (1, 1, float("nan")), (1, 2, 6)]
    assert onsets(classify(events(*rows))) == []
    assert onsets(classify(events(*reversed(rows)))) == []


def test_sofa_increase_is_configurable() -> None:
    sofa = events((1, -1, 0), (1, 0, 2), (1, 1, 3))
    assert onsets(classify(sofa, sofa_increase=3)) == [(1, at(1), 1.0)]


@pytest.mark.parametrize("threshold", [0, -1, float("nan"), float("inf")])
def test_invalid_increase_threshold_fails_loudly(threshold: float) -> None:
    with pytest.raises(ValueError, match="sofa_increase"):
        make(Sepsis3Transformer, sofa_increase=threshold)


@pytest.mark.parametrize("missing", ["sofa", "suspected_infection"])
def test_missing_sepsis_input_returns_typed_empty_events(missing: str) -> None:
    inputs = {"sofa": events((1, 0, 0), (1, 1, 2)), "suspected_infection": events((1, 0, 1))}
    del inputs[missing]
    result = make(Sepsis3Transformer).transform(inputs).collect()
    assert result.is_empty()
    assert result.schema == {"subject_id": pl.Int64, "time": pl.Datetime("us"), "numeric_value": pl.Float32}


@pytest.mark.parametrize("empty", ["sofa", "suspected_infection"])
def test_empty_sepsis_input_produces_no_onsets(tmp_path: Path, empty: str) -> None:
    inputs = {"sofa": events((1, 0, 0), (1, 1, 2)), "suspected_infection": events((1, 0, 1))}
    inputs[empty] = scanned(events(), tmp_path / f"{empty}.parquet")
    assert onsets(make(Sepsis3Transformer).transform(inputs)) == []


# --- Rise on the SOFA components ---------------------------------------------------------------


def scored(**components: tuple[tuple[int, float, float], ...]) -> dict[str, pl.LazyFrame]:
    """Component score events by component name, each row (subject, hour, score)."""
    return {name: events(*rows) for name, rows in components.items()}


def sofa_total(components: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
    concept = ConceptConfig(name="sofa", version="1.0.0")
    config = ComplexDatasetConceptConfig(name="sofa", version="1.0", dataset="synthetic", concept_transformer="unused")
    return SofaTransformer(concept, config, cast(ConceptStep, None)).transform(components)


def rises(
    components: dict[str, pl.LazyFrame], infection: pl.LazyFrame | None = None, **kwargs: Any
) -> dict[str, list[tuple[int, datetime, float]]]:
    """Onsets with the rise measured on the SOFA total of ``components`` and on the components themselves."""
    infection = infection if infection is not None else events((1, 0, 1))
    total = make(Sepsis3Transformer).transform({"sofa": sofa_total(components), "suspected_infection": infection})
    by_component = make(Sepsis3Transformer, rise="components", **kwargs).transform(
        {**components, "suspected_infection": infection}
    )
    return {"total": onsets(total), "components": onsets(by_component)}


def test_a_component_scored_after_the_others_raises_only_the_total() -> None:
    """Cardiovascular SOFA 0 at minute 5 and respiratory SOFA 2 at minute 10: the total goes 0 -> 2.

    On the components, respiratory SOFA takes its first score in the window at minute 5 too, so
    nothing changes. A component first scored late at a high value raises nothing either.
    """
    components = scored(sofa_cardiovascular=((1, 5 / 60, 0),), sofa_respiratory=((1, 10 / 60, 2),))
    assert rises(components) == {"total": [(1, at(10 / 60), 1.0)], "components": []}


def test_a_component_scored_again_after_its_score_expired_raises_only_the_total() -> None:
    """Liver SOFA 2 at -40 h drops out of its 24 h window, so the total falls to 0, and returns at +10 h."""
    components = scored(
        sofa_liver=((1, -40, 2), (1, 10, 2)),
        sofa_cardiovascular=((1, -40, 0), (1, -10, 0), (1, 0, 0)),
    )
    assert rises(components) == {"total": [(1, at(10), 1.0)], "components": []}


def test_a_component_score_that_expires_does_not_hide_a_rise_in_another() -> None:
    """Liver SOFA 2 at -40 h has expired when coagulation SOFA goes 0 -> 3 at +10 h.

    The total goes 2 -> 3, a rise of 1. On the components, liver SOFA keeps its last score.
    """
    components = scored(sofa_liver=((1, -40, 2),), sofa_coagulation=((1, -40, 0), (1, 10, 3)))
    assert rises(components) == {"total": [], "components": [(1, at(10), 1.0)]}


def test_a_scored_component_that_worsens_raises_both() -> None:
    components = scored(sofa_coagulation=((1, -1, 0), (1, 5, 3)), sofa_cardiovascular=((1, -1, 0), (1, 5, 0)))
    assert rises(components) == {"total": [(1, at(5), 1.0)], "components": [(1, at(5), 1.0)]}


def test_component_scores_are_filled_within_their_infection_window_only() -> None:
    """Liver SOFA 0 at -1 h belongs to the window of the infection at 0 h, not to the one at 200 h.

    In the later window liver SOFA is first scored at 170 h, at 3, so it is 3 at 160 h too.
    """
    components = scored(
        sofa_liver=((1, -1, 0), (1, 170, 3)),
        sofa_cardiovascular=((1, -1, 0), (1, 160, 0), (1, 170, 0)),
    )
    result = rises(components, events((1, 0, 1), (1, 200, 1)))
    assert result == {"total": [(1, at(170), 1.0)], "components": []}


def test_component_scores_are_filled_per_subject() -> None:
    """Subject 2's respiratory SOFA is first scored at 1 h; subject 1's score at 0 h is not its own."""
    components = scored(sofa_respiratory=((1, 0, 0), (2, 1, 2)), sofa_cardiovascular=((2, 0, 0),))
    result = rises(components, events((1, 0, 1), (2, 0, 1)))
    assert result == {"total": [(2, at(1), 1.0)], "components": []}


def test_terms_select_the_components_and_an_absent_one_counts_zero() -> None:
    """Only respiratory SOFA rises; ``terms`` leaves it out and names liver SOFA, which has no input."""
    components = scored(sofa_coagulation=((1, -1, 0), (1, 5, 0)), sofa_respiratory=((1, -1, 0), (1, 5, 3)))
    inputs = {**components, "suspected_infection": events((1, 0, 1))}
    selected = make(Sepsis3Transformer, rise="components", terms=["sofa_coagulation", "sofa_liver"])
    assert onsets(selected.transform(inputs)) == []
    assert onsets(make(Sepsis3Transformer, rise="components").transform(inputs)) == [(1, at(5), 1.0)]


def test_sofa_window_sets_how_long_a_component_score_stays_the_worst() -> None:
    """Coagulation SOFA 3 at -20 h, 0 at -5 h and 3 at +2 h: the worst within 24 h never drops."""
    components = scored(sofa_coagulation=((1, -20, 3), (1, -5, 0), (1, 2, 3)))
    assert rises(components)["components"] == []
    assert rises(components, sofa_window="1h")["components"] == [(1, at(2), 1.0)]


@pytest.mark.parametrize("missing", ["suspected_infection", "components"])
def test_component_rise_without_its_inputs_returns_typed_empty_events(missing: str) -> None:
    inputs: dict[str, pl.LazyFrame] = {"suspected_infection": events((1, 0, 1))}
    if missing == "suspected_infection":
        inputs = scored(sofa_coagulation=((1, -1, 0), (1, 5, 3)))
    result = make(Sepsis3Transformer, rise="components").transform(inputs).collect()
    assert result.is_empty()
    assert result.schema == {"subject_id": pl.Int64, "time": pl.Datetime("us"), "numeric_value": pl.Float32}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"rise": "component"}, "rise"),
        ({"rise": None}, "rise"),
        ({"terms": ["sofa_liver"]}, "terms"),
        ({"sofa_window": "24h"}, "sofa_window"),
        ({"rise": "components", "terms": "sofa_liver"}, "terms"),
        ({"rise": "components", "terms": []}, "terms"),
        ({"rise": "components", "sofa_window": "0h"}, "sofa_window"),
        ({"rise": "components", "sofa_window": "24 h"}, "sofa_window"),
    ],
)
def test_invalid_rise_options_fail_at_construction(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make(Sepsis3Transformer, **kwargs)
