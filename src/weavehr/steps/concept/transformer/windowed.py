"""Reusable transformer for windowed features over continuous event streams.

Many complex concepts share a shape: they depend on a handful of other
concepts, align those event streams onto a common per-subject timeline, carry
each one onto that timeline with some *windowed aggregation* (last value within
a lookback, sum/max/mean over a trailing window, presence within a window), and
then compute an output from the aligned columns. The SOFA components, SAPS,
APACHE, Sepsis-3 suspected-infection windows and any "worst X over the past N
hours" concept all fit it, and none is expressible with the exact-key joins of
a ``derived`` concept.

:class:`WindowedConceptTransformer` provides that machinery once:

- union the dependency frames onto one continuous-time grid: every distinct
  ``(subject_id, time)`` at which *any* input was measured becomes a candidate
  evaluation point, with coincident records of one input collapsed;
- carry each input onto the grid via its :class:`Aggregation`;
- evaluate the subclass ``compute`` expression over the aligned columns;
- keep only rows at which a *trigger* input was measured (default: any input)
  and where ``compute`` produced a value.

Subclasses declare ``inputs`` (concept name -> aggregation), optionally
``triggers``, and a ``compute`` returning the ``numeric_value`` expression in
terms of the aligned input columns (referenced by concept name).

An :class:`Aggregation` receives the whole grid frame rather than returning a
single expression, so multi-stage features (segmentation, completeness flags)
are expressible; helper columns are namespaced ``__`` and dropped again.
"""

from collections.abc import Callable, Collection
from copy import copy
from logging import ERROR, WARNING
from re import escape
from typing import TYPE_CHECKING, Literal

import polars as pl

from weavehr.logging import get_logger
from weavehr.steps.concept.config.complex import ComplexDatasetConceptConfig
from weavehr.steps.concept.transformer.base import BaseConceptTransformer

if TYPE_CHECKING:
    from weavehr.steps.concept.config.concept import ConceptConfig
    from weavehr.steps.concept.step import ConceptStep

logger = get_logger(__name__)

_SUBJECT = "subject_id"
_TIME = "time"


def _grid_value() -> pl.Expr:
    """Round MEDS Float32 inputs to six significant digits before Float64 window arithmetic."""
    return pl.col("numeric_value").cast(pl.Float64).round_sig_figs(6)


def _event(name: str) -> str:
    return f"__event_{name}"


def _present(name: str) -> str:
    return f"__present_{name}"


def _ago(window: str) -> pl.Expr:
    """The instant ``window`` before each evaluation time."""
    return pl.col(_TIME).dt.offset_by(f"-{window}")


def _context(column: str) -> str:
    return f"__context_{column}"


def _optional_string(column: str) -> pl.Expr:
    return pl.coalesce(pl.col(f"^{escape(column)}$").cast(pl.String), pl.lit(None, dtype=pl.String))


class Aggregation:
    """Carries one input concept's events onto the evaluation grid.

    ``collapse`` combines several records of the input at the *same* timestamp
    into a single grid value. ``align`` turns that per-timestamp column into
    the windowed feature; it receives the grid (sorted by subject and time,
    with ``__present_<col>`` already computed) and must return it with ``col``
    replaced and any helper column removed again. Aggregations needing original
    rows, before coincident records or metadata are discarded, override
    ``align_events`` instead.

    Attributes:
        source: The dependency concept to read, when it differs from the name
            the aligned column is given. Set through :meth:`of`.
        context_columns: Optional string metadata carried onto the shared grid
            from all inputs, taking the latest non-null value per subject.
    """

    source: str | None = None
    context_columns: tuple[str, ...] = ()

    def of(self, concept: str) -> "Aggregation":
        """Return a copy of this aggregation reading from ``concept``.

        Lets one dependency be carried onto the grid several times under
        different windows, each as its own column::

            "creatinine": WindowedLocf("24h"),
            "creatinine_baseline": RollingMin("7d").of("creatinine"),
            "creatinine_48h_min": RollingMin("48h").of("creatinine"),
        """
        aliased = copy(self)
        aliased.source = concept
        return aliased

    def collapse(self, col: str) -> pl.Expr:
        return pl.col(col).drop_nulls().last()

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        raise NotImplementedError

    def align_events(self, lf: pl.LazyFrame, col: str, events: pl.LazyFrame | None) -> pl.LazyFrame:
        """Align onto the shared grid, optionally using the original source rows."""
        return self.align(lf, col)


