"""Synthetic disclosure and integration checks for the catalogue and offline reviewer."""

import os
import runpy
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import combinations, pairwise
from pathlib import Path

import polars as pl
import pytest
import yaml

from tests.datasets.support import run_concepts
from tests.steps.conftest import clean_registries as clean_registries
from weavehr.config.inheritance import resolve_effective_configs
from weavehr.steps.concept.config.concept import ConceptConfig

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/concept_distributions.py"
review = runpy.run_path(str(SCRIPT))
summarise = review["summarise"]
write_review = review["write_review"]
CODE = "heart_rate//bpm"
HEART_RATE = review["Distribution"](CODE, "1.0.0", (CODE,), "value", tuple(review["BINS"][CODE]))
START = datetime(2001, 1, 1)
N_SUBJECTS = 300


def events(n: int = 240) -> pl.DataFrame:
    return pl.DataFrame({"subject_id": range(n)}, schema={"subject_id": pl.Int64}).with_columns(
        time=pl.lit(START),
        code=pl.lit(CODE),
        numeric_value=45.0 + (pl.col("subject_id") % 6) * 15,
        text_value=pl.lit("PRIVATE_RECORD"),
    )


def test_codes_units_and_fixed_breaks_match_shipped_definitions() -> None:
    definitions = [yaml.safe_load(p.read_text()) for p in (ROOT / "configs/concepts").rglob("*.yml")]
    expected = {d["name"] + ("//" + d["unit"] if d.get("unit") else "") for d in definitions}
    for code, cuts in review["BINS"].items():
        assert code in expected
        assert list(cuts) == sorted(set(cuts))


@pytest.mark.parametrize("n", [0, 1, 9, 291, 299, 300])
def test_rare_and_complementary_coverage_produce_the_same_output(n: int) -> None:
    assert summarise(N_SUBJECTS, events(n).lazy(), HEART_RATE) is None


def test_threshold_boundaries_and_small_cohort() -> None:
    assert summarise(199, events(100).lazy(), HEART_RATE) is None
    assert summarise(200, events(10).lazy(), HEART_RATE).coverage == 5
    assert summarise(200, events(190).lazy(), HEART_RATE).coverage == 95


def test_each_subject_votes_once_even_with_many_records_and_time_ties() -> None:
    original = events()
    extra = events(1).with_columns(numeric_value=pl.lit(987654.0))
    repeated = pl.concat([extra] * 100 + [original])
    profile = summarise(N_SUBJECTS, repeated.lazy(), HEART_RATE)
    assert profile == summarise(N_SUBJECTS, original.lazy(), HEART_RATE)
    assert profile.histogram == (15, 15, 15, 15, 15, 15)
    assert profile.repeated is profile.flagged is None


def test_order_nulls_and_limits_across_the_full_record() -> None:
    base = events().with_columns(out_of_range=pl.lit(False))
    flagged = base.head(30).with_columns(out_of_range=pl.lit(True), numeric_value=pl.lit(None, dtype=pl.Float64))
    late = base.head(60).with_columns(time=pl.lit(START + timedelta(days=730)), numeric_value=pl.lit(1.0))
    invalid = [base.with_columns(numeric_value=pl.lit(x, dtype=pl.Float64)) for x in (None, float("inf"), float("nan"))]
    data = pl.concat([flagged, late, *invalid, base])
    profile = summarise(N_SUBJECTS, data.lazy(), HEART_RATE)
    # Each bin has ten repeats, only five of them flagged.
    assert (profile.coverage, profile.repeated, profile.flagged) == (80, 25, None)
    assert profile.histogram == (15,) * 6
    assert summarise(N_SUBJECTS, base.with_columns(out_of_range=pl.lit(True)).lazy(), HEART_RATE) is None


def test_rare_tail_and_protective_bin_share_a_marker_without_hidden_values() -> None:
    sparse = events().with_columns(
        pl.when(pl.col("subject_id") == 0)
        .then(987654.0)
        .otherwise(pl.col("numeric_value").clip(upper_bound=110))
        .alias("numeric_value")
    )
    profile = summarise(N_SUBJECTS, sparse.lazy(), HEART_RATE)
    assert profile.histogram == (15, 15, 15, 15, None, None)
    html = review["render"]({CODE: {"Example": review["Entry"](HEART_RATE, profile)}})
    assert html.count('<td><span aria-label="Withheld">*</span></td>') == 2
    assert html.count('class="weave-bar"') == html.count("width:") == 4
    assert all(t not in html for t in ("PRIVATE_RECORD", "987654", "240", "2001-01-01"))


