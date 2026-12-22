"""Synthetic disclosure and integration checks for the catalogue and offline reviewer."""

import os
import runpy
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
import yaml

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
END = START + timedelta(days=1)


def stays(n: int = 300) -> pl.DataFrame:
    return pl.DataFrame({"person_id": range(1000, 1000 + n), "subject_id": range(n)}).with_columns(
        dataset=pl.lit("mimic-iv"), version=pl.lit("3.1"), start=pl.lit(START), end=pl.lit(END)
    )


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


@pytest.mark.parametrize("n", [0, 1, 19, 281, 299, 300])
def test_rare_and_complementary_coverage_produce_the_same_output(n: int) -> None:
    assert summarise(stays(), events(n).lazy(), HEART_RATE) is None


def test_threshold_boundaries_and_small_cohort() -> None:
    assert summarise(stays(199), events(100).lazy(), HEART_RATE) is None
    assert summarise(stays(200), events(20).lazy(), HEART_RATE).coverage == 10
    assert summarise(stays(200), events(180).lazy(), HEART_RATE).coverage == 90


def test_each_person_votes_once_even_with_many_records_and_time_ties() -> None:
    original = events()
    extra = events(1).with_columns(numeric_value=pl.lit(987654.0))
    repeated = pl.concat([extra] * 100 + [original])
    profile = summarise(stays(), repeated.lazy(), HEART_RATE)
    assert profile == summarise(stays(), original.lazy(), HEART_RATE)
    assert profile.histogram == (15, 15, 15, 15, 15, 15)
    assert profile.repeated is profile.flagged is None


def test_order_nulls_limits_and_half_open_stay_window() -> None:
    base = events().with_columns(out_of_range=pl.lit(False))
    flagged = base.head(30).with_columns(out_of_range=pl.lit(True), numeric_value=pl.lit(None, dtype=pl.Float64))
    late = base.head(60).with_columns(time=pl.lit(START + timedelta(seconds=1)), numeric_value=pl.lit(1.0))
    invalid = [base.with_columns(numeric_value=pl.lit(x, dtype=pl.Float64)) for x in (None, float("inf"), float("nan"))]
    outside = [base.with_columns(time=pl.lit(t)) for t in (START - timedelta(seconds=1), END)]
    data = pl.concat([flagged, late, *invalid, *outside, base])
    profile = summarise(stays(), data.lazy(), HEART_RATE)
    assert (profile.coverage, profile.repeated, profile.flagged) == (80, None, None)
    assert profile.histogram == (15,) * 6
    assert summarise(stays(), base.with_columns(out_of_range=pl.lit(True)).lazy(), HEART_RATE) is None


def test_rare_tail_withholds_all_bars_including_the_hidden_markup() -> None:
    sparse = events().with_columns(
        pl.when(pl.col("subject_id") == 0)
        .then(987654.0)
        .otherwise(pl.col("numeric_value").clip(upper_bound=110))
        .alias("numeric_value")
    )
    profile = summarise(stays(), sparse.lazy(), HEART_RATE)
    assert profile.histogram is None
    html = review["render"]({CODE: {"Example": review["Entry"](HEART_RATE, profile)}})
    assert "Withheld" in html
    assert all(t not in html for t in ("PRIVATE_RECORD", "987654", "weave-bar", "width:", "240", "2001-01-01"))


@pytest.mark.parametrize("key", ["subject_id", "person_id"])
def test_missing_or_unlinked_people_fail_closed(key: str) -> None:
    for bad in (pl.lit(1), pl.lit(None), pl.lit(" ")):
        with pytest.raises(ValueError):
            summarise(stays().with_columns(bad.alias(key)), events().lazy(), HEART_RATE)


def test_wrong_unit_and_reversed_window_are_rejected() -> None:
    with pytest.raises(ValueError):
        summarise(stays(), events().with_columns(code=pl.lit("heart_rate//wrong")).lazy(), HEART_RATE)
    with pytest.raises(ValueError):
        summarise(stays().with_columns(end=pl.col("start")), events().lazy(), HEART_RATE)


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