class Locf(Aggregation):
    """Last observation carried forward, without expiry."""

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        return lf.with_columns(pl.col(col).forward_fill().over(_SUBJECT).alias(col))


class WindowedLocf(Aggregation):
    """Last observation carried forward, expiring after ``window``.

    The value is the most recent measurement at or before *t*, but only while
    that measurement is no older than ``window`` (inclusive at the boundary,
    matching ``join_asof(tolerance=...)``); otherwise the input reads as
    missing. This is the aggregation to use when a concept should reflect
    "what we currently know" but stale data must not be treated as current.
    ``aggregate`` resolves exact timestamp ties (default: last non-null value).
    """

    def __init__(self, window: str, *, aggregate: Callable[[pl.Expr], pl.Expr] = pl.Expr.last) -> None:
        self._window = window
        self._aggregate = aggregate

    def collapse(self, col: str) -> pl.Expr:
        return self._aggregate(pl.col(col).drop_nulls())

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        return lf.with_columns(
            pl.when(
                pl.when(pl.col(col).is_not_null()).then(pl.col(_TIME)).otherwise(None).forward_fill().over(_SUBJECT)
                >= _ago(self._window)
            )
            .then(pl.col(col).forward_fill().over(_SUBJECT))
            .otherwise(None)
            .alias(col)
        )


