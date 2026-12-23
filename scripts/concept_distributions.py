"""Review all mapped ICU concepts offline, or generate a wholly synthetic documentation example."""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import random
import re
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache
from html import escape
from itertools import combinations
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import polars as pl
import yaml

if TYPE_CHECKING:
    from collections.abc import Generator

    from weavehr.steps.concept.config.concept import ConceptConfig
    from weavehr.steps.concept.config.simple import MappingPatternConfig

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs"
ICU = ("aumc", "eicu-crd", "hirid", "mimic-iii", "mimic-iv", "nwicu", "sic")
COUNT_ONLY = {"patient_race", "patient_sex", "patient_admission_type", "discharge_note", "radiology_note"}
AKI_TITLES = {"aki": "AKI", "aki_creatinine": "AKI by creatinine", "aki_urine_output": "AKI by urine output"}
MIN_CELL_SIZE = 10
MIN_COHORT = 200
BAND = 5
# Highlights in percentage points. They point readers to a difference and never pass or fail a mapping.
DIFFERENCE = 20
UNEVEN_COVERAGE = 50
HIGH_FLAGGED = 10

# These display presets never determine which concepts are read.
BINS: dict[str, list[float]] = yaml.safe_load(Path(__file__).with_name("concept_distribution_bins.yml").read_text())


class ReviewError(ValueError):
    """A CLI diagnostic containing only static instructions and names from the shipped configuration."""


class ReportExistsError(FileExistsError):
    """Identify a conflicting report without exposing its path."""


@contextmanager
def reading(label: str) -> Generator[None]:
    """Add configured context without exposing reader exceptions, local paths or observed values."""
    try:
        yield
    except ReviewError as exc:
        raise ReviewError(f"{label}. {exc}") from None
    except (OSError, ValueError, TypeError, KeyError, pl.exceptions.PolarsError):
        raise ReviewError(
            f"{label}. Cannot read the Concept Parquet output. Check permissions and file integrity."
        ) from None


@dataclass(frozen=True)
class Rule:
    """One configured mapping rule. Holds shipped configuration only, never a matched record."""

    origin: str
    codes: str = ""
    conversion: str = ""
    level: str = ""


@dataclass(frozen=True)
class Distribution:
    """A fixed display definition derived entirely from the effective configuration."""

    code: str
    version: str
    codes: tuple[str, ...]
    kind: Literal["value", "level", "count", "stage"]
    cuts: tuple[float, ...] = ()
    has_limits: bool = True
    category: str = ""
    limits: tuple[float | None, float | None] = (None, None)
    rules: tuple[Rule, ...] = ()

    @property
    def labels(self) -> tuple[str, ...]:
        if self.kind == "stage":
            return ("0", "1", "2", "3")
        if self.kind == "level":
            return tuple(c.removeprefix(self.code + "//") if c != self.code else "Unspecified" for c in self.codes)
        if self.kind == "count":
            return ("1", "2", "3–4", "≥5")
        edges = [f"{cut:g}".replace("-", "−") for cut in self.cuts]
        dash = " to " if self.cuts[0] < 0 else "–"
        return (f"<{edges[0]}", *(f"{lo}{dash}{hi}" for lo, hi in zip(edges, edges[1:])), f"≥{edges[-1]}")


def source_codes(pattern: str) -> str:
    """Reduce the usual regular expression around item codes to a plain list. Keep anything else verbatim."""
    core = re.sub(r"^\^(\(\?:[A-Z_]+//\)\?)?", "", pattern)
    core = re.sub(r"(\(\?:\$\|//\)|\(//\.\*\)\?\$|\$)$", "", core)
    core = re.sub(r"^\((?:\?:)?([^()]*)\)$", r"\1", core)
    return core.replace("|", ", ") if re.fullmatch(r"[\w |-]+", core) else pattern


def conversion(expression: str | None) -> str:
    """Show how a mapping changes the source number. Leave record-level text and ID logic to the mapping file."""
    if expression is None:
        return ""
    plain = " ".join(re.sub(r"\bcol\((\w+)\)", r"\1", expression).split())
    if plain == "numeric_value":
        return ""
    if re.search(r"text_value|subject_id", plain) or len(plain) > 240:
        return "custom expression"
    return re.sub(r"^numeric_value \* ([\d.]+)$", r"× \1", re.sub(r"^numeric_value / ([\d.]+)$", r"÷ \1", plain))


def mapping_rules(concept: ConceptConfig, dataset: str, version: str) -> tuple[Rule, ...]:
    """List the effective rules, so that a unit factor appears next to the distribution it shaped."""

    def origin(pattern: MappingPatternConfig) -> str:
        return pattern.table + (f" / {pattern.event}" if pattern.event else "")

    rules = []
    for mapping in concept.get_dataset_concepts(dataset, version):
        if mapping.type == "simple":
            for rule in mapping.mappings:
                factor = conversion(rule.columns.numeric_value)
                rules.append(Rule(origin(rule.pattern), source_codes(rule.pattern.code), factor, rule.level or ""))
        elif mapping.type == "derived":
            tables = [mapping.table, *mapping.join]
            names = [t.concept if t.pattern is None else origin(t.pattern) for t in tables]
            rules.append(Rule("derived from " + ", ".join(str(n) for n in names), level=mapping.level or ""))
        else:
            rules.append(Rule("computed by " + mapping.concept_transformer.rpartition(".")[2]))
    return tuple(dict.fromkeys(rules))


def distribution(concept: ConceptConfig, dataset: str, version: str) -> Distribution | None:
    """Match the catalogue's mapping rule, including inherited mappings and empty overrides."""
    levels: set[str | None] = set()
    numeric = bool(concept.unit)
    for mapping in concept.get_dataset_concepts(dataset, version):
        if mapping.type == "simple":
            levels.update(rule.level for rule in mapping.mappings)
            numeric |= any(rule.columns.numeric_value is not None for rule in mapping.mappings)
        elif mapping.type == "derived":
            levels.add(mapping.level)
            numeric |= mapping.event.numeric_value is not None
        else:
            levels.add(None)
    if not levels:
        return None

    codes = tuple(concept.level_code(level) for level in [*concept.levels, None] if level in levels)
    code = concept.code
    lo, hi = concept.limits.min, concept.limits.max
    has_limits = lo is not None or hi is not None
    if concept.name in AKI_TITLES:
        return Distribution(code, concept.version, codes, "stage", has_limits=has_limits)
    if concept.name in COUNT_ONLY:
        return Distribution(code, concept.version, codes, "count", (2, 3, 5), has_limits)
    if len(codes) > 1:
        return Distribution(code, concept.version, codes, "level", has_limits=has_limits)
    if numeric and not concept.levels:
        # Future numeric concepts get fixed breaks even before a tailored scale is available.
        cuts = BINS.get(code)
        if cuts is None:
            cuts = (
                [lo + (hi - lo) * i / 5 for i in range(1, 5)]
                if lo is not None and hi is not None and lo < hi
                else [1, 10, 100]
            )
        return Distribution(code, concept.version, codes, "value", tuple(cuts), has_limits)
    # Single-level mappings and positive markers have no variation in their codes.
    return Distribution(code, concept.version, codes, "count", (2, 3, 5), has_limits)