def project(tmp_path: Path, legacy: bool = False, release: str = "mimic-iv/3.1") -> list[str]:
    dataset, version = release.split("/")
    data = tmp_path / "PRIVATE_PROJECT"
    index = tmp_path / f"PRIVATE_{dataset}_INDEX.parquet"
    cohort = stays().with_columns(dataset=pl.lit(dataset), version=pl.lit(version))
    if dataset == "hirid":
        cohort = cohort.drop("person_id")
    cohort.write_parquet(index)
    base = data / "datasets" / ("concept" if legacy else f"{release}/concept")
    path = base / "data/heart_rate" / (f"1.0.0/{release}.parquet" if legacy else "1.0.0.parquet")
    path.parent.mkdir(parents=True, exist_ok=True)
    (base / ".complete").touch()
    events().write_parquet(path)
    return [release, str(data), str(index)]


@pytest.mark.parametrize("legacy", [True, False])
def test_offline_review_cli_is_local_exclusive_and_contains_only_bands(
    tmp_path: Path, offline: None, legacy: bool
) -> None:
    source = project(tmp_path, legacy)
    output = tmp_path / "review.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--source", *source, "--output", str(output)]
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    assert not output.exists()
    result = subprocess.run([*cmd, "--verified-person-keys"], capture_output=True, check=True)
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
    assert "HiRID counts each patientid as a separate patient" in html
    assert "PRIVATE" not in html

    cohort = pl.read_parquet(source[2])
    cohort.head(259).write_parquet(source[2])  # Only 19 admissions without a measurement.
    entries = review["read_source"](source[0], Path(source[1]), Path(source[2]))
    assert entries[CODE].profile is None and not entries[CODE].missing
    pl.concat([cohort, cohort.head(1)]).write_parquet(source[2])
    with pytest.raises(ValueError, match="distinct integer identifiers"):
        write_review([source], tmp_path / "duplicate.restricted.html")


def test_hirid_does_not_relax_other_sources_in_a_mixed_report(tmp_path: Path, offline: None) -> None:
    hirid = project(tmp_path, release="hirid/1.1.1")
    mimic = project(tmp_path)
    output = tmp_path / "mixed.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--source", *hirid, "--source", *mimic, "--output", str(output)]
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode != 0 and b"--verified-person-keys" in result.stderr
    assert not output.exists()
    subprocess.run([*cmd, "--verified-person-keys"], capture_output=True, check=True)
    html = output.read_text()
    assert "hirid/1.1.1" in html and "mimic-iv/3.1" in html and html.count("80–85%") == 2
    stays().drop("person_id").write_parquet(mimic[2])
    with pytest.raises(pl.exceptions.ColumnNotFoundError):
        write_review([hirid, mimic], tmp_path / "missing.restricted.html")


def test_rejects_repeated_releases_and_wrong_cohort(tmp_path: Path, offline: None) -> None:
    source = project(tmp_path)
    output = tmp_path / "review.restricted.html"
    for release in ("mimic-iv/3.1", "mimic-iv/2.2", "mimic-iii/1.4", "hirid/1.1.1", "site/1"):
        with pytest.raises(ValueError):
            write_review([source, [release, *source[1:]]], output)
    stays().with_columns(version=pl.lit("2.2")).write_parquet(source[2])
    with pytest.raises(ValueError):
        write_review([source], output)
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
        "--verified-person-keys",
        "--source",
        "mimic-iv/3.1",
        "PRIVATE_A",
        "PRIVATE_B",
        "--output",
        str(tmp_path / "PRIVATE.restricted.html"),
    ]
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode != 0
    assert not result.stdout and b"PRIVATE" not in result.stderr and b"Traceback" not in result.stderr


def test_demo_is_deterministic_and_does_not_open_a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    command = [sys.executable, str(SCRIPT), "--demo"]
    out = subprocess.check_output(command, cwd=tmp_path)
    assert out == subprocess.check_output(command, cwd=tmp_path)
    assert b"Example A" in out and b"Example B" in out and b"Withheld" in out
    assert b"mimic" not in out and b"PRIVATE" not in out
    assert subprocess.run([*command, "--source", *project(tmp_path)], capture_output=True).returncode != 0


