"""Review all mapped ICU concepts offline, or generate a wholly synthetic documentation example."""

from __future__ import annotations

import argparse
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import polars as pl
import yaml

if TYPE_CHECKING:
    from collections.abc import Generator

    from weavehr.steps.concept.config.concept import ConceptConfig

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs"
ICU = ("aumc", "eicu-crd", "hirid", "mimic-iii", "mimic-iv", "nwicu", "sic")
COUNT_ONLY = {"patient_race", "patient_sex", "patient_admission_type", "discharge_note", "radiology_note"}
AKI_TITLES = {"aki": "AKI", "aki_creatinine": "AKI by creatinine", "aki_urine_output": "AKI by urine output"}
MIN_CELL_SIZE = 10
MIN_COHORT = 200
BAND = 5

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
class Distribution:
    """A fixed display definition derived entirely from the effective configuration."""

    code: str
    version: str
    codes: tuple[str, ...]
    kind: Literal["value", "level", "count", "stage"]
    cuts: tuple[float, ...] = ()
    has_limits: bool = True

    @property
    def labels(self) -> tuple[str, ...]:
        if self.kind == "stage":
            return ("0", "1", "2", "3")
        if self.kind == "level":
            return tuple(c.removeprefix(self.code + "//") if c != self.code else "Unspecified" for c in self.codes)
        if self.kind == "count":
            return ("1", "2", "3–4", "≥5")
        edges = self.cuts
        return (f"<{edges[0]:g}", *(f"{lo:g}–{hi:g}" for lo, hi in zip(edges, edges[1:])), f"≥{edges[-1]:g}")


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
            specs.append(spec)
    return tuple(specs)


@dataclass(frozen=True)
class Profile:
    """Only coarse percentage bands can reach the renderer. None always means withheld."""

    coverage: int
    repeated: int | None
    flagged: int | None
    histogram: tuple[int | None, ...] | None