class ActiveState(Aggregation):
    """Combine current numeric values from independently tracked states.

    Numeric updates replace the preceding value of the same identifier;
    ``stop_when`` identifies stops. A known matching stop confirms preceding
    updates up to that stop. Otherwise values expire after ``window``, inclusive;
    ``None`` disables fallback expiry.
    Missing identifiers form one observation stream per subject/stay, using
    the configured fallback expiry. A null value that is not a stop marks the
    state as unknown from that time on: it ends the preceding value, as an
    expiry would, and adds nothing itself, neither a value nor a zero.
    Coincident updates, stops and unknowns use the update, irrespective of its
    numeric value, then the stop. Conflicting simultaneous updates use the
    largest value.

    Args:
        window: Timeout since the latest numeric update when no identified
            matching stop is available; None carries values until a stop/update.
        id_column: Name of the input column linking one state's updates and
            stop, e.g. ``stream_id`` for an infusion across rate changes.
            Its values need only be unique within the same subject and stay.
            Missing/null identifiers share one unidentified observation stream.
        stop_when: Boolean expression evaluated on the original input rows,
            e.g. ``pl.col("numeric_value") == 0`` or a source end flag. Null
            predicates are treated as false. Stops may have null numeric values.
        stay_column: Name of the input column identifying the encounter, e.g.
            ``stay_id``. It keeps a reused state identifier in a later stay
            separate. The latest non-null stay from any input selects the
            current encounter; without stay metadata, only subject scope is
            available. Both column arguments are field names, not ID values.
        aggregate: Polars expression reduction over current non-stop values
            from distinct states, including valid zeros and negatives. Defaults
            to ``pl.Expr.max``; use e.g. ``pl.Expr.sum`` to add concurrent values.
            If only known stops remain, yields zero; without current observations
            (unknown or expired states only), yields null.
    """

    def __init__(
        self,
        window: str | None,
        *,
        id_column: str,
        stop_when: pl.Expr,
        stay_column: str = "stay_id",
        aggregate: Callable[[pl.Expr], pl.Expr] = pl.Expr.max,
    ) -> None:
        self._window = window
        self._id_column = id_column
        self._stop_when = stop_when
        self._stay_column = stay_column
        self._aggregate = aggregate
        self.context_columns = (stay_column,)

    def align_events(self, lf: pl.LazyFrame, col: str, events: pl.LazyFrame | None) -> pl.LazyFrame:
        if events is None:
            return lf
        keys = [_SUBJECT, "__stay", "__state"]
        states = (
            events.select(
                pl.col(_SUBJECT).cast(pl.Int64),
                pl.col(_TIME).cast(pl.Datetime("us")),
                _grid_value().alias("__value"),
                _optional_string(self._stay_column).alias("__stay"),
                _optional_string(self._id_column).alias("__state"),
                self._stop_when.fill_null(False).alias("__is_stop"),
            )
            .group_by(*keys, _TIME)
            .agg(
                pl.col("__value").filter(~pl.col("__is_stop")).max(),
                (~pl.col("__is_stop") & pl.col("__value").is_not_null()).any().alias("__update"),
                pl.col("__is_stop").any().alias("__any_stop"),
            )
            # An update wins over a coincident stop, a stop over a coincident unknown.
            .with_columns(
                __is_stop=~pl.col("__update") & pl.col("__any_stop"),
                __is_unknown=~pl.col("__update") & ~pl.col("__any_stop"),
            )
            .sort(*keys, _TIME)
            .with_columns(
                __next=pl.col(_TIME).shift(-1).over(keys),
                __stop=pl.when(pl.col("__is_stop")).then(pl.col(_TIME)).otherwise(None).backward_fill().over(keys),
            )
            .with_columns(
                __expires=pl.when(
                    ~pl.col("__is_stop") & pl.col("__state").is_not_null() & pl.col("__stop").is_not_null()
                )
                .then(pl.col("__stop"))
                .otherwise(
                    pl.col(_TIME).dt.offset_by(self._window)
                    if self._window is not None
                    else pl.lit(None, dtype=pl.Datetime("us"))
                )
            )
            .rename({_SUBJECT: "__subject", _TIME: "__start", "__stay": "__state_stay"})
        )
        # An unknown state is current, so it ends the value before it, but adds nothing.
        known = ~pl.col("__is_stop") & ~pl.col("__is_unknown")
        current = (
            lf.select(_SUBJECT, _TIME, _context(self._stay_column))
            .join_where(
                states,
                pl.col(_SUBJECT) == pl.col("__subject"),
                pl.col(_context(self._stay_column)).eq_missing(pl.col("__state_stay"))
                | pl.col("__state_stay").is_null(),
                pl.col(_TIME) >= pl.col("__start"),
                pl.col("__expires").is_null() | (pl.col(_TIME) <= pl.col("__expires")),
                pl.col("__next").is_null() | (pl.col(_TIME) < pl.col("__next")),
            )
            .group_by(_SUBJECT, _TIME)
            .agg(
                pl.when(known.any())
                .then(self._aggregate(pl.col("__value").filter(known)))
                .when(pl.col("__is_stop").any())
                .then(0)
                .alias(col)
            )
        )
        return lf.drop(col).join(current, on=[_SUBJECT, _TIME], how="left").sort(_SUBJECT, _TIME)


class _Rolling(Aggregation):
    def __init__(self, window: str) -> None:
        self._window = window


