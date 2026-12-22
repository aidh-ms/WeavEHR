"""Generate an offline, restricted review of numeric WeavEHR concepts, or a wholly synthetic example."""

import argparse
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
MIN_CELL_SIZE = 20
MIN_COHORT = 200
BAND = 5

# Fixed display breaks in the harmonised unit, independent of observed values. Tails are open.
BINS: dict[str, tuple[float, ...]] = {
    "heart_rate//bpm": (60, 75, 90, 105, 120),
    "mean_arterial_pressure//mmHg": (60, 70, 80, 90, 100),
    "systolic_blood_pressure//mmHg": (90, 110, 130, 150),
    "diastolic_blood_pressure//mmHg": (50, 60, 70, 80),
    "temperature//C": (36, 36.5, 37, 37.5, 38),
    "respiratory_rate//insp/min": (12, 16, 20, 24, 28),
    "oxygen_saturation//%": (90, 94, 96, 98, 100),
    "endtidal_CO2//mmHg": (25, 30, 35, 40, 45),
    "O2_partial_pressure//mmHg": (60, 80, 100, 150, 200),
    "CO2_partial_pressure//mmHg": (30, 35, 40, 45, 50),
    "calcium_ionized//mmol/L": (1, 1.1, 1.15, 1.2, 1.3),
    "lactate//mmol/L": (1, 1.5, 2, 3, 5),
    "creatinine//mg/dL": (0.6, 0.8, 1, 1.5, 2, 3),
    "creatine_kinase_MB//ng/mL": (2, 5, 10, 20, 50),
    "bilirubin_direct//mg/dL": (0.2, 0.4, 0.8, 1.6, 3.2),
    "glucose//mg/dL": (90, 110, 140, 180, 240),
    "sodium//mEq/L": (134, 137, 140, 143, 146),
    "potassium//mEq/L": (3.5, 4, 4.5, 5, 5.5),
    "hematocrit//%": (25, 30, 35, 40, 45),
    "Hemoglobin_A1C//%": (5, 6, 7, 8, 9),
    "hemoglobin//g/dL": (8, 10, 12, 14),
    "platelet_count//K/uL": (100, 150, 200, 250, 300),
    "white_blood_cell_count//K/uL": (5, 8, 11, 15, 20),
}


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


def summarise(stays: pl.DataFrame, events: pl.LazyFrame, code: str) -> Profile | None:
    """Use the first finite, unflagged result per index stay in [start, end). Break ties by the smaller value."""
    validate_stays(stays)
    if stays.height < MIN_COHORT:
        return None
    schema = events.collect_schema()
    if schema["time"] != pl.Datetime("us") or not schema["numeric_value"].is_numeric():
        raise ValueError("Unexpected event schema")
    flag = pl.col("out_of_range") if "out_of_range" in schema else pl.lit(None, dtype=pl.Boolean)
    if schema.get("out_of_range", pl.Boolean) != pl.Boolean:
        raise ValueError("Expected a Boolean limit flag")
    value = pl.col("numeric_value")
    valid = value.is_finite() & ~pl.col("flag").fill_null(False)
    observed = (
        events.select("subject_id", "time", "numeric_value", "code", flag.alias("flag"))
        .join(stays.lazy().select("subject_id", "start", "end"), on="subject_id")
        .filter(pl.col("time").is_between("start", "end", closed="left"))
        .group_by("subject_id")
        .agg(
            pl.col("code").ne(code).fill_null(True).any().alias("mismatch"),
            pl.when(valid).then(value).sort_by("time", "numeric_value").drop_nulls().first().alias("first"),
            valid.sum().alias("n"),
            pl.col("flag").any().alias("flagged"),
            pl.col("flag").is_not_null().all().alias("checked"),
        )
        .collect(engine="streaming")
    )
    if observed["mismatch"].any():
        raise ValueError("Unexpected code or unit")
    measured = observed.filter(pl.col("n") > 0)
    coverage = band(measured.height, stays.height)
    if coverage is None:
        return None

    # Suppress the whole histogram, including empty bins, so the remaining bars cannot give a residual.
    cuts = BINS[code]
    indices = measured.select(
        pl.sum_horizontal([(pl.col("first") >= edge).cast(pl.UInt8) for edge in cuts])
    ).to_series()
    counts = [int((indices == i).sum()) for i in range(len(cuts) + 1)]
    bars = [band(count, measured.height) for count in counts]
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


def synthetic() -> dict[str, dict[str, Profile | None]]:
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
            result[code][label] = summarise(stays, events.lazy(), code)
    return result


def read_source(release: str, project: Path, cohort: Path) -> dict[str, Profile | None]:
    """Read only allowlisted version 1.0.0 concepts from a completed default Concept step."""
    dataset, version = release.split("/")
    if dataset not in {"aumc", "eicu-crd", "hirid", "mimic-iii", "mimic-iv", "nwicu", "sic"} or not version:
        raise ValueError("Unsupported source")
    if not all(part.isascii() and part.isdecimal() for part in version.split(".")):
        raise ValueError("Invalid release")
    if not (ROOT / "configs/datasets" / dataset / version).is_dir():
        raise ValueError("Unknown version")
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
    profiles = {}
    for code in BINS:
        name = code.split("//")[0]
        relative = Path(name) / "1.0.0" / f"{release}.parquet" if step == legacy else Path(name) / "1.0.0.parquet"
        path = step / "data" / relative
        if path.is_file():
            profiles[code] = summarise(stays, pl.scan_parquet(path, glob=False), code)
    if not profiles:
        raise ValueError("No matching concepts")
    return profiles


