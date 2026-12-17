"""Suspected infection and Sepsis-3 using explicit evidence rules.

By default, infection pairs antibiotics with body-fluid sampling: sampling must
follow antibiotics within 24h, or antibiotics must follow sampling within
72h. The earlier event dates the suspicion. Sepsis requires an observed SOFA
increase of at least two points within [suspicion - 48h, suspicion + 24h],
relative to the running minimum *inside that window*. An elevated initial
SOFA alone does not qualify. Every infection window is assessed independently
and contributes its first qualifying onset. Selecting a first event per
patient or episode is left to downstream processing. The rise is measured on
the sum of the SOFA components; a component not yet scored counts 0 only once
the subject has been observed for an observation period (default 1h), so the
order in which organs are first recorded raises nothing.

The sustained-antibiotic rule follows YAIB-cohorts' treatment continuity rule
across each subject, extending its death exception to any recorded death. It
dates suspicion on its own, or restricts the antibiotics paired with sampling.

These are retrospective event labels, not real-time alarms: dating an event
earlier than the antibiotic/culture pair's confirmation uses later evidence.
They operate on WeavEHR's continuous concept timestamps, without ricu's hourly
resampling. All calculations partition by subject_id;
callers needing independent admission/stay episodes must supply episode-scoped
subjects upstream.

Sources: ricu/callback-sep3.R and YAIB-cohorts/callback-sepsis.R;
pinned revisions and scope are recorded in configs/SOURCES.md.
"""

import math
from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl

from weavehr.logging import get_logger
from weavehr.steps.concept.transformer.base import BaseConceptTransformer
from weavehr.steps.concept.transformer.sofa import SofaTransformer

if TYPE_CHECKING:
    from weavehr.steps.concept.config.complex import ComplexDatasetConceptConfig
    from weavehr.steps.concept.config.concept import ConceptConfig
    from weavehr.steps.concept.step import ConceptStep

logger = get_logger(__name__)


def _empty_events() -> pl.LazyFrame:
    return pl.LazyFrame(schema={"subject_id": pl.Int64, "time": pl.Datetime("us"), "numeric_value": pl.Float32})


def _check_duration(name: str, value: object, *, positive: bool) -> None:
    """Raise ValueError unless ``value`` is a (positive or non-negative) Polars temporal duration string."""
    message = f"{name} must be a {'positive' if positive else 'non-negative'} Polars temporal duration string"
    if not isinstance(value, str) or "i" in value:
        raise ValueError(message)
    try:
        elapsed = pl.select(pl.datetime(2000, 1, 1).dt.offset_by(value) - pl.datetime(2000, 1, 1)).item()
    except pl.exceptions.PolarsError as exc:
        raise ValueError(message) from exc
    if elapsed < timedelta(0) or (positive and elapsed == timedelta(0)):
        raise ValueError(message)


def _markers(frame: pl.LazyFrame, *metadata: str | pl.Expr) -> pl.LazyFrame:
    """Normalize positive/valueless markers; explicit false values are absent."""
    value = pl.col("numeric_value")
    return (
        frame.filter(value.is_null() | (value.is_finite() & (value > 0)))
        .select(pl.col("subject_id").cast(pl.Int64), pl.col("time").cast(pl.Datetime("us")), *metadata)
        .drop_nulls(["subject_id", "time"])
    )


def _check_levels(name: str, levels: object) -> None:
    """Raise ValueError unless ``levels`` is ``None`` or a non-empty list of level names."""
    if levels is not None and (
        isinstance(levels, str)
        or not isinstance(levels, list)
        or not levels
        or not all(isinstance(level, str) and level for level in levels)
    ):
        raise ValueError(f"{name} must be a non-empty list of level names")


def _with_levels(frame: pl.LazyFrame, levels: list[str] | None) -> pl.LazyFrame:
    """Rows whose concept code carries one of ``levels`` (``<name>//<level>``); every row without ``levels``."""
    if levels is None:
        return frame
    code = pl.col("code").cast(pl.String)
    return frame.filter(pl.any_horizontal([code.str.ends_with(f"//{level}") for level in levels]))