def test_partial_histograms_preserve_the_denominator_and_protect_empty_bins() -> None:
    bands = review["histogram_bands"]
    assert bands([10, 10]) == (50, 50)
    assert bands([9, 91]) is None
    assert bands([0, 10, 10, 40, 40]) == (None, None, None, 40, 40)
    assert bands([9, 9, 10, 31, 41]) == (None, None, None, 30, 40)
    for n in range(10):
        assert bands([n, 40 - n, 40, 40, 40, 40]) == (None, None, 20, 20, 20, 20)
        assert bands([40, 40, 40, 40, 40 - n, n]) == (20, 20, 20, 20, None, None)


def test_known_total_and_even_exact_visible_counts_leave_every_small_count_possible() -> None:
    # Enumerate four-bin histograms of 40 subjects, granting more information than the HTML provides.
    possible = defaultdict(set)
    for cuts in combinations(range(1, 44), 3):
        counts = [b - a - 1 for a, b in pairwise((0, *cuts, 44))]
        bars = review["histogram_bands"](counts) or (None,) * 4
        visible = tuple(count if bar is not None else None for count, bar in zip(counts, bars))
        for i, count in enumerate(counts):
            if count < 10:
                assert visible[i] is None
                possible[visible, i].add(count)
    assert any(None in visible and visible != (None,) * 4 for visible, _ in possible)
    assert all(values == set(range(10)) for values in possible.values())


def test_companion_rates_cannot_distinguish_an_empty_bin_from_a_small_one() -> None:
    profiles = []
    for n in (0, 1, 9):
        base = events().with_columns(
            numeric_value=pl.when((pl.col("subject_id") % 6 == 0) & (pl.col("subject_id") < n * 6))
            .then(45.0)
            .otherwise(pl.col("numeric_value").clip(lower_bound=60)),
            out_of_range=pl.lit(False),
        )
        extra = base.head(120).with_columns(out_of_range=pl.lit(True))
        profiles.append(summarise(N_SUBJECTS, pl.concat([base, base.head(120), extra]).lazy(), HEART_RATE))
    assert profiles[0] == profiles[1] == profiles[2]
    assert profiles[0].repeated == profiles[0].flagged == 50


def test_event_count_repeat_rate_cannot_reveal_the_protective_single_event_bin() -> None:
    spec = review["Distribution"]("marker", "1.0.0", ("marker",), "count", (2, 3, 5))
    base = events().with_columns(code=pl.lit("marker"))
    rows = pl.concat([base, base.head(150), base.head(150), base.head(90), base.head(90)])
    profile = summarise(N_SUBJECTS, rows.lazy(), spec)
    assert profile.histogram == (None, None, 25, 35)
    assert profile.repeated is None


def test_first_measurement_uses_the_full_record_and_keeps_undated_subjects() -> None:
    base = events()
    # Half of the subjects have only an undated value. Dated observations win over undated ones.
    undated = base.with_columns(time=pl.lit(None, dtype=pl.Datetime("us")))
    old = base.head(120).with_columns(time=pl.lit(START - timedelta(days=365)))
    extra = undated.head(120).with_columns(numeric_value=pl.lit(0.0))
    later = base.head(120).with_columns(time=pl.lit(START + timedelta(days=730)), numeric_value=pl.lit(123.0))
    data = pl.concat([extra, later, undated.tail(120), old])
    profile = summarise(N_SUBJECTS, data.lazy(), HEART_RATE)
    assert profile.coverage == 80 and profile.histogram == (15,) * 6 and profile.repeated == 50


def test_subject_count_uses_distinct_ids_across_files_including_invalid_values() -> None:
    count = review["subject_count"]
    more = events(120).with_columns(
        subject_id=pl.col("subject_id").cast(pl.Int32) + 180, numeric_value=pl.lit(None, dtype=pl.Float64)
    )
    assert count([events().lazy(), events().lazy(), more.lazy()]) == N_SUBJECTS
    assert count([events(0).lazy()]) == count([]) == 0
    duplicates = pl.concat([events(199)] * 4).lazy()
    assert summarise(count([duplicates]), duplicates, HEART_RATE) is None