@cache
def mapped_concepts(release: str) -> tuple[Distribution, ...]:
    """Resolve this checkout's mappings without changing the project's global registries."""
    from weavehr.steps.concept.config.concept import ConceptConfig

    dataset, _, version = release.partition("/")
    root = CONFIGS / "datasets" / dataset / version
    if dataset not in ICU or not all(p.isascii() and p.isdecimal() for p in version.split(".")) or not root.is_dir():
        raise ReviewError("Unsupported --source release. Use a configured ICU dataset/version.")
    specs = []
    for path in sorted((CONFIGS / "concepts").rglob("*.*")):
        if path.suffix.lower() not in {".yml", ".yaml"} or not path.is_file():
            continue
        concept = ConceptConfig.load(path, dataset_paths=[root / "mappings"])
        if spec := distribution(concept, dataset, version):
            category = path.parent.name.replace("_", " ").capitalize()
            limits = (concept.limits.min, concept.limits.max)
            rules = mapping_rules(concept, dataset, version)
            specs.append(replace(spec, category=category, limits=limits, rules=rules))
    return tuple(specs)


# Integers are lower edges, except that 0 and 100 are exact endpoints.
type Band = int | Literal["<5"]


@dataclass(frozen=True)
class Profile:
    """Only screened percentages reach the renderer. No histogram exists without measured subjects."""

    coverage: Band
    repeated: Band | None
    flagged: Band | None
    histogram: tuple[Band | None, ...] | None
    values_excluded: Band | None = None
    subjects_lost: Band | None = None
    limits_unavailable: bool = False