def _sustained_starts(antibiotics: pl.LazyFrame, deaths: pl.LazyFrame, window: str, max_gap: str) -> pl.LazyFrame:
    """Antibiotic starts (``subject_id``, ``time``) of sustained treatment, YAIB-cohorts' ``abx_cont``.

    A start qualifies when, over the following ``window``, no gap between the latest ``coverage_end`` so far and the
    next start (or the window end) exceeds ``max_gap``. A missing end invalidates every window containing it. The
    first of the ``deaths`` shortens the window and excludes later antibiotics.
    """
    missing = {"coverage_end"} - set(antibiotics.collect_schema().names())
    if missing:
        raise ValueError(f"Sustained antibiotics require mapping extension columns: {sorted(missing)}")
    end = pl.col("coverage_end").str.to_datetime(time_unit="us").alias("end")
    starts = (
        _markers(antibiotics, end)
        .group_by("subject_id", "time")
        .agg(pl.when(pl.col("end").is_null().any()).then(None).otherwise(pl.col("end").max()).alias("end"))
    )
    first_death = _markers(deaths).group_by("subject_id").agg(death_time=pl.col("time").min())

    # YAIB's gap: the next start (the window end for the last row) minus the latest end so far.
    horizon = pl.min_horizontal(pl.col("time").dt.offset_by(window), "death_time").first()
    next_start = pl.col("time").shift(-1).fill_null(horizon)
    covered_until = pl.col("end").dt.offset_by(max_gap).cum_max()
    return (
        starts.join(first_death, on="subject_id", how="left")
        .filter(pl.col("death_time").is_null() | (pl.col("time") <= pl.col("death_time")))
        .sort("subject_id", "time")
        .rolling("time", group_by="subject_id", period=window, offset="0h", closed="both")
        .agg((next_start <= covered_until).fill_null(False).all().alias("continuous"))
        .filter("continuous")
        .select("subject_id", "time")
    )


class AntibioticsWithCultureTransformer(BaseConceptTransformer):
    """Pair antibiotics and body-fluid sampling, dating each earlier event.

    Inputs are ``antibiotics`` and ``body_fluid_sampling`` marker concepts.
    Every earlier event is matched to its next partner, as in ricu's forward
    rolling joins, including simultaneous events and both time boundaries.
    A partner need not be unique across pairs; duplicate onset times collapse.
    Positive cultures are not required. Missing either input produces no
    suspected-infection events.

    ``sampling_levels`` keeps only the cultures whose ``body_fluid_sampling``
    code carries one of these levels, e.g. ``[diagnostic]`` to leave out
    screening cultures taken by protocol. ``antibiotic_levels`` likewise keeps
    only the ``antibiotics`` with one of these levels, e.g. ``[administration]``.
    By default every culture and antibiotic counts, as in ricu.

    With ``antibiotic_window``, only the starts of sustained antibiotic
    treatment pair, as YAIB-cohorts pairs its ``abx_cont`` with sampling
    (``si_mode = "and"``): see :class:`SustainedAntibioticsTransformer`, whose
    ``max_gap`` (default 24h) and optional ``death`` events apply alike.
    """

    strict_dependencies = False

    def __init__(
        self,
        concept: "ConceptConfig",
        complex_config: "ComplexDatasetConceptConfig",
        step: "ConceptStep",
        *,
        sampling_levels: list[str] | None = None,
        antibiotic_levels: list[str] | None = None,
        antibiotic_window: str | None = None,
        max_gap: str | None = None,
    ) -> None:
        super().__init__(concept, complex_config, step)
        _check_levels("sampling_levels", sampling_levels)
        _check_levels("antibiotic_levels", antibiotic_levels)
        if antibiotic_window is None and max_gap is not None:
            raise ValueError("max_gap applies only with antibiotic_window")
        if antibiotic_window is not None:
            _check_duration("antibiotic_window", antibiotic_window, positive=True)
        max_gap = max_gap or "24h"
        _check_duration("max_gap", max_gap, positive=False)
        self._sampling_levels = sampling_levels
        self._antibiotic_levels = antibiotic_levels
        self._antibiotic_window = antibiotic_window
        self._max_gap = max_gap

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        required = {"antibiotics", "body_fluid_sampling"}
        if missing := required - dependencies.keys():
            logger.warning("Suspected infection requires %s; producing no events.", sorted(missing))
            return _empty_events()

        antibiotics = _with_levels(dependencies["antibiotics"], self._antibiotic_levels)
        if self._antibiotic_window is None:
            antibiotics = _markers(antibiotics).unique()
        else:
            death = dependencies.get("death", _empty_events())
            antibiotics = _sustained_starts(antibiotics, death, self._antibiotic_window, self._max_gap)
        antibiotics = antibiotics.sort("subject_id", "time")
        sampling = _with_levels(dependencies["body_fluid_sampling"], self._sampling_levels)
        sampling = _markers(sampling).unique().sort("subject_id", "time")

        def pair(earlier: pl.LazyFrame, later: pl.LazyFrame, window: str) -> pl.LazyFrame:
            return (
                earlier.join_asof(
                    later.rename({"time": "partner_time"}),
                    left_on="time",
                    right_on="partner_time",
                    by="subject_id",
                    strategy="forward",
                    tolerance=window,
                    check_sortedness=False,
                )
                .filter(pl.col("partner_time").is_not_null())
                .select("subject_id", "time")
            )

        return (
            pl.concat([pair(antibiotics, sampling, "24h"), pair(sampling, antibiotics, "72h")])
            .unique()
            .with_columns(numeric_value=pl.lit(1, dtype=pl.Float32))
            .sort("subject_id", "time")
        )