@pytest.mark.parametrize("bad", [pl.lit(None, dtype=pl.Int64), pl.lit("PRIVATE"), pl.lit(1.5)])
def test_missing_or_invalid_subject_ids_fail_closed(bad: pl.Expr) -> None:
    with pytest.raises(ValueError):
        review["subject_count"]([events().lazy(), events().with_columns(subject_id=bad).lazy()])


def test_wrong_unit_is_rejected() -> None:
    with pytest.raises(ValueError):
        summarise(N_SUBJECTS, events().with_columns(code=pl.lit("heart_rate//wrong")).lazy(), HEART_RATE)


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


def project(tmp_path: Path, legacy: bool = False, release: str = "mimic-iv/3.1", n: int = N_SUBJECTS) -> list[str]:
    data = tmp_path / "PRIVATE_PROJECT"
    base = data / "datasets" / ("concept" if legacy else f"{release}/concept")
    suffix = f"1.0.0/{release}.parquet" if legacy else "1.0.0.parquet"
    # The second concept supplies subjects without a usable heart rate.
    for name, rows in [
        ("heart_rate", events()),
        (
            "systolic_blood_pressure",
            events(n).with_columns(
                code=pl.lit("systolic_blood_pressure//mmHg"), numeric_value=pl.lit(None, dtype=pl.Float64)
            ),
        ),
    ]:
        path = base / "data" / name / suffix
        path.parent.mkdir(parents=True, exist_ok=True)
        rows.write_parquet(path)
    (base / ".complete").touch()
    return [release, str(data)]


def test_aumc_mchc_in_g_dl_uses_the_configured_breaks(tmp_path: Path) -> None:
    release, root = project(tmp_path, release="aumc/1.5.0")
    name = "mean_corpuscular_hemoglobin_concentration"
    code = f"{name}//g/dL"
    path = Path(root) / "datasets" / release / "concept/data" / name / "1.0.0.parquet"
    path.parent.mkdir()
    events().with_columns(
        code=pl.lit(code),
        numeric_value=pl.Series([29.0, 31.0, 32.5, 33.5, 35.0, 37.0] * 40),
    ).write_parquet(path)
    entry = review["read_source"](release, Path(root))[code]
    assert entry.spec.cuts == (30, 32, 33, 34, 36)
    assert entry.profile.histogram == (15,) * 6


def test_creatinine_aki_report_keeps_later_rises_even_after_recovery(tmp_path: Path, offline: None) -> None:
    # Each trajectory starts and ends at the same creatinine. Only the middle measurement distinguishes stages.
    rows = [
        {
            "subject_id": subject,
            "time": START + timedelta(hours=hour),
            "code": "MEASUREMENT//3020564//synthetic",
            "numeric_value": value,
        }
        for subject in range(240)
        for hour, value in [(0, 100.0), (24, [100.0, 160.0, 240.0, 330.0][subject % 4]), (36, 100.0)]
    ]
    rows.extend(
        {"subject_id": i, "time": START, "code": "MEASUREMENT//3027018//synthetic", "numeric_value": 80.0}
        for i in range(240, N_SUBJECTS)
    )
    outputs = run_concepts(
        tmp_path,
        dataset="aumc",
        version="1.5.0",
        concepts=["creatinine", "heart_rate", "aki_creatinine"],
        sources={"measurement/MEASUREMENT": rows},
    )
    assert outputs["aki_creatinine"].filter(pl.col("time") == START)["numeric_value"].to_list() == [0.0] * 240
    sources = review["discover_sources"](tmp_path / "run_concepts/project")
    output = tmp_path / "aki.restricted.html"
    write_review(sources, output)
    panel = output.read_text().split("<summary>AKI by creatinine</summary>")[1].split("</details>")[0]
    assert "Highest recorded AKI stage per subject" in panel and "No limits" in panel
    assert panel.count("25–30%") == 4 and "80–85%" in panel
    assert all(f'<th scope="row">{stage}</th>' in panel for stage in range(4))