def band(count: int, total: int) -> int | None:
    """Return a five-point lower bound only if the cell and its complement have enough subjects."""
    if min(count, total - count) < MIN_CELL_SIZE:
        return None
    return (100 * count // total // BAND) * BAND


def histogram_bands(counts: list[int]) -> tuple[int | None, ...] | None:
    """Mask small bins and protective neighbours without changing the denominator or bin boundaries."""
    total = sum(counts)
    bars = [band(count, total) for count in counts]
    if None not in bars:
        return tuple(bars)

    # Protect at least one other bin, even for an empty tail. Use configured order, never rank observed counts.
    # With a known total, the hidden sum must fit any small count (0 to k-1) plus a protective cell of at least k.
    hidden = sum(count for count, bar in zip(counts, bars) if bar is None)
    first = bars.index(None)
    for i in [*range(first - 1, -1, -1), *range(first + 1, len(bars))]:
        if bars[i] is None:
            continue
        bars[i] = None
        hidden += counts[i]
        if hidden >= 2 * MIN_CELL_SIZE - 1:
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
    observed = (
        events.select("subject_id", "time", "code", value.alias("value"), flag.alias("flag"))
        .group_by("subject_id")
        .agg(
            mismatch.any().alias("mismatch"),
            result.alias("result"),
            valid.sum().alias("n"),
            pl.col("flag").any().alias("flagged"),
            pl.col("flag").is_not_null().all().alias("checked"),
        )
        .collect(engine="streaming")
    )
    if observed["mismatch"].any():
        if spec.kind == "stage":
            raise ReviewError("Expected the configured AKI code and integer stages from 0 to 3.")
        raise ReviewError("Unexpected code, unit or level. Check that the mappings match the Concept outputs.")
    measured = observed.filter(pl.col("n") > 0)
    coverage = band(measured.height, n_subjects)
    if coverage is None:
        return None

    if spec.kind in {"level", "stage"}:
        indices = measured["result"].cast(pl.UInt32)
    else:
        target = pl.col("n" if spec.kind == "count" else "result")
        indices = measured.select(
            pl.sum_horizontal([(target >= edge).cast(pl.UInt32) for edge in spec.cuts])
        ).to_series()
    histogram = histogram_bands([int((indices == i).sum()) for i in range(len(spec.labels))])
    # Test companion rates against the visible partition. Splitting masked bins here could distinguish
    # an empty bin from a small nonempty one through the presence of a rate.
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

    checked = observed.filter((pl.col("n") > 0) | pl.col("flagged"))
    flagged_only = checked.height - measured.height
    unassessed = n_subjects - checked.height
    flagged = None
    if (
        spec.has_limits
        and checked["checked"].all()
        and not any(0 < size < MIN_CELL_SIZE for size in (flagged_only, unassessed))
        and strata.group_by(*keys, "flagged").len()["len"].ge(MIN_CELL_SIZE).all()
    ):
        flagged = band(int(checked["flagged"].sum()), checked.height)
    return Profile(coverage, repeated, flagged, histogram)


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
            events = pl.DataFrame({"subject_id": ids, "numeric_value": measurements}).with_columns(
                time=pl.lit(start),
                code=pl.lit(code),
                out_of_range=(pl.col("subject_id") % (6 + 250 * offset) == 0) & (pl.int_range(pl.len()) >= n_subjects),
            )
            spec = Distribution(code, "1.0.0", (code,), "value", tuple(cuts))
            result[code][label] = Entry(spec, summarise(n_subjects, events.lazy(), spec))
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


def interval(lower: int | None) -> str:
    """Format a band without embedding underlying counts, even in attributes."""
    if lower is None:
        return "Withheld"
    return f"{lower}–{lower + BAND}%"


def render_bins(entries: dict[str, Entry], heading: str) -> str:
    """Align configured categories even when releases map different subsets."""
    labels = dict.fromkeys(label for entry in entries.values() for label in entry.spec.labels)
    parts = ['<table class="weave-bins"><thead><tr>', f'<th scope="col">{escape(heading)}</th>']
    parts.extend(f'<th scope="col">{escape(label)}</th>' for label in entries)
    parts.append("</tr></thead><tbody>")
    for index, label in enumerate(labels):
        parts.append(f'<tr><th scope="row">{escape(label.replace("_", " "))}</th>')
        for entry in entries.values():
            if entry.profile is None:
                if index == 0:
                    parts.append(f'<td rowspan="{len(labels)}">Withheld</td>')
            elif label not in entry.spec.labels:
                parts.append("<td>Not mapped</td>")
            else:
                histogram = entry.profile.histogram
                lower = histogram[entry.spec.labels.index(label)] if histogram is not None else None
                if lower is None:
                    parts.append('<td><span aria-label="Withheld">*</span></td>')
                    continue
                parts.append(
                    f'<td><div class="weave-bar"><span style="width:{lower}%" aria-hidden="true"></span>'
                    f"{interval(lower)}</div></td>"
                )
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def render(profiles: Profiles, *, navigate: bool = False) -> str:
    """Render only source labels, configured bins and levels, file status and protected bands."""
    releases = sorted({release for sources in profiles.values() for release in sources})
    parts = [
        '<div class="weave-profiles">',
        f"<p><strong>*</strong> marks a bin with fewer than {MIN_CELL_SIZE} subjects or another bin hidden "
        "to prevent subtraction. Histogram percentages include all measured subjects in the denominator.</p>",
    ]
    if navigate:
        initials: dict[str, int] = {}
        for index, code in enumerate(profiles):
            initials.setdefault(code[0].upper(), index)
        parts.append('<nav aria-label="Jump to concept by initial">')
        parts.extend(f'<a href="#concept-{index}">{escape(letter)}</a>' for letter, index in initials.items())
        parts.append("</nav>")
    for index, (code, sources) in enumerate(profiles.items()):
        name, _, unit = code.partition("//")
        title = AKI_TITLES.get(name, name.replace("_", " ").capitalize())
        if unit and name not in AKI_TITLES:
            title += f" · {unit}"
        if all(entry.missing for entry in sources.values()):
            title += " · Missing output"
        parts.append(
            f'<details id="concept-{index}"{" open" if index == 0 else ""}><summary>{escape(title)}</summary>'
            '<div class="weave-scroll"><table class="weave-metrics"><thead><tr><th>Source</th><th>Coverage</th>'
            "<th>Repeated</th><th>Flagged</th></tr></thead><tbody>"
        )
        for release in releases:
            parts.append(f'<tr><th scope="row">{escape(release)}</th>')
            entry = sources.get(release)
            if entry is None:
                parts.append('<td colspan="3">Not mapped</td>')
            elif entry.missing:
                parts.append('<td colspan="3">Missing output</td>')
            elif entry.profile is None:
                parts.append('<td colspan="3">Withheld</td>')
            else:
                for value in (entry.profile.coverage, entry.profile.repeated):
                    parts.append(f"<td>{interval(value)}</td>")
                flagged = interval(entry.profile.flagged) if entry.spec.has_limits else "No limits"
                parts.append(f"<td>{flagged}</td>")
            parts.append("</tr>")
        parts.append("</tbody></table>")
        headings = {
            "stage": "Highest recorded AKI stage per subject",
            "value": f"First value ({unit})" if unit else "First value",
            "level": "First category",
            "count": "Events per subject",
        }
        for kind, heading in headings.items():
            entries = {s: e for s, e in sources.items() if not e.missing and e.spec.kind == kind}
            if entries:
                parts.append(render_bins(entries, heading))
        parts.append("</div></details>")
    parts.append("</div>")
    return "".join(parts)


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
    css = (ROOT / "docs/assets/css/distributions.css").read_text()
    ordered = dict(sorted(profiles.items(), key=lambda item: item[0].lower()))
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        "<title>Restricted concept review</title><style>body{font:16px/1.5 system-ui;max-width:65rem;margin:2rem auto;"
        f"padding:0 1rem}}{css}</style><main><h1>Restricted concept review</h1>"
        "<p><strong>Keep inside the approved environment. Do not publish or commit.</strong></p>"
        "<p>Each subject contributes once per concept across their full record. A subject is a distinct MEDS ID "
        "within one release. One person may have multiple IDs.</p>"
        "<p>Coverage is the share of subjects across all available mapped concept files with a usable result. "
        "Repeated is the share of measured subjects with multiple results. Flagged is the share of assessed subjects "
        "with a limit violation. AKI panels use the highest recorded stage per subject. Other panels use the first "
        "usable value, first category or event count. "
        "Bands include the lower edge and exclude the upper edge. Bar length shows the lower edge.</p>"
        f"{render(ordered, navigate=True)}</main></html>"
    )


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
    mode.add_argument("--demo", action="store_true", help="Print synthetic HTML for the documentation")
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
        "--output", type=Path, help="New *.restricted.html outside Git. Batch runs separate overlapping MIMIC releases."
    )
    try:
        args = parser.parse_args()
    except argparse.ArgumentError:
        parser.error("Invalid arguments. See --help for the supported options.")
    if args.demo:
        if args.output:
            parser.error("The demo takes no additional options")
        print(render(synthetic()))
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
