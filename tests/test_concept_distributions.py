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

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/concept_distributions.py"
review = runpy.run_path(str(SCRIPT))
summarise = review["summarise"]
write_review = review["write_review"]
CODE = "heart_rate//bpm"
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
    expected = {f"{d['name']}//{d.get('unit')}" for d in definitions if d["version"] == "1.0.0"}
    for code, cuts in review["BINS"].items():
        assert code in expected
        assert list(cuts) == sorted(set(cuts))


@pytest.mark.parametrize("n", [0, 1, 19, 281, 299, 300])
def test_rare_and_complementary_coverage_produce_the_same_output(n: int) -> None:
    assert summarise(stays(), events(n).lazy(), CODE) is None


def test_threshold_boundaries_and_small_cohort() -> None:
    assert summarise(stays(199), events(100).lazy(), CODE) is None
    assert summarise(stays(200), events(20).lazy(), CODE).coverage == 10
    assert summarise(stays(200), events(180).lazy(), CODE).coverage == 90


def test_each_person_votes_once_even_with_many_records_and_time_ties() -> None:
    original = events()
    extra = events(1).with_columns(numeric_value=pl.lit(987654.0))
    repeated = pl.concat([extra] * 100 + [original])
    profile = summarise(stays(), repeated.lazy(), CODE)
    assert profile == summarise(stays(), original.lazy(), CODE)
    assert profile.histogram == (15, 15, 15, 15, 15, 15)
    assert profile.repeated is profile.flagged is None


def test_order_nulls_limits_and_half_open_stay_window() -> None:
    base = events().with_columns(out_of_range=pl.lit(False))
    flagged = base.head(30).with_columns(out_of_range=pl.lit(True), numeric_value=pl.lit(None, dtype=pl.Float64))
    late = base.head(60).with_columns(time=pl.lit(START + timedelta(seconds=1)), numeric_value=pl.lit(1.0))
    invalid = [base.with_columns(numeric_value=pl.lit(x, dtype=pl.Float64)) for x in (None, float("inf"), float("nan"))]
    outside = [base.with_columns(time=pl.lit(t)) for t in (START - timedelta(seconds=1), END)]
    data = pl.concat([flagged, late, *invalid, *outside, base])
    profile = summarise(stays(), data.lazy(), CODE)
    assert (profile.coverage, profile.repeated, profile.flagged) == (80, None, None)
    assert profile.histogram == (15,) * 6
    assert summarise(stays(), base.with_columns(out_of_range=pl.lit(True)).lazy(), CODE) is None


def test_rare_tail_withholds_all_bars_including_the_hidden_markup() -> None:
    sparse = events().with_columns(
        pl.when(pl.col("subject_id") == 0)
        .then(987654.0)
        .otherwise(pl.col("numeric_value").clip(upper_bound=110))
        .alias("numeric_value")
    )
    profile = summarise(stays(), sparse.lazy(), CODE)
    assert profile.histogram is None
    html = review["render"]({CODE: {"Example": profile}})
    assert "Withheld" in html
    assert all(t not in html for t in ("PRIVATE_RECORD", "987654", "weave-bar", "width:", "240", "2001-01-01"))


@pytest.mark.parametrize("key", ["subject_id", "person_id"])
def test_missing_or_unlinked_people_fail_closed(key: str) -> None:
    for bad in (pl.lit(1), pl.lit(None), pl.lit(" ")):
        with pytest.raises(ValueError):
            summarise(stays().with_columns(bad.alias(key)), events().lazy(), CODE)


def test_wrong_unit_and_reversed_window_are_rejected() -> None:
    with pytest.raises(ValueError):
        summarise(stays(), events().with_columns(code=pl.lit("heart_rate//wrong")).lazy(), CODE)
    with pytest.raises(ValueError):
        summarise(stays().with_columns(end=pl.col("start")), events().lazy(), CODE)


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
    path.parent.mkdir(parents=True)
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
    assert review["read_source"](source[0], Path(source[1]), Path(source[2])) == {CODE: None}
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
    assert summarise(stays(), pl.concat([base, rare]).lazy(), CODE).repeated is None
    safe = summarise(stays(), pl.concat([base, common]).lazy(), CODE)
    assert safe.repeated == 50 and safe.histogram == (15,) * 6
    flagged = common.with_columns(out_of_range=pl.lit(True))
    assert summarise(stays(), pl.concat([base, flagged]).lazy(), CODE).flagged == 50
    # A single additional person with only invalid results must not change a visible percentage.
    one = flagged.head(1).with_columns(subject_id=pl.lit(245, dtype=pl.Int64))
    assert summarise(stays(), pl.concat([base, flagged, one]).lazy(), CODE).flagged is None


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