@pytest.mark.parametrize("name", ["aki", "aki_creatinine", "aki_urine_output"])
def test_aki_peak_uses_each_subject_once_and_checks_the_stage_domain(name: str) -> None:
    spec = next(s for s in review["mapped_concepts"]("mimic-iv/3.1") if s.code == f"{name}//points")
    base = events().with_columns(code=pl.lit(spec.code), numeric_value=0.0, out_of_range=False)
    peak = base.with_columns(
        time=pl.lit(START + timedelta(days=2)), numeric_value=(pl.col("subject_id") % 4).cast(pl.Float64)
    )
    flagged = base.with_columns(numeric_value=3.0, out_of_range=True)
    invalid = base.with_columns(numeric_value=float("inf"))
    rows = pl.concat([flagged, invalid, peak, peak.head(60), base])
    profile = summarise(N_SUBJECTS, rows.lazy(), spec)
    assert profile.histogram == (25, 25, 25, 25)
    with pytest.raises(ValueError, match="integer stages"):
        summarise(N_SUBJECTS, pl.concat([base.with_columns(numeric_value=1.5), peak]).lazy(), spec)


@pytest.mark.parametrize("legacy", [True, False])
def test_offline_review_cli_is_local_exclusive_and_contains_only_bands(
    tmp_path: Path, offline: None, legacy: bool
) -> None:
    source = project(tmp_path, legacy)
    output = tmp_path / "review.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--source", *source, "--output", str(output)]
    result = subprocess.run(cmd, capture_output=True, check=True)
    assert not result.stdout and not result.stderr
    html = output.read_text()
    assert "Restricted concept review" in html and "80–85%" in html
    assert "HiRID" not in html
    assert all(s not in html for s in ("PRIVATE", "text_value", "2001-01", "subject_id", "<script", "http:"))
    if os.name == "posix":
        assert output.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        write_review([source], output)


@pytest.mark.parametrize("legacy", [True, False])
def test_hirid_counts_each_patientid_once_without_a_person_key(tmp_path: Path, offline: None, legacy: bool) -> None:
    source = project(tmp_path, legacy, "hirid/1.1.1")
    output = tmp_path / "hirid.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--source", *source, "--output", str(output)]
    result = subprocess.run(cmd, capture_output=True, check=True)
    assert not result.stdout and not result.stderr
    html = output.read_text()
    assert "hirid/1.1.1" in html and "80–85%" in html and html.count("15–20%") == 6
    assert "One person may have multiple IDs" in html
    assert "PRIVATE" not in html

    project(tmp_path, legacy, "hirid/1.1.1", n=249)  # Only nine IDs without a measurement.
    entries = review["read_source"](source[0], Path(source[1]))
    assert entries[CODE].profile is None and not entries[CODE].missing


def test_same_subject_id_in_different_sources_is_counted_independently(tmp_path: Path, offline: None) -> None:
    hirid = project(tmp_path, release="hirid/1.1.1", n=400)
    mimic = project(tmp_path)
    output = tmp_path / "mixed.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--source", *hirid, "--source", *mimic, "--output", str(output)]
    subprocess.run(cmd, capture_output=True, check=True)
    html = output.read_text()
    assert "hirid/1.1.1" in html and "mimic-iv/3.1" in html
    assert "80–85%" in html and "60–65%" in html


def test_rejects_repeated_releases_and_incomplete_steps(tmp_path: Path, offline: None) -> None:
    source = project(tmp_path)
    output = tmp_path / "review.restricted.html"
    for release in ("mimic-iv/3.1", "mimic-iv/2.2", "hirid/1.1.1", "site/1"):
        with pytest.raises(ValueError):
            write_review([source, [release, source[1]]], output)
    assert not output.exists()


def test_no_local_output_in_ci_or_in_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offline: None) -> None:
    output = tmp_path / "report.restricted.html"
    source = project(tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(ValueError, match="Offline"):
        write_review([source], output)
    monkeypatch.delenv("GITHUB_ACTIONS")
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="private directory"):
        write_review([source], output)
    assert not output.exists()