def band(count: int, total: int) -> Band | None:
    """Protect small positive groups on either side of a percentage."""
    if total < MIN_CELL_SIZE or 0 < min(count, total - count) < MIN_CELL_SIZE:
        return None
    if count == 0:
        return 0
    return (100 * count // total // BAND) * BAND or "<5"


def edges(value: Band) -> tuple[int, int]:
    """Use only the displayed interval for plotting and comparisons."""
    if value == "<5":
        return 0, BAND
    return value, value if value in (0, 100) else value + BAND


def histogram_bands(counts: list[int]) -> tuple[Band | None, ...] | None:
    """Mask small bins and protective neighbours without changing the denominator or bin boundaries."""
    total = sum(counts)
    bars = [band(count, total) for count in counts]
    if None not in bars:
        return tuple(bars)

    # Empty bins are public. Leave room for k-1, a protective bin of at least k and
    # at least one subject in every other masked bin, even given the total.
    hidden = sum(count for count, bar in zip(counts, bars) if bar is None)
    masked = bars.count(None)
    first = bars.index(None)
    for i in [*range(first - 1, -1, -1), *range(first + 1, len(bars))]:
        if bars[i] is None or counts[i] == 0:
            continue
        bars[i] = None
        hidden += counts[i]
        masked += 1
        if hidden >= 2 * MIN_CELL_SIZE - 1 + (masked - 2):
            break
    return tuple(bars) if any(bar is not None for bar in bars) else None


def subject_count(files: list[pl.LazyFrame]) -> int:
    """Count the union of subject IDs across one release, including subjects with only unusable values."""
    if not files:
        return 0
    for events in files:
        dtype = events.collect_schema().get("subject_id")
        if dtype is None or not dtype.is_integer():
            raise ReviewError("Each mapped Concept file needs an integer subject_id column.")
    ids = pl.concat([events.select(pl.col("subject_id").cast(pl.Int64)) for events in files], parallel=False)
    subjects = ids.unique().collect(engine="streaming")
    if subjects["subject_id"].null_count():
        raise ReviewError("A mapped Concept file contains a null subject_id. Check the Concept outputs.")
    return subjects.height


def with_limits(
    profile: Profile, n_subjects: int, observed: pl.DataFrame, strata: pl.DataFrame, keys: list[str]
) -> Profile:
    """Screen the three limit rates together, including subjects with no remaining measurement."""
    if "checked" not in observed.columns or not observed["checked"].all():
        return replace(profile, limits_unavailable=True)

    assessed = observed.filter((pl.col("kept") > 0) | (pl.col("excluded") > 0))
    lost = int((assessed["kept"] == 0).sum())
    flagged = int((assessed["excluded"] > 0).sum())
    # Subjects outside the histogram either had only exclusions or no measurement.
    # A subject can lose every number but still have a coded event in a categorical histogram.
    outside = int((assessed["n"] == 0).sum())
    unassessed = n_subjects - strata.height - outside
    if assessed.is_empty() or any(0 < size < MIN_CELL_SIZE for size in (outside, unassessed)):
        return profile
    # Protect the group with both kinds of measurement against subtraction of the two subject rates.
    if not strata.is_empty():
        cells = strata.group_by(*keys, pl.col("excluded") > 0, pl.col("kept") > 0).len()
        if cells["len"].lt(MIN_CELL_SIZE).any():
            return profile

    excluded = int(assessed["excluded"].sum())
    kept = int(assessed["kept"].sum())
    values_excluded = band(excluded, excluded + kept)
    # A prolific subject can dominate a measurement-weighted rate even with enough distinct IDs.
    # At either endpoint the rate is independent of every subject's measurement count.
    if (
        excluded
        and kept
        and (
            assessed["excluded"].gt(excluded // MIN_CELL_SIZE).any() or assessed["kept"].gt(kept // MIN_CELL_SIZE).any()
        )
    ):
        values_excluded = None
    return replace(
        profile,
        flagged=band(flagged, assessed.height),
        values_excluded=values_excluded,
        subjects_lost=band(lost, assessed.height),
    )


def summarise(n_subjects: int, events: pl.LazyFrame, spec: Distribution) -> Profile | None:
    """Reduce each subject's full record to one result, peak AKI stage, level or event count."""
    if n_subjects < MIN_COHORT:
        return None
    schema = events.collect_schema()
    if schema.get("time") != pl.Datetime("us") or schema.get("code") != pl.String:
        raise ReviewError("Expected time as a microsecond datetime and code as a string.")
    flag = pl.col("out_of_range") if "out_of_range" in schema else pl.lit(None, dtype=pl.Boolean)
    if schema.get("out_of_range", pl.Boolean) != pl.Boolean:
        raise ReviewError("Expected a Boolean out_of_range column.")

    # Only configured codes can become labels. Never read free text or extension columns.
    code = pl.col("code")
    if spec.kind in {"value", "stage"}:
        if "numeric_value" not in schema or not schema["numeric_value"].is_numeric():
            raise ReviewError("The numeric_value column must be present and have a numeric type.")
        value = pl.col("numeric_value")
    elif spec.kind == "level":
        value = code.replace_strict(dict(zip(spec.codes, range(len(spec.codes)))), default=None, return_dtype=pl.UInt32)
    else:
        value = pl.lit(1)

    valid = pl.col("value").is_finite() & ~pl.col("flag").fill_null(False)
    usable = pl.when(valid).then(pl.col("value"))
    mismatch = (~code.is_in(spec.codes)).fill_null(True)
    if spec.kind == "stage":
        # The first creatinine is its own baseline. A subsequent rise can disappear again before the last result.
        result = usable.max()
        mismatch = mismatch | (valid & ~pl.col("value").cast(pl.Float64).is_in([0.0, 1.0, 2.0, 3.0]))
    elif spec.kind == "count":
        result = pl.lit(None)
    else:
        result = usable.sort_by("time", "value", nulls_last=True).drop_nulls().first()
    # A coded infusion event can have a category but no numeric measurement.
    numeric = "numeric_value" in schema and schema["numeric_value"].is_numeric()
    check_limits = spec.has_limits and numeric and "out_of_range" in schema
    columns = [pl.col("subject_id"), pl.col("time"), code, value.alias("value"), flag.alias("flag")]
    checks = []
    if check_limits:
        checks = [
            pl.col("flag").cast(pl.UInt64).sum().alias("excluded"),
            pl.col("flag").is_not_null().all().alias("checked"),
        ]
        if spec.kind in {"level", "count"}:
            columns.append(pl.col("numeric_value"))
            kept = pl.col("numeric_value").is_finite() & ~pl.col("flag")
            checks.append(kept.cast(pl.UInt64).sum().alias("kept"))
    observed = (
        events.select(columns)
        .group_by("subject_id")
        .agg(
            mismatch.any().alias("mismatch"),
            result.alias("result"),
            valid.cast(pl.UInt64).sum().alias("n"),
            *checks,
        )
        .collect(engine="streaming")
    )
    if observed["mismatch"].any():
        if spec.kind == "stage":
            raise ReviewError("Expected the configured AKI code and integer stages from 0 to 3.")
        raise ReviewError("Unexpected code, unit or level. Check that the mappings match the Concept outputs.")
    if check_limits and spec.kind in {"value", "stage"}:
        observed = observed.with_columns(kept=pl.col("n"))
    measured = observed.filter(pl.col("n") > 0)
    coverage = band(measured.height, n_subjects)
    if coverage is None:
        return None
    if measured.is_empty():
        empty = Profile(0, None, None, None)
        return with_limits(empty, n_subjects, observed, measured, []) if spec.has_limits else empty

    if spec.kind in {"level", "stage"}:
        indices = measured["result"].cast(pl.UInt32)
    else:
        target = pl.col("n" if spec.kind == "count" else "result")
        indices = measured.select(
            pl.sum_horizontal([(target >= edge).cast(pl.UInt32) for edge in spec.cuts])
        ).to_series()
    histogram = histogram_bands([int((indices == i).sum()) for i in range(len(spec.labels))])
    # Pool the protected bins so companion rates cannot distinguish their individual sizes.
    if histogram is not None and None in histogram:
        masked = [i for i, bar in enumerate(histogram) if bar is None]
        indices = indices.set(indices.is_in(masked), None)
    strata = measured.with_columns(indices.alias("bin"), (pl.col("n") > 1).alias("repeat"))
    keys = ["bin"] if histogram else []
    repeated = band(int(strata["repeat"].sum()), measured.height)
    # For event counts, the repeat rate is the complement of the single-event bin.
    if spec.kind == "count" and (histogram is None or histogram[0] is None):
        repeated = None
    if repeated is not None:
        if strata.group_by(*keys, "repeat").len()["len"].lt(MIN_CELL_SIZE).any():
            repeated = None
        else:
            keys.append("repeat")

    profile = Profile(coverage, repeated, None, histogram)
    return with_limits(profile, n_subjects, observed, strata, keys) if spec.has_limits else profile


@dataclass(frozen=True)
class Entry:
    """An absent concept file is distinct from a present file with a suppressed profile."""

    spec: Distribution
    profile: Profile | None
    missing: bool = False


type Profiles = dict[str, dict[str, Entry]]


def synthetic() -> Profiles:
    """Construct two artificial sources without reading any files, credentials or runtime configuration."""
    start = datetime(2000, 1, 1)
    n_subjects = 10000
    result = {}
    for code in ("creatinine//mg/dL", "heart_rate//bpm", "calcium_ionized//mmol/L"):
        cuts = BINS[code]
        values = [cuts[0] / 2, *cuts]
        result[code] = {}
        for label, size, offset in [("Example A", 8500, 0), ("Example B", 6500, 1)]:
            weights = [1, 3, 5, 4, 2, 1, 1][: len(values)]
            pool = [float(v) for i, v in enumerate(values) for _ in range(weights[i - offset])]
            if code == "calcium_ionized//mmol/L" and offset:
                pool = pool[1:]
            ids = [*range(n_subjects), *range(size // (2 + offset))]
            measurements = [pool[i % len(pool)] if i < size else None for i in ids]
            if code == "calcium_ionized//mmol/L" and offset:
                measurements[0] = values[0]  # One small positive bin and a protective neighbour.
            events = pl.DataFrame({"subject_id": ids, "numeric_value": measurements}).with_columns(
                time=pl.lit(start),
                code=pl.lit(code),
                out_of_range=(pl.col("subject_id") % (6 + 250 * offset) == 0) & (pl.int_range(pl.len()) >= n_subjects),
            )
            if code == "heart_rate//bpm" and offset:
                events = events.with_columns(out_of_range=pl.col("numeric_value").is_not_null())
            events = events.with_columns(numeric_value=pl.when(~pl.col("out_of_range")).then("numeric_value"))
            spec = Distribution(code, "1.0.0", (code,), "value", tuple(cuts))
            result[code][label] = Entry(spec, summarise(n_subjects, events.lazy(), spec))
    return result


def synthetic_project() -> Profiles:
    """Invent a full report to preview the page without data access. Only the mapping layout is real."""
    releases = ("mimic-iv/3.1", "eicu-crd/2.0", "aumc/1.5.0", "hirid/1.1.1", "sic/1.0.8", "nwicu/0.1.0")
    n_subjects = 10000
    result: Profiles = {}
    for letter, release in zip("ABCDEF", releases):
        for spec in mapped_concepts(release):
            shape = random.Random(spec.code)
            noise = random.Random(f"{letter} {spec.code}")
            entries = result.setdefault(spec.code, {})
            if noise.random() < 0.03:
                entries[f"Example {letter}"] = Entry(spec, None, missing=True)
                continue
            if spec.code == "heart_rate//bpm" and letter == "B":
                entries["Example B"] = Entry(spec, Profile(0, None, 100, None, 100, 100))
                continue
            n = len(spec.labels)
            centre, spread = shape.uniform(0.3, 0.7) * (n - 1), shape.uniform(0.24, 0.36) * n
            centre += noise.gauss(0, 0.05 * n) + (noise.choice((-0.4, 0.4)) * n if noise.random() < 0.03 else 0)
            weights = [2.718 ** (-(((i - centre) / spread) ** 2) / 2) for i in range(n)]
            measured = int(n_subjects * min(0.985, max(0.0005, shape.uniform(0.15, 0.97) + noise.gauss(0, 0.08))))
            counts = [int(measured * w / sum(weights)) for w in weights]
            counts[0] += measured - sum(counts)
            # Illustrate the difference between absent and rare stages on the same scale.
            if spec.code == "aki_creatinine//points":
                if letter == "A":
                    counts = [measured, 0, 0, 0]
                elif letter == "B":
                    counts[-2] += counts[-1] - 1
                    counts[-1] = 1
            bars = histogram_bands(counts)
            coverage = band(measured, n_subjects)
            profile = None
            if coverage is not None:
                repeats = int(measured * noise.uniform(0.4, 0.95))
                repeated = band(repeats, measured)
                if spec.kind == "count":
                    repeated = band(measured - counts[0], measured) if bars and bars[0] is not None else None
                profile = Profile(coverage, repeated, None, bars)
                if spec.has_limits and noise.random() < 0.8:
                    # Invent one excluded measurement per affected subject. Some have no remaining result.
                    flagged = int(measured * noise.choice((0.004, 0.01, 0.02, 0.03) * 8 + (0.16,)))
                    lost = min(flagged // 3, n_subjects - measured) if flagged >= 3 * MIN_CELL_SIZE else 0
                    if flagged == 0 or flagged >= MIN_CELL_SIZE:
                        profile = replace(
                            profile,
                            flagged=band(flagged, measured + lost),
                            values_excluded=band(flagged, measured + repeats + flagged),
                            subjects_lost=band(lost, measured + lost),
                        )
            entries[f"Example {letter}"] = Entry(spec, profile)
    return result


def read_source(release: str, project: Path) -> dict[str, Entry]:
    """Scan just the ID columns for coverage, then review each mapped concept separately."""
    specs = mapped_concepts(release)
    if not specs:
        raise ReviewError(f"No configured mappings for {release}.")
    datasets = project / "datasets"
    step = datasets / release / "concept"
    legacy = datasets / "concept"
    if step.exists() and legacy.exists():
        raise ReviewError(f"{release} has both legacy and release-specific Concept directories. Use one layout.")
    if not step.exists():
        step = legacy
    if not (step / ".complete").is_file():
        raise ReviewError(f"No completed Concept step for {release}. Check the project and release.")
    files = {}
    for spec in specs:
        name = spec.code.partition("//")[0]
        relative = (
            Path(name) / spec.version / f"{release}.parquet"
            if step == legacy
            else Path(name) / f"{spec.version}.parquet"
        )
        path = step / "data" / relative
        with reading(f"{release} / {name}"):
            if path.is_file():
                files[spec.code] = pl.scan_parquet(path, glob=False)
    with reading(f"{release} / subject_id"):
        n_subjects = subject_count(list(files.values()))
    entries = {}
    for spec in specs:
        if spec.code not in files:
            entries[spec.code] = Entry(spec, None, missing=True)
            continue
        with reading(f"{release} / {spec.code.partition('//')[0]}"):
            entries[spec.code] = Entry(spec, summarise(n_subjects, files[spec.code], spec))
    return entries


def interval(lower: Band | None) -> str:
    """Format a band without embedding underlying counts, even in attributes."""
    if lower is None:
        return "Withheld"
    if lower == "<5":
        return "&lt;5%"
    if lower in (0, 100):
        return f"{lower}%"
    return f"{lower}–{lower + BAND}%"


@dataclass(frozen=True)
class Finding:
    """A notable pattern, computed from displayed bands alone. It discloses nothing beyond them."""

    kind: Literal["differs", "coverage", "flagged", "excluded", "missing", "withheld"]
    text: str
    releases: tuple[str, ...]


def proven_difference(a: Entry, b: Entry) -> tuple[int, int] | None:
    """Return the largest signed difference that both sets of bands prove, and its position.

    Numeric bins and event counts compare the share below each break. Categories have no
    order, so they compare the share in each one. Rounding can hide a difference but never create one.
    """
    if a.profile is None or b.profile is None or a.spec.kind != b.spec.kind or a.spec.labels != b.spec.labels:
        return None
    first, second = a.profile.histogram, b.profile.histogram
    if first is None or second is None:
        return None

    def bounds(bars: tuple[Band | None, ...], index: int) -> tuple[int, int] | None:
        if a.spec.kind == "level":
            bar = bars[index]
            return edges(bar) if bar is not None else None
        below, above = bars[: index + 1], bars[index + 1 :]
        # Compare a cumulative share only where at least one full side of the break is visible.
        if None in below and None in above:
            return None
        low, high = 0, 100
        if None not in below:
            low, high = (sum(edges(v)[i] for v in below if v is not None) for i in (0, 1))
        if None not in above:
            lower, upper = (sum(edges(v)[i] for v in above if v is not None) for i in (0, 1))
            low, high = max(low, 100 - upper), min(high, 100 - lower)
        return low, high

    best = None
    for index in range(len(first) - (a.spec.kind != "level")):
        left, right = bounds(first, index), bounds(second, index)
        if left is None or right is None:
            continue
        (low_a, high_a), (low_b, high_b) = left, right
        points = max(low_a - high_b, 0) - max(low_b - high_a, 0)
        if best is None or abs(points) > abs(best[0]):
            best = (points, index)
    return best


def join_names(names: list[str] | tuple[str, ...]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


type Gaps = dict[tuple[str, str], tuple[int, int]]


def comparisons(sources: dict[str, Entry]) -> Gaps:
    gaps = {}
    for a, b in combinations(sources, 2):
        if (gap := proven_difference(sources[a], sources[b])) is not None:
            gaps[a, b] = gap
    return gaps


def findings(sources: dict[str, Entry], gaps: Gaps) -> list[Finding]:
    """Name notable patterns and releases. Case mix and recording practice can explain any of these."""
    result = []
    if gaps:
        (a, b), (points, index) = max(gaps.items(), key=lambda item: abs(item[1][0]))
        if abs(points) >= DIFFERENCE:
            more, fewer = (a, b) if points > 0 else (b, a)
            spec = sources[a].spec
            unit = spec.code.partition("//")[2]
            place = {
                "value": lambda: f"have a first value below {spec.cuts[index]:g}{' ' + unit if unit else ''}",
                "count": lambda: f"have fewer than {spec.cuts[index]:g} events",
                "level": lambda: f"have “{spec.labels[index].replace('_', ' ')}” as first category",
                "stage": lambda: f"have a peak AKI stage of {index}" + (" or lower" if index else ""),
            }[spec.kind]()
            text = f"At least {abs(points)} percentage points more measured subjects {place} in {more} than in {fewer}."
            compared = {name for pair in gaps for name in pair}
            apart = [
                name
                for name in compared
                if len(compared) > 2 and min(abs(g[0]) for pair, g in gaps.items() if name in pair) >= DIFFERENCE
            ]
            apart.sort(key=list(sources).index)
            if apart:
                text += f" {join_names(apart)} stand{'s' if len(apart) == 1 else ''} apart from every other comparable release."
            result.append(Finding("differs", text, tuple(apart or (more, fewer))))

    missing = [name for name, entry in sources.items() if entry.missing]
    if missing:
        text = f"{join_names(missing)}: mapped, but the Concept step wrote no file."
        result.append(Finding("missing", text, tuple(missing)))
    coverage = {name: edges(entry.profile.coverage) for name, entry in sources.items() if entry.profile}
    if coverage:
        low, high = min(coverage, key=lambda n: coverage[n]), max(coverage, key=lambda n: coverage[n])
        if coverage[high][0] - coverage[low][1] >= UNEVEN_COVERAGE:
            text = f"Coverage is far lower in {low} than in {high}."
            result.append(Finding("coverage", text, (low,)))
    excluded = [n for n, e in sources.items() if e.profile and e.profile.values_excluded == 100]
    if excluded:
        result.append(
            Finding("excluded", f"Limits excluded 100% of measurements in {join_names(excluded)}.", tuple(excluded))
        )
    flagged = [
        n
        for n, e in sources.items()
        if n not in excluded and e.profile and edges(e.profile.flagged or 0)[0] >= HIGH_FLAGGED
    ]
    if flagged:
        text = f"{join_names(flagged)}: at least {HIGH_FLAGGED}% of assessed subjects have a value outside the limits."
        result.append(Finding("flagged", text, tuple(flagged)))
    withheld = [
        n
        for n, e in sources.items()
        if not e.missing
        and (
            e.profile is None
            or (e.profile.coverage != 0 and (e.profile.histogram is None or None in e.profile.histogram))
        )
    ]
    if withheld:
        text = f"{join_names(withheld)}: all or part of the distribution is withheld to protect small groups."
        result.append(Finding("withheld", text, tuple(withheld)))
    return result


def highlighted(prompts: list[Finding]) -> tuple[str, ...]:
    return next((f.releases for f in prompts if f.kind == "differs"), ())


HEADINGS = {
    "value": "First value",
    "level": "First category",
    "count": "Events per subject",
    "stage": "Highest recorded AKI stage per subject",
}
ACRONYMS = {"aki", "bnp", "cns", "crrt", "gcs", "nt", "sofa"}
NO_FILE = "Missing output"
NO_PROFILE = "Withheld. The cohort or a group with or without a result is too small."
NO_HISTOGRAM = "Withheld. At least one group is too small to show."
NO_RESULTS = "No usable results"
ALL_EXCLUDED = "All values excluded by limits"
MASK = '<span aria-label="Withheld">*</span>'


def metric(entry: Entry, name: str) -> str:
    if entry.profile is None:
        return '<td class="weave-none"></td>'
    lower = getattr(entry.profile, name)
    if lower is None and entry.profile.coverage == 0:
        return '<td class="weave-none">—</td>'
    if lower is None:
        return '<td class="weave-metric is-withheld">Withheld</td>'
    return f'<td class="weave-metric">{meter(lower)}{interval(lower)}</td>'


def meter(value: Band) -> str:
    low, high = edges(value)
    return f'<i class="weave-meter" style="--lo:{low};--hi:{high}"></i>'


def scale(entries: dict[str, Entry]) -> int:
    return (
        max(
            (
                edges(value)[1]
                for e in entries.values()
                if e.profile and e.profile.histogram
                for value in e.profile.histogram
                if value is not None
            ),
            default=0,
        )
        or BAND
    )


def render_histograms(entries: dict[str, Entry], heading: str, odd: tuple[str, ...]) -> str:
    """Put one release per row, so that a shifted distribution breaks the column pattern."""
    labels = next(iter(entries.values())).spec.labels
    top = scale(entries)
    parts = [
        f'<table class="weave-hist" style="--top:{top}"><thead><tr><th scope="col" rowspan="2">Release</th>'
        f'<th scope="colgroup" colspan="{len(labels)}">{escape(heading)} <small>% of measured subjects</small></th>'
        '<th scope="col" rowspan="2">Coverage<small>of all subjects</small></th>'
        '<th scope="col" rowspan="2">Repeated<small>of measured</small></th></tr><tr>'
    ]
    parts.extend(f'<th scope="col" class="weave-bin">{escape(label)}</th>' for label in labels)
    parts.append("</tr></thead><tbody>")
    for release, entry in entries.items():
        parts.append(f'<tr{" class=is-odd" if release in odd else ""}><th scope="row">{escape(release)}</th>')
        if entry.missing or entry.profile is None or entry.profile.histogram is None:
            kind = "is-missing" if entry.missing else "is-withheld"
            text = NO_FILE if entry.missing else NO_PROFILE if entry.profile is None else NO_HISTOGRAM
            if entry.profile and entry.profile.values_excluded == 100:
                kind, text = "is-excluded", ALL_EXCLUDED
            elif entry.profile and entry.profile.coverage == 0:
                kind, text = "weave-none", NO_RESULTS
            parts.append(f'<td class="weave-state {kind}" colspan="{len(labels)}"><span>{text}</span></td>')
        else:
            for value in entry.profile.histogram:
                if value is None:
                    parts.append(f'<td class="weave-bin is-withheld">{MASK}</td>')
                elif value == 0:
                    parts.append('<td class="weave-bin">0%</td>')
                else:
                    low, high = edges(value)
                    parts.append(
                        f'<td class="weave-bin" style="--lo:{low};--hi:{high}"><i class="weave-bar"></i>'
                        f"<span>{interval(value)}</span></td>"
                    )
        parts.extend(metric(entry, name) for name in ("coverage", "repeated"))
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def render_levels(entries: dict[str, Entry], heading: str, odd: tuple[str, ...]) -> str:
    """Give long category names a row each, even when releases map different subsets."""
    labels = list(dict.fromkeys(label for entry in entries.values() for label in entry.spec.labels))
    parts = ['<table class="weave-levels"><thead><tr>', f'<th scope="col">{escape(heading)}</th>']
    parts.extend(f'<th scope="col"{" class=is-odd" if r in odd else ""}>{escape(r)}</th>' for r in entries)
    parts.append("</tr></thead><tbody>")
    for index, label in enumerate(labels):
        parts.append(f'<tr><th scope="row">{escape(label.replace("_", " "))}</th>')
        for release, entry in entries.items():
            if entry.missing or entry.profile is None or entry.profile.histogram is None:
                if index == 0:
                    kind = "is-missing" if entry.missing else "is-withheld"
                    text = NO_FILE if entry.missing else "Withheld"
                    if entry.profile and entry.profile.values_excluded == 100:
                        kind, text = "is-excluded", ALL_EXCLUDED
                    elif entry.profile and entry.profile.coverage == 0:
                        kind, text = "weave-none", NO_RESULTS
                    parts.append(f'<td class="weave-state {kind}" rowspan="{len(labels)}"><span>{text}</span></td>')
            elif label not in entry.spec.labels:
                parts.append('<td class="weave-none">Not mapped</td>')
            else:
                lower = entry.profile.histogram[entry.spec.labels.index(label)]
                if lower is None:
                    parts.append(f'<td class="weave-level is-withheld">{MASK}</td>')
                    continue
                parts.append(
                    f'<td class="weave-level{" is-odd" if release in odd else ""}">{meter(lower)}{interval(lower)}</td>'
                )
        parts.append("</tr>")
    parts.append("</tbody><tfoot>")
    for name, note in (("coverage", "of all subjects"), ("repeated", "of measured")):
        parts.append(f'<tr><th scope="row">{name.capitalize()} <small>{note}</small></th>')
        for entry in entries.values():
            parts.append(metric(entry, name))
        parts.append("</tr>")
    parts.append("</tfoot></table>")
    return "".join(parts)


def render_limits(entries: dict[str, Entry]) -> str:
    """Keep the three limit rates together without widening the histogram."""
    if not any(e.spec.has_limits for e in entries.values()):
        return '<p class="weave-absent">No limits</p>'
    parts = [
        '<div class="weave-scroll"><table class="weave-levels weave-limits">'
        '<caption>Effect of limits</caption><thead><tr><th scope="col">Release</th>'
        '<th scope="col">Flagged<small>of assessed subjects</small></th>'
        '<th scope="col">Values excluded<small>of measurements</small></th>'
        '<th scope="col">Subjects lost<small>of assessed subjects</small></th></tr></thead><tbody>'
    ]
    for release, entry in entries.items():
        parts.append(f'<tr><th scope="row">{escape(release)}</th>')
        if entry.profile is None:
            text = NO_FILE if entry.missing else "Withheld"
            parts.append(f'<td class="weave-none" colspan="3">{text}</td>')
        elif not entry.spec.has_limits or entry.profile.limits_unavailable:
            text = "No limits" if not entry.spec.has_limits else "Limit data unavailable"
            parts.append(f'<td class="weave-none" colspan="3">{text}</td>')
        else:
            parts.extend(metric(entry, name) for name in ("flagged", "values_excluded", "subjects_lost"))
        parts.append("</tr>")
    parts.append("</tbody></table></div>")
    return "".join(parts)


def render_rules(sources: dict[str, Entry]) -> str:
    """Show the configured origin of each release's values below the comparison."""
    if not any(entry.spec.rules for entry in sources.values()):
        return ""
    parts = ['<section class="weave-rules"><h3>Where the values come from</h3><dl>']
    for release, entry in sources.items():
        items = []
        for rule in entry.spec.rules:
            level = f"<b>{escape(rule.level.replace('_', ' '))}</b> " if rule.level else ""
            codes = f" <code>{escape(rule.codes)}</code>" if rule.codes else ""
            tag = "b" if rule.conversion[:1] in "×÷" else "code"
            factor = f" <{tag}>{escape(rule.conversion)}</{tag}>" if rule.conversion else ""
            items.append(f"<li>{level}{escape(rule.origin)}{codes}{factor}</li>")
        listed = f"<ul>{''.join(items[:4])}</ul>"
        if len(items) > 4:
            listed += f"<details><summary>{len(items) - 4} more rules</summary><ul>{''.join(items[4:])}</ul></details>"
        parts.append(f"<div><dt>{escape(release)}</dt><dd>{listed}</dd></div>")
    parts.append("</dl></section>")
    return "".join(parts)


def render_concept(sources: dict[str, Entry], releases: list[str], prompts: list[Finding]) -> str:
    """Render notes, bands, file status and mapping rules for one concept."""
    unit = next(iter(sources.values())).spec.code.partition("//")[2]
    odd = highlighted(prompts)
    parts = []
    # The table already shows missing and withheld releases in place.
    notes = [f for f in prompts if f.kind not in ("missing", "withheld")]
    if notes:
        items = (f'<li class="is-{f.kind}">{escape(f.text)}</li>' for f in notes)
        parts.append(f'<ul class="weave-findings">{"".join(items)}</ul>')
    for kind, heading in HEADINGS.items():
        entries = {r: sources[r] for r in releases if r in sources and sources[r].spec.kind == kind}
        if entries:
            title = f"{heading} ({unit})" if unit and kind == "value" else heading
            table = render_levels if kind == "level" else render_histograms
            parts.append(f'<div class="weave-scroll">{table(entries, title, odd)}</div>')
    absent = [release for release in releases if release not in sources]
    if absent:
        parts.append(f'<p class="weave-absent">Not mapped in {escape(join_names(absent))}.</p>')
    ordered = {r: sources[r] for r in releases if r in sources}
    parts.append(render_limits(ordered))
    parts.append(render_rules(ordered))
    return "".join(parts)


def concept_title(code: str) -> tuple[str, str]:
    name, _, unit = code.partition("//")
    if name in AKI_TITLES:
        return AKI_TITLES[name], ""
    words = [word.upper() if word in ACRONYMS else word for word in name.split("_")]
    if words[0].islower():
        words[0] = words[0].capitalize()
    return " ".join(words), unit


def render(profiles: Profiles) -> str:
    """Render collapsible concepts for the documentation."""
    releases = sorted({release for sources in profiles.values() for release in sources})
    parts = ['<div class="weave-ui weave-profiles">']
    for index, (code, sources) in enumerate(profiles.items()):
        title, unit = concept_title(code)
        parts.append(
            f"<details{' open' if index == 0 else ''}><summary>{escape(title)} <small>{escape(unit)}</small></summary>"
            f"{render_concept(sources, releases, findings(sources, comparisons(sources)))}</details>"
        )
    parts.append("</div>")
    return "".join(parts)


def sparkline(entry: Entry, labels: list[str], top: int) -> str:
    """Draw a cell of the overview from band midpoints on the concept's shared scale."""
    assert entry.profile is not None and entry.profile.histogram is not None
    width, height = 42 / len(labels), 20
    path, masks = [], []
    for label, lower in zip(entry.spec.labels, entry.profile.histogram):
        x = labels.index(label) * width
        if lower is None:
            masks.append(f'<text x="{x + width / 2:.4g}" y="20" text-anchor="middle">*</text>')
            continue
        if lower == 0:
            continue
        bar = max(sum(edges(lower)) / 2 / top * height, 1)
        path.append(f"M{x:.4g} {height}v-{bar:.3g}h{width - min(1, width / 4):.3g}V{height}z")
    return f'<svg viewBox="0 0 42 {height}" aria-hidden="true"><path d="{"".join(path)}"/>{"".join(masks)}</svg>'


def render_overview(
    profiles: Profiles, releases: list[str], prompts: dict[str, list[Finding]], gaps: dict[str, Gaps]
) -> str:
    """Weave concepts and releases into one table. Each cell shows the shape or the coverage."""
    parts = ['<table class="weave-overview"><thead><tr><th scope="col">Concept</th>']
    for release in releases:
        name, _, version = release.partition("/")
        label = escape(name) + (f"<small>{escape(version)}</small>" if version else "")
        parts.append(f'<th scope="col" data-release="{escape(release)}">{label}</th>')
    parts.append("</tr></thead><tbody>")
    category = None
    for code, sources in profiles.items():
        title, unit = concept_title(code)
        name = code.partition("//")[0]
        spec = next(iter(sources.values())).spec
        if spec.category != category:
            category = spec.category
            parts.append(f'<tr class="group"><th colspan="{len(releases) + 1}">{escape(category)}</th></tr>')
        found = prompts[code]
        odd = highlighted(found)
        labels: dict[str, dict[str, None]] = {}
        for e in sources.values():
            labels.setdefault(e.spec.kind, {}).update(dict.fromkeys(e.spec.labels))
        top = scale(sources)
        points = max((abs(gap[0]) for gap in gaps[code].values()), default=0)
        parts.append(
            f'<tr data-name="{escape(name)}" data-unit="{escape(unit)}" data-category="{escape(spec.category)}" '
            f'data-points="{points}" data-prompts="{" ".join(f.kind for f in found)}">'
            f'<th scope="row"><a href="#{escape(name)}">{escape(title)}</a> <small>{escape(unit)}</small></th>'
        )
        for release in releases:
            entry = sources.get(release)
            if entry is None:
                parts.append('<td class="is-none"><span>Not mapped</span></td>')
            elif entry.missing:
                parts.append(f'<td class="is-missing"><span>{NO_FILE}</span></td>')
            elif entry.profile is None:
                parts.append('<td class="is-withheld"><span>Withheld</span></td>')
            else:
                coverage = edges(entry.profile.coverage)[0]
                bars = entry.profile.histogram
                state = "is-odd" if release in odd else ""
                if entry.profile.values_excluded == 100:
                    state = "is-excluded"
                elif bars is None:
                    state = "is-hidden" if entry.profile.coverage else "is-empty"
                elif None in bars:
                    state += " is-partial"
                drawing = sparkline(entry, list(labels[entry.spec.kind]), top) if bars else ""
                if state == "is-excluded":
                    drawing = f"<span>{ALL_EXCLUDED}</span>"
                parts.append(
                    f'<td class="{state.strip()}" data-coverage="{coverage}" style="--lo:{coverage}">'
                    f"{drawing}<b>{interval(entry.profile.coverage).removesuffix('%')}</b></td>"
                )
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


RESTRICTED = "Restricted. Keep inside the approved environment. Do not publish or commit."
SYNTHETIC = (
    "Synthetic data. Every percentage here is invented. Examples A–F borrow the mapping layout of real "
    "releases so that this page looks like a real one."
)


def render_releases(profiles: Profiles, releases: list[str]) -> str:
    """Introduce the releases by how many concepts each one offers."""
    parts = [
        '<table class="weave-releases"><thead><tr><th scope="col">Release</th><th scope="col">Concepts mapped</th>'
        '<th scope="col">With output</th><th scope="col">With a distribution shown</th></tr></thead><tbody>'
    ]
    for release in releases:
        entries = [sources[release] for sources in profiles.values() if release in sources]
        written = [entry for entry in entries if not entry.missing]
        shown = sum(entry.profile is not None and entry.profile.histogram is not None for entry in written)
        parts.append(
            f'<tr><th scope="row">{escape(release)}</th><td>{len(entries)}</td><td>{len(written)}</td><td>{shown}</td></tr>'
        )
    parts.append("</tbody></table>")
    return "".join(parts)


def render_page(profiles: Profiles, notice: str) -> str:
    """Build one self-contained page. Its policy allows a single known script and no network access."""
    releases = sorted({release for sources in profiles.values() for release in sources})
    gaps = {code: comparisons(sources) for code, sources in profiles.items()}
    prompts = {code: findings(sources, gaps[code]) for code, sources in profiles.items()}

    def catalogue_order(code: str) -> tuple[str, str]:
        return next(iter(profiles[code].values())).spec.category, code.lower()

    profiles = {code: profiles[code] for code in sorted(profiles, key=catalogue_order)}
    articles = []
    for code, sources in profiles.items():
        heading, unit = concept_title(code)
        spec = next(iter(sources.values())).spec
        facts = [spec.category] if spec.category else []
        low, high = spec.limits
        if low is not None or high is not None:
            bounds = (
                f"{low:g} to {high:g}" if None not in (low, high) else f"≥ {low:g}" if high is None else f"≤ {high:g}"
            )
            facts.append(f"Limits {bounds} {unit}".strip())
        facts.append(f"Concept version {spec.version}")
        articles.append(
            f'<article id="{escape(code.partition("//")[0])}"><header><h2>{escape(heading)} '
            f"<small>{escape(unit)}</small></h2><p>{''.join(f'<span>{escape(f)}</span>' for f in facts)}</p></header>"
            f"{render_concept(sources, releases, prompts[code])}</article>"
        )
    # The template, styles and script share this file's name.
    page = Path(__file__)
    script = page.with_suffix(".js").read_text()
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    fields = {
        "policy": f"default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; "
        "base-uri 'none'; form-action 'none'",
        "css": (ROOT / "docs/assets/css/distributions.css").read_text() + page.with_suffix(".css").read_text(),
        "notice": escape(notice),
        "count": f"{len(profiles)} concepts in {len(releases)} release{'s' if len(releases) != 1 else ''}",
        "difference": str(DIFFERENCE),
        "releases": render_releases(profiles, releases),
        "overview": render_overview(profiles, releases, prompts, gaps),
        "articles": "".join(articles),
        "script": script,
    }
    return re.sub(r"\{\{(\w+)\}\}", lambda match: fields[match[1]], page.with_suffix(".html").read_text())


def discover_sources(project: Path) -> list[list[str]]:
    """Select the newest completed release of each ICU database in a shared project."""
    sources = []
    datasets = project / "datasets"
    legacy = datasets / "concept"
    for dataset in ICU:
        versions = [p.name for p in (CONFIGS / "datasets" / dataset).iterdir() if p.is_dir()]
        for version in sorted(versions, key=lambda v: tuple(map(int, v.split("."))), reverse=True):
            release = f"{dataset}/{version}"
            ready = (datasets / release / "concept/.complete").is_file()
            if (legacy / ".complete").is_file():
                ready = ready or any((legacy / "data").glob(f"*/*/{release}.parquet"))
            if ready:
                sources.append([release, str(project)])
                break
    if not sources:
        raise ReviewError("No completed ICU releases found. Check --project and the default Concept step.")
    return sources


def review_html(sources: list[list[str]]) -> str:
    """Build one restricted comparison without combining overlapping releases."""
    profiles: Profiles = {}
    seen = set()
    for release, project in sources:
        name = release.partition("/")[0]
        if name in seen or (name.startswith("mimic-") and any(other.startswith("mimic-") for other in seen)):
            raise ReviewError("Select one --source release per database family.")
        seen.add(name)
        for code, profile in read_source(release, Path(project)).items():
            profiles.setdefault(code, {})[release] = profile
    return render_page(profiles, RESTRICTED)


def write_review(sources: list[list[str]], output: Path) -> None:
    """Check all destinations and build all reports before writing any new private files."""
    if "CI" in os.environ or "GITHUB_ACTIONS" in os.environ:
        raise ReviewError("Offline use only")
    suffix = ".restricted.html"
    if not output.name.endswith(suffix):
        raise ReviewError("Choose a new --output filename ending in .restricted.html.")
    try:
        parent = output.parent.resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise ReviewError(
            "The --output directory does not exist. Create a private directory outside Git first."
        ) from None
    except OSError:
        raise ReviewError("Cannot access the --output directory. Check its permissions.") from None
    if not parent.is_dir():
        raise ReviewError("The parent of --output must be a directory.")
    output = parent / output.name
    if output.is_relative_to(ROOT) or any((p / ".git").exists() for p in output.parents):
        raise ReviewError("--output is inside a Git checkout. Use a private directory outside Git.")
    if not os.access(parent, os.W_OK | os.X_OK):
        raise ReviewError("The --output directory is not writable. Choose a writable private directory outside Git.")
    batches = {output: sources}
    names = {source[0].partition("/")[0] for source in sources}
    if {"mimic-iii", "mimic-iv"} <= names:
        extra = output.with_name(output.name.removesuffix(suffix) + ".mimic-iii" + suffix)
        batches[output] = [s for s in sources if not s[0].startswith("mimic-iii/")]
        batches[extra] = [s for s in sources if s[0].startswith("mimic-iii/")]
    for path in batches:
        if path.exists() or path.is_symlink():
            label = "The main report" if path == output else "The separate MIMIC-III report"
            raise ReportExistsError(f"{label} already exists. Choose a new --output name.")
    reports = {path: review_html(batch) for path, batch in batches.items()}
    for path, report in reports.items():
        try:
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
                file.write(report)
        except FileExistsError:
            raise ReportExistsError("A report already exists. Choose a new --output name.") from None
        except OSError:
            raise ReviewError("Cannot write the report. Check --output permissions and free space.") from None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, exit_on_error=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--demo",
        action="store_true",
        help="Print synthetic HTML for the documentation. With --output, write a full synthetic report instead.",
    )
    mode.add_argument(
        "--source",
        nargs=2,
        action="append",
        metavar=("DATASET/VERSION", "PROJECT"),
        help="Review every mapped concept for a specific release. May be repeated.",
    )
    mode.add_argument(
        "--project", type=Path, help="Review all mapped concepts in each ICU database's latest completed release"
    )
    parser.add_argument(
        "--output", type=Path, help="New *.restricted.html outside Git for reviews, or a new *.html for --demo."
    )
    try:
        args = parser.parse_args()
    except argparse.ArgumentError:
        parser.error("Invalid arguments. See --help for the supported options.")
    if args.demo:
        if not args.output:
            print(render(synthetic()))
        elif args.output.suffix != ".html" or args.output.name.endswith(".restricted.html"):
            parser.error("Use a new .html filename without .restricted.html for the synthetic preview.")
        else:
            page = render_page(synthetic_project(), SYNTHETIC)
            try:
                with args.output.open("x", encoding="utf-8") as file:
                    file.write(page)
            except OSError:
                parser.error("Cannot write the preview. Choose a new .html name in a writable directory.")
        return
    if not args.output:
        parser.error("Local review requires --output")
    if "CI" in os.environ or "GITHUB_ACTIONS" in os.environ:
        parser.error("Offline use only")
    try:
        sources = discover_sources(args.project) if args.project else args.source
        write_review(sources, args.output)
    except (ReviewError, ReportExistsError) as exc:
        parser.error(str(exc))
    except (OSError, ValueError, TypeError, KeyError, pl.exceptions.PolarsError):
        # Exceptions from readers may contain patient values or local paths.
        parser.error("Cannot load the project or mappings. Check the project and the WeavEHR checkout.")


if __name__ == "__main__":
    main()