class RollingSum(_Rolling):
    """Sum over the trailing window ``(t - window, t]``.

    With ``missing_is_zero=False`` (default) a window containing no records of
    the input yields null rather than 0, so downstream logic can distinguish
    "no data" from a genuine recorded total near zero.
    """

    def __init__(self, window: str, *, missing_is_zero: bool = False) -> None:
        super().__init__(window)
        self._missing_is_zero = missing_is_zero

    def collapse(self, col: str) -> pl.Expr:
        # sum coincident records, but keep null when none carry a value
        return pl.when(pl.col(col).is_not_null().any()).then(pl.col(col).sum()).otherwise(None)

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        total = pl.col(col).rolling_sum_by(_TIME, self._window, closed="right").over(_SUBJECT)
        if self._missing_is_zero:
            return lf.with_columns(total.fill_null(0).alias(col))
        count = (
            pl.col(col).is_not_null().cast(pl.Int32).rolling_sum_by(_TIME, self._window, closed="right").over(_SUBJECT)
        )
        return lf.with_columns(pl.when(count > 0).then(total).otherwise(None).alias(col))


class SegmentedRollingSum(_Rolling):
    """Trailing-window sum that only reports once the window is actually covered.

    Balance-type inputs (urine output above all) are recorded intermittently
    and their stream is interrupted by gaps — discharge and readmission, a
    period without a catheter, a stretch simply not charted. A naive 24h sum
    over such a stream reads a partially observed window as oliguria.

    Each subject's stream is therefore split into *segments* at every gap
    longer than ``gap`` between consecutive records of this input. The sum is
    reported only where both hold:

    - the current segment started at least ``window`` ago, so the trailing
      window lies wholly inside a period of observation, and
    - the most recent record is no older than ``gap``, so the segment is still
      running rather than already ended.

    Where they hold, a window with no records sums to 0 — real anuria, not
    missingness. Where they do not, the input reads as missing and the concept
    can fall back to its other inputs.

    A record without a value is an amount known to be unknown, e.g. urine
    collected over an interval whose source rate was out of range. Counting it
    as nothing would read the interval as anuria, so it opens a new segment at
    its time instead: no window reaching back across it is reported. It decides
    its timestamp even where another record of the input has a value then.

    ``gap`` defaults to ``window``.

    By default each record counts in full at its timestamp. With ``allocate``,
    a record's amount is spread evenly over the interval since the previous
    record of the input, the time over which it was collected, and a window
    counts only the part of that interval inside it. Coverage guarantees that
    previous record within the segment, and only the window's earliest record
    can reach back before the window opens. Records in full at their timestamp
    overstate a window whose earliest record was collected partly before it:
    charted every 4 h, a 6 h window holds 8 h of output.
    """

    def __init__(self, window: str, *, gap: str | None = None, allocate: bool = False) -> None:
        super().__init__(window)
        self._gap = gap or window
        self._allocate = allocate

    def collapse(self, col: str) -> pl.Expr:
        unknown = (pl.col(_event(col)).is_not_null() & pl.col(col).is_null()).any()
        return pl.when(unknown).then(None).when(pl.col(col).is_not_null().any()).then(pl.col(col).sum()).otherwise(None)

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        last, start = f"__last_{col}", f"__segment_start_{col}"
        unknown = pl.col(_present(col)) & pl.col(col).is_null()

        # time of the most recent record of this input at or before t; the grid
        # is unique per (subject, time), so its value one row back is the
        # *previous* record whenever the current row is itself a record
        lf = lf.with_columns(
            pl.when(pl.col(_present(col))).then(pl.col(_TIME)).otherwise(None).forward_fill().over(_SUBJECT).alias(last)
        )

        # a record opens a new segment if nothing precedes it, the preceding
        # record is more than `gap` old or its own amount is unknown
        lf = lf.with_columns(
            pl.when(
                pl.col(_present(col))
                & (
                    pl.col(last).shift(1).over(_SUBJECT).is_null()
                    | (pl.col(last).shift(1).over(_SUBJECT) < _ago(self._gap))
                )
                | unknown
            )
            .then(pl.col(_TIME))
            .otherwise(None)
            .forward_fill()
            .over(_SUBJECT)
            .alias(start)
        )

        total = pl.col(col).rolling_sum_by(_TIME, self._window, closed="right").over(_SUBJECT).fill_null(0)
        helpers = [last, start]
        if self._allocate:
            lf, before, more = self._collected_before_window(lf, col, last)
            total, helpers = total - before, helpers + more

        return lf.with_columns(
            pl.when((pl.col(start) <= _ago(self._window)) & (pl.col(last) >= _ago(self._gap)))
            .then(total)
            .otherwise(None)
            .alias(col)
        ).drop(helpers)

    def _collected_before_window(
        self, lf: pl.LazyFrame, col: str, last: str
    ) -> tuple[pl.LazyFrame, pl.Expr, list[str]]:
        """The part of the window's earliest record collected before the window opened, as an expression on the
        returned grid, with the helper columns it adds."""
        prev, first = f"__previous_{col}", f"__first_{col}"
        first_prev, first_amount = f"__first_previous_{col}", f"__first_amount_{col}"
        record_us = pl.when(pl.col(_present(col))).then(pl.col(_TIME).dt.epoch("us"))

        # at a record, the previous record's time (the grid is unique per subject and time, so `last` one row back)
        lf = lf.with_columns(
            pl.when(pl.col(_present(col))).then(pl.col(last).shift(1).over(_SUBJECT)).otherwise(None).alias(prev)
        )
        # the earliest record in the trailing window (t - window, t], with its previous record's time and amount
        lf = lf.with_columns(record_us.rolling_min_by(_TIME, self._window, closed="right").over(_SUBJECT).alias(first))
        records = lf.filter(pl.col(_present(col))).select(
            _SUBJECT,
            pl.col(_TIME).dt.epoch("us").alias(first),
            pl.col(prev).alias(first_prev),
            pl.col(col).alias(first_amount),
        )
        lf = lf.join(records, on=[_SUBJECT, first], how="left", maintain_order="left")

        first_time = pl.from_epoch(pl.col(first), time_unit="us")
        span = (first_time - pl.col(first_prev)).dt.total_microseconds()
        before = (_ago(self._window) - pl.col(first_prev)).dt.total_microseconds()
        part = (
            pl.when(pl.col(first_prev).is_not_null() & (span > 0) & (before > 0))
            .then(pl.col(first_amount) * before / span)
            .otherwise(0.0)
            .fill_null(0.0)
        )
        return lf, part, [prev, first, first_prev, first_amount]