def test_cli_does_not_log_private_paths_on_failure(tmp_path: Path, offline: None) -> None:
    cmd = [
        sys.executable,
        str(SCRIPT),
        "--source",
        "mimic-iv/3.1",
        "PRIVATE_A",
        "--output",
        str(tmp_path / "PRIVATE.restricted.html"),
    ]
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode != 0
    assert b"No completed Concept step for mimic-iv/3.1" in result.stderr
    assert not result.stdout and b"PRIVATE" not in result.stderr and b"Traceback" not in result.stderr
    cmd[3] = "PRIVATE_RELEASE"
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode != 0 and b"Unsupported --source release" in result.stderr
    assert b"PRIVATE" not in result.stderr and b"Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("destination", "diagnostic"),
    [
        ("missing/icu.restricted.html", "directory does not exist"),
        ("checkout/icu.restricted.html", "inside a Git checkout"),
        ("icu.html", "ending in .restricted.html"),
        ("existing.restricted.html", "main report already exists"),
        ("icu.restricted.html", "separate MIMIC-III report already exists"),
    ],
)
def test_cli_checks_destinations_before_reading_concepts(
    tmp_path: Path, offline: None, destination: str, diagnostic: str
) -> None:
    release, root = project(tmp_path)
    project(tmp_path, release="mimic-iii/1.4")
    (Path(root) / "datasets" / release / "concept/data/heart_rate/1.0.0.parquet").write_bytes(b"PRIVATE_BAD_FILE")
    folder = tmp_path / "PRIVATE_OUTPUT"
    (folder / "checkout").mkdir(parents=True)
    (folder / "checkout/.git").touch()
    existing = [folder / "existing.restricted.html", folder / "icu.mimic-iii.restricted.html"]
    for path in existing:
        path.write_text("untouched")
    cmd = [sys.executable, str(SCRIPT), "--project", root, "--output", str(folder / destination)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 2 and diagnostic in result.stderr
    assert not result.stdout and "PRIVATE" not in result.stderr and "Traceback" not in result.stderr
    assert set(folder.rglob("*.html")) == set(existing)
    assert all(path.read_text() == "untouched" for path in existing)


def test_unwritable_destination_fails_before_reading_sources(
    tmp_path: Path, offline: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "access", lambda *_args: False)
    output = tmp_path / "PRIVATE.restricted.html"
    with pytest.raises(ValueError, match="directory is not writable"):
        write_review([["PRIVATE", "PRIVATE"]], output)
    assert not output.exists()


def test_demo_is_deterministic_and_does_not_open_a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    command = [sys.executable, str(SCRIPT), "--demo"]
    out = subprocess.check_output(command, cwd=tmp_path)
    assert out == subprocess.check_output(command, cwd=tmp_path)
    assert b"Example A" in out and b"Example B" in out and b"Withheld" in out
    assert out.count(b'<span aria-label="Withheld">*</span>') == 2
    assert b"mimic" not in out and b"PRIVATE" not in out
    assert subprocess.run([*command, "--source", *project(tmp_path)], capture_output=True).returncode != 0


def test_joint_support_hides_optional_rates_without_suppressing_a_safe_histogram() -> None:
    base = events().with_columns(out_of_range=pl.lit(False))
    # Forty subjects have a repeat, but only one does in the second bin.
    rare = pl.concat([base.filter(pl.col("subject_id") % 6 == 0).head(39), base.slice(1, 1)])
    common = base.head(120)
    assert summarise(N_SUBJECTS, pl.concat([base, rare]).lazy(), HEART_RATE).repeated is None
    safe = summarise(N_SUBJECTS, pl.concat([base, common]).lazy(), HEART_RATE)
    assert safe.repeated == 50 and safe.histogram == (15,) * 6
    flagged = common.with_columns(out_of_range=pl.lit(True))
    assert summarise(N_SUBJECTS, pl.concat([base, flagged]).lazy(), HEART_RATE).flagged == 50
    # A single additional subject with only invalid results must not change a visible percentage.
    one = flagged.head(1).with_columns(subject_id=pl.lit(245, dtype=pl.Int64))
    assert summarise(N_SUBJECTS, pl.concat([base, flagged, one]).lazy(), HEART_RATE).flagged is None


def test_restricted_filename_and_symlinked_checkout(tmp_path: Path, offline: None) -> None:
    source = project(tmp_path)
    with pytest.raises(ValueError):
        write_review([source], tmp_path / "accidental.html")
    if os.name == "posix":
        private = tmp_path / "checkout"
        private.mkdir()
        (private / ".git").touch()
        link = tmp_path / "link"
        link.symlink_to(private, target_is_directory=True)
        with pytest.raises(ValueError):
            write_review([source], link / "review.restricted.html")
        assert not (private / "review.restricted.html").exists()


def test_cli_parse_error_redacts_unknown_arguments() -> None:
    result = subprocess.run([sys.executable, str(SCRIPT), "--demo", "PRIVATE_ARGUMENT"], capture_output=True)
    assert result.returncode != 0 and not result.stdout
    assert b"PRIVATE_ARGUMENT" not in result.stderr and b"Traceback" not in result.stderr


def test_all_effective_mappings_have_a_distribution() -> None:
    for dataset in review["ICU"]:
        for folder in (ROOT / "configs/datasets" / dataset).iterdir():
            if not folder.is_dir():
                continue
            configs = resolve_effective_configs(folder / "mappings")
            expected = {
                name
                for name, config in configs.items()
                if any(
                    doc["type"] != "simple" or doc["mappings"]
                    for doc in (config if isinstance(config, list) else [config])
                )
            }
            specs = review["mapped_concepts"](f"{dataset}/{folder.name}")
            assert {spec.code.partition("//")[0] for spec in specs} == expected
            assert len(specs) == len(expected)
            for spec in specs:
                assert spec.codes and len(spec.labels) > 1
                assert len(set(spec.labels)) == len(spec.labels)


def test_discovery_ignores_empty_rules_and_does_not_depend_on_a_bin_preset() -> None:
    concept = ConceptConfig.model_validate(
        {
            "name": "new_sensor",
            "version": "2.0.0",
            "unit": "Hz",
            "limits": {"min": 0, "max": 50},
            "dataset_concepts": [
                {"name": "new_sensor", "dataset": "hirid", "version": "1.1.1", "type": "simple", "mappings": []},
                {
                    "name": "new_sensor",
                    "dataset": "sic",
                    "version": "1.0.8",
                    "type": "simple",
                    "mappings": [
                        {
                            "pattern": {"table": "chart", "event": "CHART", "code": "^sensor$"},
                            "columns": {"numeric_value": "col(numeric_value)"},
                        }
                    ],
                },
            ],
        }
    )
    define = review["distribution"]
    assert define(concept, "hirid", "1.1.1") is None
    assert define(concept, "sic", "1.0.7") is None
    spec = define(concept, "sic", "1.0.8")
    assert spec.kind == "value" and spec.cuts == (10, 20, 30, 40) and spec.version == "2.0.0"


def test_unitless_values_levels_and_sensitive_attributes() -> None:
    specs = {s.code: s for s in review["mapped_concepts"]("mimic-iv/3.1")}
    assert specs["pH_of_blood"].kind == specs["sofa//points"].kind == "value"
    assert specs["patient_race"].kind == specs["patient_sex"].kind == "count"
    assert specs["sepsis3"].kind == specs["patient_admission_type"].kind == "count"
    binary = specs["gcs_unable"]
    rows = events().with_columns(code=pl.lit(binary.code), numeric_value=pl.col("subject_id") % 2)
    assert summarise(N_SUBJECTS, rows.lazy(), binary).histogram == (50, 50)
    abx = specs["antibiotics"]
    assert abx.labels == ("order", "administration")
    orders = events().drop("numeric_value").with_columns(code=pl.lit(abx.codes[0]))
    administrations = orders.with_columns(code=pl.lit(abx.codes[1]))
    rows = pl.concat([administrations, orders.head(120)])
    profile = summarise(N_SUBJECTS, rows.lazy(), abx)
    assert profile.histogram == (50, 50)
    html = review["render"]({abx.code: {"Example": review["Entry"](abx, profile)}})
    assert "First category" in html and ">administration<" in html and "PRIVATE" not in html
    sparse = pl.concat([administrations, orders.head(9)])
    assert summarise(N_SUBJECTS, sparse.lazy(), abx).histogram is None
    with pytest.raises(ValueError, match="Unexpected code"):
        summarise(N_SUBJECTS, rows.with_columns(code=pl.lit("antibiotics//PRIVATE")).lazy(), abx)


def test_notes_use_event_counts_only_and_never_serialize_source_strings() -> None:
    spec = next(s for s in review["mapped_concepts"]("mimic-iii/1.4") if s.code == "discharge_note")
    base = events().drop("numeric_value").with_columns(code=pl.lit(spec.code))
    data = pl.concat([base, base.head(180), base.head(120), base.head(60), base.head(60)])
    profile = summarise(N_SUBJECTS, data.lazy(), spec)
    assert profile.coverage == 80 and profile.histogram == (25, 25, 25, 25)
    assert profile == summarise(N_SUBJECTS, data.drop("text_value").lazy(), spec)
    html = review["render"]({spec.code: {"Example": review["Entry"](spec, profile)}})
    assert "Events per subject" in html and "PRIVATE" not in html and "text_value" not in html
    assert summarise(N_SUBJECTS, base.lazy(), spec).histogram is None


@pytest.mark.parametrize("legacy", [False, True])
def test_project_mode_selects_latest_completed_releases_and_separates_mimic(
    tmp_path: Path, legacy: bool, offline: None
) -> None:
    releases = ["mimic-iv/2.2", "mimic-iv/3.1", "mimic-iii/1.4", "hirid/1.1.1"]
    for release in releases:
        _, root = project(tmp_path, legacy, release)
    sources = review["discover_sources"](Path(root))
    assert {s[0] for s in sources} == set(releases[1:])
    output = tmp_path / "all.restricted.html"
    other = tmp_path / "all.mimic-iii.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--project", root, "--output", str(output)]
    result = subprocess.run(cmd, capture_output=True, check=True)
    assert not result.stdout and not result.stderr
    html = output.read_text()
    assert "mimic-iv/3.1" in html and "hirid/1.1.1" in html and "mimic-iv/2.2" not in html
    assert "Missing output" in html and "Not mapped" in html and "Withheld" in html
    assert "mimic-iii" not in html and "mimic-iii/1.4" in other.read_text() and "mimic-iv" not in other.read_text()
    output.unlink()
    with pytest.raises(FileExistsError):
        write_review(sources, output)
    assert not output.exists()


