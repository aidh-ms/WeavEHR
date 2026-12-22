"""Review all mapped ICU concepts offline, or generate a wholly synthetic documentation example."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import polars as pl
import yaml

if TYPE_CHECKING:
    from weavehr.steps.concept.config.concept import ConceptConfig

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs"
ICU = ("aumc", "eicu-crd", "hirid", "mimic-iii", "mimic-iv", "nwicu", "sic")
COUNT_ONLY = {"patient_race", "patient_sex", "patient_admission_type", "discharge_note", "radiology_note"}
MIN_CELL_SIZE = 20
MIN_COHORT = 200
BAND = 5

# These display presets never determine which concepts are read.
BINS: dict[str, list[float]] = yaml.safe_load(Path(__file__).with_name("concept_distribution_bins.yml").read_text())


@dataclass(frozen=True)
class Distribution:
    """A fixed display definition derived entirely from the effective configuration."""

    code: str
    version: str
    codes: tuple[str, ...]
    kind: Literal["value", "level", "count"]
    cuts: tuple[float, ...] = ()

    @property
    def labels(self) -> tuple[str, ...]:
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
    if concept.name in COUNT_ONLY:
        return Distribution(code, concept.version, codes, "count", (2, 3, 5))
    if len(codes) > 1:
        return Distribution(code, concept.version, codes, "level")
    if numeric and not concept.levels:
        # Future numeric concepts get fixed breaks even before a tailored scale is available.
        cuts = BINS.get(code)
        if cuts is None:
            lo, hi = concept.limits.min, concept.limits.max
            cuts = (
                [lo + (hi - lo) * i / 5 for i in range(1, 5)]
                if lo is not None and hi is not None and lo < hi
                else [1, 10, 100]
            )
        return Distribution(code, concept.version, codes, "value", tuple(cuts))
    # Single-level mappings and positive markers have no variation in their codes.
    return Distribution(code, concept.version, codes, "count", (2, 3, 5))


@cache
def mapped_concepts(release: str) -> tuple[Distribution, ...]:
    """Resolve this checkout's mappings without changing the project's global registries."""
    from weavehr.steps.concept.config.concept import ConceptConfig

    dataset, version = release.split("/")
    root = CONFIGS / "datasets" / dataset / version
    if dataset not in ICU or not all(p.isascii() and p.isdecimal() for p in version.split(".")) or not root.is_dir():
        raise ValueError("Unsupported release")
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
    histogram: tuple[int, ...] | None


def band(count: int, total: int) -> int | None:
    """Return a five-point lower bound only if the cell and its complement have enough index stays."""
    if min(count, total - count) < MIN_CELL_SIZE:
        return None
    return (100 * count // total // BAND) * BAND


def validate_stays(stays: pl.DataFrame) -> None:
    """Require one index stay per patient key and an unambiguous MEDS join."""
    for key in ("person_id", "subject_id"):
        col = stays[key]
        if not col.dtype.is_integer() or col.null_count() or col.n_unique() != stays.height:
            raise ValueError("Expected distinct integer identifiers")
    if any(stays[key].dtype != pl.Datetime("us") or stays[key].null_count() for key in ("start", "end")):
        raise ValueError("Invalid stay timestamps")
    if (stays["start"] >= stays["end"]).any():
        raise ValueError("Empty or reversed stay")


def summarise(stays: pl.DataFrame, events: pl.LazyFrame, spec: Distribution) -> Profile | None:
    """Use one first result, level or event count per index stay in [start, end)."""
    validate_stays(stays)
    if stays.height < MIN_COHORT:
        return None
    schema = events.collect_schema()
    if schema["time"] != pl.Datetime("us") or schema["code"] != pl.String:
        raise ValueError("Unexpected event schema")
    flag = pl.col("out_of_range") if "out_of_range" in schema else pl.lit(None, dtype=pl.Boolean)
    if schema.get("out_of_range", pl.Boolean) != pl.Boolean:
        raise ValueError("Expected a Boolean limit flag")

    # Project away free text and extensions before joining. Only configured codes can become labels.
    code = pl.col("code")
    if spec.kind == "value":
        if not schema["numeric_value"].is_numeric():
            raise ValueError("Expected numeric measurements")
        value = pl.col("numeric_value")
    elif spec.kind == "level":
        value = code.replace_strict(dict(zip(spec.codes, range(len(spec.codes)))), default=None, return_dtype=pl.UInt32)
    else:
        value = pl.lit(1)

    valid = pl.col("value").is_finite() & ~pl.col("flag").fill_null(False)
    first = (
        pl.lit(None)
        if spec.kind == "count"
        else pl.when(valid).then(pl.col("value")).sort_by("time", "value").drop_nulls().first()
    )
    observed = (
        events.select("subject_id", "time", "code", value.alias("value"), flag.alias("flag"))
        .join(stays.lazy().select("subject_id", "start", "end"), on="subject_id")
        .filter(pl.col("time").is_between("start", "end", closed="left"))
        .group_by("subject_id")
        .agg(
            (~code.is_in(spec.codes)).fill_null(True).any().alias("mismatch"),
            first.alias("first"),
            valid.sum().alias("n"),
            pl.col("flag").any().alias("flagged"),
            pl.col("flag").is_not_null().all().alias("checked"),
        )
        .collect(engine="streaming")
    )
    if observed["mismatch"].any():
        raise ValueError("Unexpected code, unit or level")
    measured = observed.filter(pl.col("n") > 0)
    coverage = band(measured.height, stays.height)
    if coverage is None:
        return None

    # Withhold the entire distribution when any cell or complement fails, including an empty category.
    if spec.kind == "level":
        indices = measured["first"]
    else:
        target = pl.col("n" if spec.kind == "count" else "first")
        indices = measured.select(
            pl.sum_horizontal([(target >= edge).cast(pl.UInt32) for edge in spec.cuts])
        ).to_series()
    bars = [band(int((indices == i).sum()), measured.height) for i in range(len(spec.labels))]
    histogram = None if None in bars else tuple(b for b in bars if b is not None)
    # Subtracting two well-supported measures can still isolate a few stays.
    strata = measured.with_columns(indices.alias("bin"), (pl.col("n") > 1).alias("repeat"))
    keys = ["bin"] if histogram else []
    repeated = band(int(strata["repeat"].sum()), measured.height)
    if repeated is not None:
        if strata.group_by(*keys, "repeat").len()["len"].lt(MIN_CELL_SIZE).any():
            repeated = None
        else:
            keys.append("repeat")

    checked = observed.filter((pl.col("n") > 0) | pl.col("flagged"))
    flagged_only = checked.height - measured.height
    unassessed = stays.height - checked.height
    flagged = None
    if (
        checked["checked"].all()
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
    stays = pl.DataFrame({"person_id": range(10000), "subject_id": range(10000)}).with_columns(
        start=pl.lit(start), end=pl.lit(start + timedelta(days=1))
    )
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
            ids = [*range(size), *range(size // (2 + offset))]
            events = pl.DataFrame(
                {"subject_id": ids, "numeric_value": [pool[i % len(pool)] for i in ids]}
            ).with_columns(
                time=pl.lit(start),
                code=pl.lit(code),
                out_of_range=(pl.col("subject_id") % (6 + 250 * offset) == 0) & (pl.int_range(pl.len()) >= size),
            )
            spec = Distribution(code, "1.0.0", (code,), "value", tuple(cuts))
            result[code][label] = Entry(spec, summarise(stays, events.lazy(), spec))
    return result


def read_source(release: str, project: Path, cohort: Path) -> dict[str, Entry]:
    """Review only configured concept versions for this release, one Parquet file at a time."""
    specs = mapped_concepts(release)
    dataset, version = release.split("/")
    columns = ["dataset", "version", "subject_id", "start", "end"]
    if dataset != "hirid":
        columns.append("person_id")
    stays = pl.read_parquet(cohort, columns=columns, glob=False)
    if (
        not stays.height
        or stays["dataset"].unique().to_list() != [dataset]
        or stays["version"].unique().to_list() != [version]
    ):
        raise ValueError("Cohort belongs to another release")
    if dataset == "hirid":
        # HiRID assigns a fresh patientid (MEDS subject_id) to each ICU admission.
        stays = stays.with_columns(person_id=pl.col("subject_id"))
    datasets = project / "datasets"
    step = datasets / release / "concept"
    legacy = datasets / "concept"
    if step.exists() and legacy.exists():
        raise ValueError("Mixed project layouts")
    if not step.exists():
        step = legacy
    if not (step / ".complete").is_file():
        raise ValueError("Incomplete project")
    validate_stays(stays)
    profiles = {}
    for spec in specs:
        name = spec.code.partition("//")[0]
        relative = (
            Path(name) / spec.version / f"{release}.parquet"
            if step == legacy
            else Path(name) / f"{spec.version}.parquet"
        )
        path = step / "data" / relative
        if not path.is_file():
            profiles[spec.code] = Entry(spec, None, missing=True)
            continue
        profiles[spec.code] = Entry(spec, summarise(stays, pl.scan_parquet(path, glob=False), spec))
    if not profiles:
        raise ValueError("No configured mappings")
    return profiles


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
            if entry.profile is None or entry.profile.histogram is None:
                if index == 0:
                    parts.append(f'<td rowspan="{len(labels)}">Withheld</td>')
            elif label not in entry.spec.labels:
                parts.append("<td>Not mapped</td>")
            else:
                lower = entry.profile.histogram[entry.spec.labels.index(label)]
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
    parts = ['<div class="weave-profiles">']
    if navigate:
        initials: dict[str, int] = {}
        for index, code in enumerate(profiles):
            initials.setdefault(code[0].upper(), index)
        parts.append('<nav aria-label="Jump to concept by initial">')
        parts.extend(f'<a href="#concept-{index}">{escape(letter)}</a>' for letter, index in initials.items())
        parts.append("</nav>")
    for index, (code, sources) in enumerate(profiles.items()):
        name, _, unit = code.partition("//")
        title = name.replace("_", " ").capitalize()
        if unit:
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
                for value in (entry.profile.coverage, entry.profile.repeated, entry.profile.flagged):
                    parts.append(f"<td>{interval(value)}</td>")
            parts.append("</tr>")
        parts.append("</tbody></table>")
        headings = {
            "value": f"First value ({unit})" if unit else "First value",
            "level": "First category",
            "count": "Events per stay",
        }
        for kind, heading in headings.items():
            entries = {s: e for s, e in sources.items() if not e.missing and e.spec.kind == kind}
            if entries:
                parts.append(render_bins(entries, heading))
        parts.append("</div></details>")
    parts.append("</div>")
    return "".join(parts)


class DiscoveryError(ValueError):
    """Only configured release names and static instructions may appear in discovery errors."""


def discover_sources(project: Path, index_dir: Path) -> list[list[str]]:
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
                index = index_dir / f"{release}.parquet"
                if not index.is_file():
                    raise DiscoveryError(f"Missing index. Expected {release}.parquet under --index-dir.")
                sources.append([release, str(project), str(index)])
                break
    if not sources:
        raise DiscoveryError("No completed ICU releases found. Check --project and the default Concept step.")
    return sources


def review_html(sources: list[list[str]]) -> str:
    """Build one restricted comparison without combining overlapping releases."""
    profiles: Profiles = {}
    seen = set()
    for release, project, cohort in sources:
        name = release.partition("/")[0]
        if name in seen or (name.startswith("mimic-") and any(other.startswith("mimic-") for other in seen)):
            raise ValueError("One release per database family")
        seen.add(name)
        for code, profile in read_source(release, Path(project), Path(cohort)).items():
            profiles.setdefault(code, {})[release] = profile
    hirid_note = ""
    if "hirid" in seen:
        hirid_note = (
            "<p>HiRID counts each patientid as a separate patient. Readmissions receive new IDs, "
            "so suppression thresholds count ICU admissions in HiRID.</p>"
        )
    css = (ROOT / "docs/assets/css/distributions.css").read_text()
    ordered = dict(sorted(profiles.items(), key=lambda item: item[0].lower()))
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        "<title>Restricted concept review</title><style>body{font:16px/1.5 system-ui;max-width:65rem;margin:2rem auto;"
        f"padding:0 1rem}}{css}</style><main><h1>Restricted concept review</h1>"
        "<p><strong>Keep inside the approved environment. Do not publish or commit.</strong></p>"
        f"{hirid_note}"
        "<p>One index ICU stay per patient key. Coverage is the share with a usable result. Repeated is the share of "
        "measured stays with multiple results. Flagged is the share of assessed stays with a limit violation. "
        "Each histogram uses one first value, first category or event count per measured stay. "
        "Bands include the lower edge and exclude the upper edge. Bar length shows the lower edge.</p>"
        f"{render(ordered, navigate=True)}</main></html>"
    )


def write_review(sources: list[list[str]], output: Path) -> None:
    """Check all destinations and build all reports before writing any new private files."""
    if "CI" in os.environ or "GITHUB_ACTIONS" in os.environ:
        raise ValueError("Offline use only")
    output = output.parent.resolve(strict=True) / output.name
    suffix = ".restricted.html"
    if (
        not output.name.endswith(suffix)
        or output.is_relative_to(ROOT)
        or any((p / ".git").exists() for p in output.parents)
    ):
        raise ValueError("Use a private directory outside the repository")
    batches = {output: sources}
    names = {source[0].partition("/")[0] for source in sources}
    if {"mimic-iii", "mimic-iv"} <= names:
        extra = output.with_name(output.name.removesuffix(suffix) + ".mimic-iii" + suffix)
        batches[output] = [s for s in sources if not s[0].startswith("mimic-iii/")]
        batches[extra] = [s for s in sources if s[0].startswith("mimic-iii/")]
    if any(path.exists() or path.is_symlink() for path in batches):
        raise FileExistsError("Choose new report names")
    reports = {path: review_html(batch) for path, batch in batches.items()}
    for path, report in reports.items():
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
            file.write(report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, exit_on_error=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="Print synthetic HTML for the documentation")
    mode.add_argument(
        "--source",
        nargs=3,
        action="append",
        metavar=("DATASET/VERSION", "PROJECT", "INDEX_STAYS"),
        help="Review every mapped concept for a specific release. May be repeated.",
    )
    mode.add_argument(
        "--project", type=Path, help="Review all mapped concepts in each ICU database's latest completed release"
    )
    parser.add_argument(
        "--index-dir", type=Path, help="With --project, read DATASET/VERSION.parquet under this directory"
    )
    parser.add_argument(
        "--verified-person-keys", action="store_true", help="Confirm person linkage for all sources except HiRID"
    )
    parser.add_argument(
        "--output", type=Path, help="New *.restricted.html outside Git. Batch runs separate overlapping MIMIC releases."
    )
    try:
        args = parser.parse_args()
    except argparse.ArgumentError:
        parser.error("Invalid arguments. See --help for the supported options.")
    if args.demo:
        if args.output or args.verified_person_keys or args.index_dir:
            parser.error("The demo takes no additional options")
        print(render(synthetic()))
        return
    if not args.output:
        parser.error("Local review requires --output")
    if bool(args.project) != bool(args.index_dir):
        parser.error("--project and --index-dir must be used together")
    if "CI" in os.environ or "GITHUB_ACTIONS" in os.environ:
        parser.error("Offline use only")
    try:
        sources = discover_sources(args.project, args.index_dir) if args.project else args.source
        if not args.verified_person_keys and any(not release.startswith("hirid/") for release, _, _ in sources):
            parser.error("Sources other than HiRID require --verified-person-keys")
        write_review(sources, args.output)
    except DiscoveryError as exc:
        parser.error(str(exc))
    except (OSError, ValueError, TypeError, KeyError, pl.exceptions.PolarsError):
        # Exceptions from readers may contain patient values or local paths.
        parser.error(
            "Review stopped. Check linkage, schemas, releases, index files and the new *.restricted.html destination."
        )


if __name__ == "__main__":
    main()