def test_joint_support_hides_optional_rates_without_suppressing_a_safe_histogram() -> None:
    base = events().with_columns(out_of_range=pl.lit(False))
    # Forty people have a repeat, but only one does in the second bin.
    rare = pl.concat([base.filter(pl.col("subject_id") % 6 == 0).head(39), base.slice(1, 1)])
    common = base.head(120)
    assert summarise(stays(), pl.concat([base, rare]).lazy(), HEART_RATE).repeated is None
    safe = summarise(stays(), pl.concat([base, common]).lazy(), HEART_RATE)
    assert safe.repeated == 50 and safe.histogram == (15,) * 6
    flagged = common.with_columns(out_of_range=pl.lit(True))
    assert summarise(stays(), pl.concat([base, flagged]).lazy(), HEART_RATE).flagged == 50
    # A single additional person with only invalid results must not change a visible percentage.
    one = flagged.head(1).with_columns(subject_id=pl.lit(245, dtype=pl.Int64))
    assert summarise(stays(), pl.concat([base, flagged, one]).lazy(), HEART_RATE).flagged is None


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
    assert summarise(stays(), rows.lazy(), binary).histogram == (50, 50)
    abx = specs["antibiotics"]
    assert abx.labels == ("order", "administration")
    orders = events().drop("numeric_value").with_columns(code=pl.lit(abx.codes[0]))
    administrations = orders.with_columns(code=pl.lit(abx.codes[1]))
    rows = pl.concat([administrations, orders.head(120)])
    profile = summarise(stays(), rows.lazy(), abx)
    assert profile.histogram == (50, 50)
    html = review["render"]({abx.code: {"Example": review["Entry"](abx, profile)}})
    assert "First category" in html and ">administration<" in html and "PRIVATE" not in html
    sparse = pl.concat([administrations, orders.head(19)])
    assert summarise(stays(), sparse.lazy(), abx).histogram is None
    with pytest.raises(ValueError, match="Unexpected code"):
        summarise(stays(), rows.with_columns(code=pl.lit("antibiotics//PRIVATE")).lazy(), abx)


def test_notes_use_event_counts_only_and_never_serialize_source_strings() -> None:
    spec = next(s for s in review["mapped_concepts"]("mimic-iii/1.4") if s.code == "discharge_note")
    base = events().drop("numeric_value").with_columns(code=pl.lit(spec.code))
    data = pl.concat([base, base.head(180), base.head(120), base.head(60), base.head(60)])
    profile = summarise(stays(), data.lazy(), spec)
    assert profile.coverage == 80 and profile.histogram == (25, 25, 25, 25)
    assert profile == summarise(stays(), data.drop("text_value").lazy(), spec)
    html = review["render"]({spec.code: {"Example": review["Entry"](spec, profile)}})
    assert "Events per stay" in html and "PRIVATE" not in html and "text_value" not in html
    assert summarise(stays(), base.lazy(), spec).histogram is None


@pytest.mark.parametrize("legacy", [False, True])
def test_project_mode_selects_latest_completed_releases_and_separates_mimic(
    tmp_path: Path, legacy: bool, offline: None
) -> None:
    index_dir = tmp_path / "indices"
    releases = ["mimic-iv/2.2", "mimic-iv/3.1", "mimic-iii/1.4", "hirid/1.1.1"]
    for release in releases:
        _, root, index = project(tmp_path, legacy, release)
        target = index_dir / f"{release}.parquet"
        target.parent.mkdir(parents=True, exist_ok=True)
        Path(index).rename(target)
    sources = review["discover_sources"](Path(root), index_dir)
    assert {s[0] for s in sources} == set(releases[1:])
    output = tmp_path / "all.restricted.html"
    other = tmp_path / "all.mimic-iii.restricted.html"
    cmd = [sys.executable, str(SCRIPT), "--project", root, "--index-dir", str(index_dir), "--output", str(output)]
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    assert not output.exists() and not other.exists()
    result = subprocess.run([*cmd, "--verified-person-keys"], capture_output=True, check=True)
    assert not result.stdout and not result.stderr
    html = output.read_text()
    assert "mimic-iv/3.1" in html and "hirid/1.1.1" in html and "mimic-iv/2.2" not in html
    assert "Missing output" in html and "Not mapped" in html and "Withheld" in html
    assert "mimic-iii" not in html and "mimic-iii/1.4" in other.read_text() and "mimic-iv" not in other.read_text()
    output.unlink()
    with pytest.raises(FileExistsError):
        write_review(sources, output)
    assert not output.exists()
    (index_dir / "mimic-iv/3.1.parquet").unlink()
    with pytest.raises(ValueError, match="Missing index"):
        review["discover_sources"](Path(root), index_dir)