def test_only_configured_versions_contribute_to_coverage(tmp_path: Path, offline: None) -> None:
    release, root = project(tmp_path)
    data = Path(root) / "datasets" / release / "concept" / "data"
    events(600).write_parquet(data / "heart_rate" / "0.9.0.parquet")
    (data / "unmapped").mkdir()
    events(600).write_parquet(data / "unmapped" / "1.0.0.parquet")
    entries = review["read_source"](release, Path(root))
    assert entries[CODE].profile.coverage == 80
    assert not entries["systolic_blood_pressure//mmHg"].missing
    assert entries["systolic_blood_pressure//mmHg"].profile is None
    assert entries["creatinine//mg/dL"].missing


@pytest.mark.parametrize(
    ("problem", "diagnostic"),
    [
        ("null", "null subject_id"),
        ("missing", "integer subject_id"),
        ("corrupt", "Cannot read the Concept Parquet output"),
        ("unit", "heart_rate. Unexpected code, unit or level"),
        ("schema", "heart_rate. The numeric_value column"),
    ],
)
def test_cli_names_failed_check_without_private_details(
    tmp_path: Path, offline: None, problem: str, diagnostic: str
) -> None:
    release, root = project(tmp_path)
    path = Path(root) / "datasets" / release / "concept/data/heart_rate/1.0.0.parquet"
    if problem == "null":
        events().with_columns(subject_id=pl.lit(None, dtype=pl.Int64)).write_parquet(path)
    elif problem == "missing":
        events().rename({"subject_id": "PRIVATE_ID"}).write_parquet(path)
    elif problem == "corrupt":
        path.write_bytes(b"PRIVATE_BAD_FILE")
    elif problem == "unit":
        events().with_columns(code=pl.lit("PRIVATE_CODE")).write_parquet(path)
    else:
        events().rename({"numeric_value": "PRIVATE_VALUE"}).write_parquet(path)
    output = tmp_path / "PRIVATE.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--project", root, "--output", str(output)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 2 and not output.exists()
    assert release in result.stderr and diagnostic in result.stderr
    assert not result.stdout and "PRIVATE" not in result.stderr and "Traceback" not in result.stderr