def interval(lower: int | None) -> str:
    """Format a band without embedding underlying counts, even in attributes."""
    if lower is None:
        return "Withheld"
    return f"{lower}–{lower + BAND}%"


def render(profiles: dict[str, dict[str, Profile | None]]) -> str:
    """Render only source labels, fixed breaks and protected bands."""
    parts = ['<div class="weave-profiles">']
    for index, (code, sources) in enumerate(profiles.items()):
        name, unit = code.split("//")
        cuts = BINS[code]
        bins = [f"&lt;{cuts[0]}", *(f"{lo}–{hi}" for lo, hi in zip(cuts, cuts[1:])), f"≥{cuts[-1]}"]
        title = name.replace("_", " ").capitalize()
        parts.append(
            f"<details {'open' if index == 0 else ''}><summary>{escape(title)} · {escape(unit)}</summary>"
            '<div class="weave-scroll"><table class="weave-metrics"><thead><tr><th>Source</th><th>Coverage</th>'
            "<th>Repeated</th><th>Flagged</th></tr></thead><tbody>"
        )
        for source, profile in sources.items():
            parts.append(f'<tr><th scope="row">{escape(source)}</th>')
            if profile is None:
                parts.append('<td colspan="3">Withheld</td>')
            else:
                for value in (profile.coverage, profile.repeated, profile.flagged):
                    parts.append(f"<td>{interval(value)}</td>")
            parts.append("</tr>")
        parts.append('</tbody></table><table class="weave-bins"><thead><tr>')
        parts.append(f'<th scope="col">First value ({escape(unit)})</th>')
        parts.extend(f'<th scope="col">{escape(label)}</th>' for label in sources)
        parts.append("</tr></thead><tbody>")
        for i, label in enumerate(bins):
            parts.append(f'<tr><th scope="row">{label}</th>')
            for profile in sources.values():
                if profile is None or profile.histogram is None:
                    if i == 0:
                        parts.append(f'<td rowspan="{len(bins)}">Withheld</td>')
                else:
                    lower = profile.histogram[i]
                    parts.append(
                        f'<td><div class="weave-bar"><span style="width:{lower}%" aria-hidden="true"></span>'
                        f"{interval(lower)}</div></td>"
                    )
            parts.append("</tr>")
        parts.append("</tbody></table></div></details>")
    parts.append("</div>")
    return "".join(parts)


def write_review(sources: list[list[str]], output: Path) -> None:
    """Keep empirical output outside checkouts. Never update an earlier snapshot in place."""
    if "CI" in os.environ or "GITHUB_ACTIONS" in os.environ:
        raise ValueError("Offline use only")
    output = output.parent.resolve(strict=True) / output.name
    if (
        not output.name.endswith(".restricted.html")
        or output.is_relative_to(ROOT)
        or any((p / ".git").exists() for p in output.parents)
    ):
        raise ValueError("Use a private directory outside the repository")
    profiles: dict[str, dict[str, Profile | None]] = {}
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
    report = (
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        "<title>Restricted concept review</title><style>body{font:16px/1.5 system-ui;max-width:65rem;margin:2rem auto;"
        f"padding:0 1rem}}{css}</style><main><h1>Restricted concept review</h1>"
        "<p><strong>Keep inside the approved environment. Do not publish or commit.</strong></p>"
        f"{hirid_note}"
        "<p>One index ICU stay per patient key. Coverage is the share with a usable result. Repeated is the share of "
        "measured stays with multiple results. Flagged is the share of assessed stays with a limit violation. "
        "First values are grouped among measured stays. Bands include the lower edge and exclude the upper edge. "
        "Bar length shows the lower edge. Missing files are omitted.</p>"
        f"{render(profiles)}</main></html>"
    )
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
        file.write(report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, exit_on_error=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="Print synthetic HTML for the documentation")
    mode.add_argument("--source", nargs=3, action="append", metavar=("DATASET/VERSION", "PROJECT", "INDEX_STAYS"))
    parser.add_argument(
        "--verified-person-keys", action="store_true", help="Confirm person linkage for all sources except HiRID"
    )
    parser.add_argument("--output", type=Path, help="New *.restricted.html file outside any checkout")
    try:
        args = parser.parse_args()
    except argparse.ArgumentError:
        parser.error("Invalid arguments. See --help for the supported options.")
    if args.demo:
        if args.output or args.verified_person_keys:
            parser.error("The demo takes no additional options")
        print(render(synthetic()))
        return
    if not args.output:
        parser.error("Local review requires --output")
    if not args.verified_person_keys and any(not release.startswith("hirid/") for release, _, _ in args.source):
        parser.error("Sources other than HiRID require --verified-person-keys")
    try:
        write_review(args.source, args.output)
    except (OSError, ValueError, TypeError, KeyError, pl.exceptions.PolarsError):
        # Exceptions from readers may contain patient values or local paths.
        parser.error("Review stopped. Check linkage, schemas, releases and the new *.restricted.html destination.")


if __name__ == "__main__":
    main()