class SustainedAntibioticsTransformer(BaseConceptTransformer):
    """Date suspected infection from sustained antibiotic treatment.

    ``antibiotics`` markers carry ``coverage_end`` (an ISO datetime string)
    from the dataset mapping. Each start qualifies when, over
    the following ``antibiotic_window``, no gap between the latest end so far
    and the next start (or the window end) exceeds ``max_gap``. A missing end
    invalidates every window containing it. Optional ``death`` markers shorten
    the window and exclude later antibiotics across the subject, extending
    YAIB's ICU-death exception. Continuity is grouped by subject, allowing
    treatment across ICU stays within eICU's hospital-admission subjects.

    Source: YAIB-cohorts/callback-sepsis.R; see configs/SOURCES.md.
    """

    strict_dependencies = False

    def __init__(
        self,
        concept: "ConceptConfig",
        complex_config: "ComplexDatasetConceptConfig",
        step: "ConceptStep",
        *,
        antibiotic_window: str = "72h",
        max_gap: str = "24h",
    ) -> None:
        super().__init__(concept, complex_config, step)
        _check_duration("antibiotic_window", antibiotic_window, positive=True)
        _check_duration("max_gap", max_gap, positive=False)
        self._antibiotic_window = antibiotic_window
        self._max_gap = max_gap

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        if "antibiotics" not in dependencies:
            logger.warning("Suspected infection requires antibiotics; producing no events.")
            return _empty_events()

        death = dependencies.get("death", _empty_events())
        return (
            _sustained_starts(dependencies["antibiotics"], death, self._antibiotic_window, self._max_gap)
            .with_columns(numeric_value=pl.lit(1, dtype=pl.Float32))
            .sort("subject_id", "time")
        )