class RollingMax(_Rolling):
    """Maximum (worst-high) over a trailing window.

    ``closed`` defaults to ``right`` for ``(t - window, t]``. SOFA uses
    ``both`` to include an observation exactly 24h old, as in ricu.
    """

    def __init__(self, window: str, *, closed: Literal["left", "right", "both", "none"] = "right") -> None:
        super().__init__(window)
        self._closed = closed

    def collapse(self, col: str) -> pl.Expr:
        return pl.col(col).max()

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        return lf.with_columns(
            pl.col(col).rolling_max_by(_TIME, self._window, closed=self._closed).over(_SUBJECT).alias(col)
        )


class RollingMin(_Rolling):
    """Minimum (worst-low) over the trailing window ``(t - window, t]``."""

    def collapse(self, col: str) -> pl.Expr:
        return pl.col(col).min()

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        return lf.with_columns(
            pl.col(col).rolling_min_by(_TIME, self._window, closed="right").over(_SUBJECT).alias(col)
        )


class RollingMean(_Rolling):
    """Mean over the trailing window ``(t - window, t]``."""

    def collapse(self, col: str) -> pl.Expr:
        return pl.col(col).mean()

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        return lf.with_columns(
            pl.col(col).rolling_mean_by(_TIME, self._window, closed="right").over(_SUBJECT).alias(col)
        )


class Exists(_Rolling):
    """Whether the input was recorded at all within the trailing window.

    Keys off event presence rather than ``numeric_value``, so marker concepts
    (antibiotics, cultures) that carry no value are detected.
    """

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        return lf.with_columns(
            (
                pl.col(_present(col)).cast(pl.Int32).rolling_sum_by(_TIME, self._window, closed="both").over(_SUBJECT)
                > 0
            ).alias(col)
        )