class Sepsis3Transformer(BaseConceptTransformer):
    """First qualifying SOFA rise in every suspected-infection window.

    The dependencies are ``suspected_infection`` and the SOFA components. Each
    component takes its worst score in ``[t - sofa_window, t]`` (default 24h) at
    the times the total is evaluated, as
    :class:`~weavehr.steps.concept.transformer.sofa.SofaTransformer` sums them.
    An onset is the first time in an inclusive -48/+24h window around a
    suspected infection at which their sum exceeds its running minimum in that
    window by ``sofa_increase`` (default 2).

    Observation starts at a subject's first component score, and again at the
    first score after ``observation_gap`` (default 72h) without any. A component
    without a score in its SOFA window counts 0, as in the SOFA total, once the
    observation has lasted ``observation_period`` (default 1h): an organ that
    could have been recorded and was not is taken as normal, so its first score
    can be a rise. A component first scored within the observation period takes
    that score at the times before it, so the order in which organs are first
    recorded raises nothing. A score that expires counts 0 again.
    ``observation_period: 0h`` counts every unscored component 0, as the SOFA
    total does.

    Overlapping windows reporting the same subject and onset time produce one
    event; later distinct onsets are retained. Selecting a first onset per
    patient or episode is left downstream.
    """

    strict_dependencies = False

    def __init__(
        self,
        concept: "ConceptConfig",
        complex_config: "ComplexDatasetConceptConfig",
        step: "ConceptStep",
        *,
        sofa_increase: float = 2,
        observation_period: str = "1h",
        observation_gap: str = "72h",
        sofa_window: str = "24h",
    ) -> None:
        super().__init__(concept, complex_config, step)
        if not math.isfinite(sofa_increase) or sofa_increase <= 0:
            raise ValueError("sofa_increase must be finite and positive")
        _check_duration("observation_period", observation_period, positive=False)
        _check_duration("observation_gap", observation_gap, positive=True)
        _check_duration("sofa_window", sofa_window, positive=True)
        self._sofa_increase = sofa_increase
        self._observation_period = observation_period
        self._observation_gap = observation_gap
        self._sofa_window = sofa_window

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        if "suspected_infection" not in dependencies:
            logger.warning("Sepsis-3 requires suspected_infection; producing no events.")
            return _empty_events()
        if "sofa" in dependencies:
            raise ValueError("Sepsis3Transformer reads the SOFA components: list them instead of the sofa total")
        components = [name for name in dependencies if name != "suspected_infection"]
        if not components:
            logger.warning("Sepsis-3 requires the SOFA components; producing no events.")
            return _empty_events()
        scores = SofaTransformer(
            self._concept, self._complex_config, self._step, window=self._sofa_window, terms=components
        ).component_scores(dependencies)
        windows = self._windows(dependencies["suspected_infection"])
        return self._first_rises(self._in_windows(self._observed(scores, components), windows))

    def _observed(self, scores: pl.LazyFrame, components: list[str]) -> pl.LazyFrame:
        """``scores`` with the components filled as the observation period sets, and their sum as ``sofa``."""
        previous = pl.col("time").shift(1).over("subject_id")
        observation = ["subject_id", "observation"]
        until = pl.col("time").min().over(observation).dt.offset_by(self._observation_period)
        filled = []
        for name in components:
            first = pl.col("time").filter(pl.col(name).is_not_null()).min().over(observation)
            filled.append(
                pl.when(pl.col(name).is_not_null())
                .then(pl.col(name))
                .when((pl.col("time") < first) & (first < until))
                .then(pl.col(name).drop_nulls().first().over(observation))
                .otherwise(0)
                .alias(name)
            )
        return (
            scores.filter(pl.any_horizontal([pl.col(name).is_not_null() for name in components]))
            .sort("subject_id", "time")
            .with_columns(
                observation=(previous.is_null() | (pl.col("time") >= previous.dt.offset_by(self._observation_gap)))
                .cum_sum()
                .over("subject_id")
            )
            .with_columns(filled)
            .with_columns(pl.sum_horizontal(components).alias("sofa"))
        )

    @staticmethod
    def _windows(infection: pl.LazyFrame) -> pl.LazyFrame:
        return (
            _markers(infection)
            .unique()
            .rename({"time": "infection_time"})
            .with_columns(
                window_start=pl.col("infection_time").dt.offset_by("-48h"),
                window_end=pl.col("infection_time").dt.offset_by("24h"),
            )
            # Index each window by its dates to bound the join's candidates;
            # exact timestamp predicates below retain continuous-time semantics.
            .with_columns(window_day=pl.date_ranges(pl.col("window_start").dt.date(), pl.col("window_end").dt.date()))
            .explode("window_day")
        )

    @staticmethod
    def _in_windows(scores: pl.LazyFrame, windows: pl.LazyFrame) -> pl.LazyFrame:
        """Score rows (``subject_id``, ``time``, ...) of each infection window, sorted within it by time."""
        return (
            scores.with_columns(window_day=pl.col("time").dt.date())
            .join(windows, on=["subject_id", "window_day"], how="inner")
            .filter(pl.col("time").is_between("window_start", "window_end", closed="both"))
            .sort("subject_id", "infection_time", "time")
        )

    def _first_rises(self, rows: pl.LazyFrame) -> pl.LazyFrame:
        """The first row of each window whose ``sofa`` exceeds the running minimum by ``sofa_increase``."""
        return (
            rows.with_columns(baseline=pl.col("sofa").cum_min().over("subject_id", "infection_time"))
            .filter(pl.col("sofa") - pl.col("baseline") >= self._sofa_increase)
            .group_by("subject_id", "infection_time")
            .agg(pl.col("time").min())
            .select("subject_id", "time")
            .unique(subset=["subject_id", "time"])
            .with_columns(numeric_value=pl.lit(1, dtype=pl.Float32))
            .sort("subject_id", "time")
        )