class LastEventTime(_Rolling):
    """Timestamp of the most recent event of this input within the window.

    Null when the input had no event in ``[t - window, t]``. Keys off event
    presence, not ``numeric_value``. Useful for dating a derived event at a
    partner's time (see :meth:`WindowedConceptTransformer.event_time`).
    """

    def align(self, lf: pl.LazyFrame, col: str) -> pl.LazyFrame:
        return lf.with_columns(
            pl.when(pl.col(_present(col)))
            .then(pl.col(_TIME))
            .otherwise(None)
            .rolling_max_by(_TIME, self._window, closed="both")
            .over(_SUBJECT)
            .alias(col)
        )


class WindowedConceptTransformer(BaseConceptTransformer):
    """Aligns dependency concepts onto a windowed grid and evaluates ``compute``.

    A declared input that is absent from the dependency mapping is treated as
    never measured, so a concept degrades gracefully on datasets that do not
    carry all of its inputs. Such an input is logged as a warning, since it
    usually means a dependency is misnamed, unless it is optional: the class
    declares it so, or the mapping's ``optional_inputs`` names the inputs its
    dataset does not have.
    """

    #: concept name -> aggregation carrying it onto the grid
    inputs: dict[str, Aggregation] = {}
    #: input names whose measurements define evaluation points; None = all inputs
    triggers: set[str] | None = None
    #: inputs a concept can do without, exempt from the missing-input warning
    optional_inputs: set[str] = set()
    #: default lookback for subclasses that build their inputs against one
    default_window = "24h"

    strict_dependencies = False

    def __init__(
        self,
        concept: "ConceptConfig",
        complex_config: ComplexDatasetConceptConfig,
        step: "ConceptStep",
        *,
        inputs: dict[str, Aggregation] | None = None,
        triggers: set[str] | None = None,
        optional_inputs: Collection[str] | None = None,
        **kwargs,
    ) -> None:
        """Bind the transformer and settle its inputs.

        Args:
            inputs: Replace the class's ``inputs``; otherwise ``build_inputs`` supplies them.
            triggers: Replace the class's ``triggers``.
            optional_inputs: Further inputs the mapping's dataset does not have, exempt
                from the missing-input warning; each must be one of the inputs.

        Raises:
            ValueError: ``optional_inputs`` names something that is not an input.
        """
        super().__init__(concept, complex_config, step, **kwargs)
        if inputs is not None:
            self.inputs = inputs
        if triggers is not None:
            self.triggers = set(triggers)
        if not self.inputs:
            self.inputs = self.build_inputs()
        if optional_inputs is not None:
            if unknown := sorted(set(optional_inputs) - set(self.inputs)):
                raise ValueError(
                    f"{type(self).__name__}: optional_inputs {unknown} are not inputs of this transformer; "
                    f"its inputs are {sorted(self.inputs)}"
                )
            self.optional_inputs = self.optional_inputs | set(optional_inputs)

    @property
    def window(self) -> str:
        """How long an input's last value stays current; the mapping's ``window``."""
        return self._kwargs.get("window", self.default_window)

    def build_inputs(self) -> dict[str, Aggregation]:
        """Return the aligned inputs, built against the mapping's ``kwargs``.

        The alternative to a class-level ``inputs`` dict, and the one to prefer
        wherever a window should be configurable per mapping: it is evaluated
        per instance, so it can read :attr:`window` and anything else from
        ``kwargs``. Returning an empty mapping leaves ``inputs`` to be filled
        in later, which is how the combining transformers derive their terms
        from the resolved dependencies.
        """
        return {}

    def _require_dependencies(self, dependencies: dict[str, pl.LazyFrame], *concepts: str, hint: str = "") -> bool:
        """Log an error naming any of ``concepts`` that did not resolve.

        For inputs without which a concept cannot emit anything at all, where
        the generic missing-input warning would understate the problem: the
        output is not degraded but empty. ``hint`` should say what to do about
        it in terms of the mapping.
        """
        absent = [concept for concept in concepts if concept not in dependencies]
        if absent:
            logger.error(
                "Concept %s (%s): required input concept(s) %s did not resolve; the mapping's "
                "dependencies are %s. No output can be produced. %s",
                self._concept.identifier,
                type(self).__name__,
                absent,
                sorted(dependencies),
                hint,
            )
        return not absent

    def compute(self) -> pl.Expr:
        """Return the ``numeric_value`` expression over the aligned input columns.

        Aligned inputs are referenced by concept name, e.g.
        ``pl.col("creatinine")``. A null result emits no event, which lets
        ``compute`` suppress rows it cannot evaluate.
        """
        raise NotImplementedError

    def measured(self, name: str) -> pl.Expr:
        """True where ``name`` had an event at exactly this timestamp."""
        return pl.col(_present(name))

    def event_time(self) -> pl.Expr:
        """Output timestamp for each emitted event; default = the evaluation time.

        Override to date an event at a time derived from the aligned inputs
        rather than the row it was detected on — e.g. an onset carried by a
        :class:`LastEventTime` aggregation.
        """
        return pl.col(_TIME)

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        """Align the declared inputs and evaluate ``compute``.

        Pure and I/O-free: ``dependencies`` maps concept name to a MEDS-shaped
        frame (``subject_id``, ``time``, ``numeric_value``). Returns
        ``subject_id``, ``time``, ``numeric_value`` at the trigger timestamps.
        """
        aligned = self.align(dependencies)
        triggers = self.triggers if self.triggers is not None else set(self.inputs)
        return (
            aligned.with_columns(numeric_value=self.compute(), __out_time=self.event_time())
            .filter(pl.any_horizontal(*[pl.col(_present(name)) for name in triggers]))
            .filter(pl.col("numeric_value").is_not_null())
            .select(pl.col(_SUBJECT), pl.col("__out_time").alias(_TIME), pl.col("numeric_value"))
            # collapse rows that resolve to the same output timestamp (only
            # reachable via an event_time override)
            .unique(subset=[_SUBJECT, _TIME], keep="first")
            .sort(_SUBJECT, _TIME)
        )

    def align(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        """The declared inputs on one grid, before ``compute``.

        One row per subject and timestamp at which any input has an event,
        sorted, with a column per input holding its aggregation at that time
        (null where nothing is current) and the presence flags
        :meth:`measured` reads. ``transform`` evaluates ``compute`` on it;
        another transformer can use it to read the aligned inputs themselves.
        """
        names = list(self.inputs)
        if not names:
            raise ValueError(f"{type(self).__name__} declares no inputs")

        sources = {name: self.inputs[name].source or name for name in names}
        optional = {sources[name] for name in self.optional_inputs if name in sources}
        missing = sorted({source for source in sources.values() if source not in dependencies})
        if absent_optional := [source for source in missing if source in optional]:
            logger.debug(
                "Concept %s (%s): optional input(s) %s not available for this dataset.",
                self._concept.identifier,
                type(self).__name__,
                absent_optional,
            )
        if required := [source for source in missing if source not in optional]:
            logger.log(
                ERROR if len(required) == len(set(sources.values()) - optional) else WARNING,
                "Concept %s (%s): declared input(s) %s absent from the resolved dependencies %s; "
                "treating them as never measured. Each input name must match the `name` of a "
                "concept declared under this mapping's dependencies.",
                self._concept.identifier,
                type(self).__name__,
                required,
                sorted(dependencies),
            )

        context = sorted({column for aggregation in self.inputs.values() for column in aggregation.context_columns})
        frames = []
        for name in names:
            lf = dependencies.get(sources[name])
            if lf is None:
                lf = pl.LazyFrame(schema={_SUBJECT: pl.Int64, _TIME: pl.Datetime("us"), "numeric_value": pl.Float32})
            frames.append(
                lf.select(
                    pl.col(_SUBJECT).cast(pl.Int64),
                    pl.col(_TIME).cast(pl.Datetime(time_unit="us")),
                    _grid_value().alias(name),
                    pl.lit(1, dtype=pl.Int32).alias(_event(name)),
                    *[_optional_string(column).alias(_context(column)) for column in context],
                )
            )

        grid = (
            pl.concat(frames, how="diagonal")
            .group_by(_SUBJECT, _TIME)
            .agg(
                *[self.inputs[name].collapse(name).alias(name) for name in names],
                # presence = an event row of this input exists at this timestamp,
                # independent of numeric_value (so marker concepts count)
                *[pl.col(_event(name)).is_not_null().any().alias(_present(name)) for name in names],
                *[pl.col(_context(column)).max() for column in context],
            )
            .sort(_SUBJECT, _TIME)
        )
        if context:
            grid = grid.with_columns(*[pl.col(_context(column)).forward_fill().over(_SUBJECT) for column in context])

        aligned = grid
        for name in names:
            aligned = self.inputs[name].align_events(aligned, name, dependencies.get(sources[name]))
        return aligned


class GradedConceptTransformer(WindowedConceptTransformer):
    """A piecewise-constant grade over aligned inputs, e.g. a severity sub-score.

    Subclasses implement :meth:`build_inputs` and :meth:`grade`. The grade is
    emitted only where :meth:`observed` holds, so a concept with nothing
    current produces no event at all rather than a zero that a downstream
    aggregate would mistake for a measurement.
    """

    def grade(self) -> pl.Expr:
        """Return the grade expression over the aligned input columns."""
        raise NotImplementedError

    def observed(self) -> pl.Expr:
        """Where the grade is evaluable; elsewhere the concept emits nothing.

        Defaults to "at least one input carries a value". Override wherever
        that is too permissive: a boolean input from :class:`Exists` is never
        null and so would make this always true, and a grade needing two inputs
        together (a ratio, a rate) is not evaluable from either alone.
        """
        return pl.any_horizontal(*[pl.col(name).is_not_null() for name in self.inputs])

    def compute(self) -> pl.Expr:
        return pl.when(self.observed()).then(self.grade()).otherwise(None).cast(pl.Float32)


class WindowedSumTransformer(WindowedConceptTransformer):
    """Sum of the most recent value of each input within a trailing window.

    Fully declarative: the summed concepts are the declared ``concepts`` of the
    mapping, or the (unversioned) names listed in ``kwargs.terms``; ``window``
    controls how long a term's last value stays current (default 24h). A term
    with no value inside the window contributes 0.
    SOFA overrides the input aggregation to use maxima.
    """

    default_window = "24h"

    @property
    def window(self) -> str:
        return self._kwargs.get("window", self.default_window)

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        if not self.inputs:
            terms = self._kwargs.get("terms") or list(dependencies)
            self.inputs = {name: WindowedLocf(self.window) for name in terms}
        return super().transform(dependencies)

    def compute(self) -> pl.Expr:
        return pl.sum_horizontal(*[pl.col(name).fill_null(0) for name in self.inputs]).cast(pl.Float32)


class WindowedMaxTransformer(WindowedSumTransformer):
    """Worst of the most recent value of each input within a trailing window.

    The combining counterpart to :class:`WindowedSumTransformer`, for concepts
    graded as the highest of several criteria rather than the total of several
    components — the KDIGO AKI stage over its creatinine and urine-output
    criteria, say. An input with no value inside the window contributes
    *nothing* rather than 0, so a criterion that could not be assessed cannot
    hold the combined grade down; where no input is current, no event is
    emitted at all.
    """

    def compute(self) -> pl.Expr:
        return pl.max_horizontal(*[pl.col(name) for name in self.inputs]).cast(pl.Float32)
