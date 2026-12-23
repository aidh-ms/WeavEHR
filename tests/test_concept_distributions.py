"""Synthetic disclosure and integration checks for the catalogue and offline reviewer."""

import base64
import hashlib
import os
import random
import re
import runpy
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import combinations, pairwise
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl
import pytest
import yaml

from tests.datasets.support import run_concepts
from tests.steps.conftest import clean_registries as clean_registries
from weavehr.config.inheritance import resolve_effective_configs
from weavehr.steps.concept.config.concept import ConceptConfig, ConceptLimits

if TYPE_CHECKING:
    from scripts.concept_distributions import Entry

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


@pytest.mark.parametrize("n", [1, 9, 291, 299])
def test_rare_and_complementary_coverage_produce_the_same_output(n: int) -> None:
    assert summarise(N_SUBJECTS, events(n).lazy(), HEART_RATE) is None


def test_threshold_boundaries_and_small_cohort() -> None:
    assert summarise(199, events(100).lazy(), HEART_RATE) is None
    assert summarise(200, events(10).lazy(), HEART_RATE).coverage == 5
    assert summarise(200, events(190).lazy(), HEART_RATE).coverage == 95


def test_exact_endpoints_and_nonzero_shares_below_five_percent() -> None:
    empty = summarise(N_SUBJECTS, events(0).lazy(), HEART_RATE)
    assert empty == review["Profile"](0, None, None, None, limits_unavailable=True)
    full = events(N_SUBJECTS).with_columns(numeric_value=45.0, out_of_range=False)
    profile = summarise(N_SUBJECTS, full.lazy(), HEART_RATE)
    assert profile == review["Profile"](100, 0, 0, (100, 0, 0, 0, 0, 0), 0, 0)
    assert review["band"](0, 0) is None
    small = review["histogram_bands"]([0, 10, 290])
    assert small == (0, "<5", 95)
    assert [review["interval"](v) for v in small] == ["0%", "&lt;5%", "95–100%"]
    html = review["render"](
        {CODE: {"A": review["Entry"](HEART_RATE, profile), "B": review["Entry"](HEART_RATE, empty)}}
    )
    assert "No usable results" in html and "100%" in html and "100–105%" not in html
    assert html.count('class="weave-bar"') == 1 and "Withheld" not in html


def test_each_subject_votes_once_even_with_many_records_and_time_ties() -> None:
    original = events()
    extra = events(1).with_columns(numeric_value=pl.lit(987654.0))
    repeated = pl.concat([extra] * 100 + [original])
    profile = summarise(N_SUBJECTS, repeated.lazy(), HEART_RATE)
    baseline = summarise(N_SUBJECTS, original.lazy(), HEART_RATE)
    assert baseline.repeated == 0
    assert profile.coverage == baseline.coverage and profile.histogram == baseline.histogram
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
    assert summarise(N_SUBJECTS, base.with_columns(out_of_range=pl.lit(True)).lazy(), HEART_RATE).coverage == 0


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
    assert html.count('<td class="weave-bin is-withheld"><span aria-label="Withheld">*</span></td>') == 2
    assert html.count('class="weave-bar"') == html.count('class="weave-bin" style=') == 4
    assert all(t not in html for t in ("PRIVATE_RECORD", "987654", "240", "2001-01-01"))


def test_partial_histograms_protect_only_nonempty_bins_and_keep_the_denominator() -> None:
    bands = review["histogram_bands"]
    assert bands([10, 10]) == (50, 50)
    assert bands([9, 91]) is None
    assert bands([0, 10, 10, 40, 40]) == (0, 10, 10, 40, 40)
    assert bands([100, 0, 0, 0]) == (100, 0, 0, 0)
    assert bands([91, 0, 9, 0]) == (None, 0, None, 0)
    assert bands([1, 0, 10, 49, 40]) == (None, 0, None, None, 40)
    assert bands([1, 1, 17, 81]) is None
    assert bands([9, 9, 10, 31, 41]) == (None, None, None, 30, 40)
    for n in range(1, 10):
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
            if count == 0:
                assert visible[i] == 0
            elif count < 10:
                assert visible[i] is None
                possible[visible, i].add(count)
    assert any(None in visible and visible != (None,) * 4 for visible, _ in possible)
    assert all(values == set(range(1, 10)) for values in possible.values())


def test_companion_rates_cannot_distinguish_protected_positive_counts() -> None:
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
    assert profiles[0].histogram[0] == 0
    assert profiles[1] == profiles[2]
    assert all(p.repeated == p.flagged == 50 for p in profiles)


def test_event_count_repeat_rate_cannot_reveal_the_protective_single_event_bin() -> None:
    spec = review["Distribution"]("marker", "1.0.0", ("marker",), "count", (2, 3, 5))
    base = events().with_columns(code=pl.lit("marker"))
    rows = pl.concat([base, base.head(151), base.head(150), base.head(90), base.head(90)])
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


@pytest.mark.parametrize(("invalid", "excluded"), [(1, 5), (8, 40)])
def test_exclusion_rate_counts_measurements_while_flagged_counts_subjects(invalid: int, excluded: int) -> None:
    rows = pl.concat([events(200)] * 10).with_columns(
        numeric_value=pl.when((pl.col("subject_id") < 100) & (pl.int_range(pl.len()) < 200 * invalid))
        .then(400.0)
        .otherwise(80.0)
    )
    limited = ConceptLimits(min=0, max=300).apply(rows.lazy())
    profile = summarise(200, limited, HEART_RATE)
    assert profile.coverage == 100 and profile.flagged == 50
    assert profile.values_excluded == excluded and profile.subjects_lost == 0


def test_originally_missing_measurements_are_outside_both_denominators() -> None:
    # 180 kept, 120 excluded, 60 subjects with both and 60 with no remaining measurement.
    lost_or_mixed = events().tail(120).with_columns(numeric_value=400.0)
    missing = events(N_SUBJECTS).with_columns(numeric_value=pl.lit(None, dtype=pl.Float64))
    rows = pl.concat([events(180), lost_or_mixed, missing])
    profile = summarise(N_SUBJECTS, ConceptLimits(max=300).apply(rows.lazy()), HEART_RATE)
    assert (profile.coverage, profile.flagged, profile.values_excluded, profile.subjects_lost) == (60, 50, 40, 25)


def test_complete_loss_is_visible_in_the_restricted_report(tmp_path: Path, offline: None) -> None:
    release, root = project(tmp_path)
    path = Path(root) / "datasets" / release / "concept/data/heart_rate/1.0.0.parquet"
    rows = events().with_columns(numeric_value=400.0)
    limited = ConceptLimits(min=0, max=300).apply(rows.lazy())
    assert summarise(N_SUBJECTS, limited, HEART_RATE) == review["Profile"](0, None, 100, None, 100, 100)
    limited.collect().write_parquet(path)
    output = tmp_path / "loss.restricted.html"
    write_review([[release, root]], output)
    html = output.read_text()
    overview = html.split('<tr data-name="heart_rate"')[1].split("</tr>")[0]
    assert 'data-prompts="excluded"' in overview and 'class="is-excluded"' in overview
    panel = html.split('<article id="heart_rate">')[1].split("</article>")[0]
    assert "All values excluded by limits" in panel and "No usable results" not in panel
    assert "Values excluded" in panel and "Subjects lost" in panel
    assert panel.count('style="--lo:100;--hi:100"></i>100%') == 3
    assert 'class="weave-bar"' not in panel and "PRIVATE" not in html


def test_absent_or_incomplete_limits_never_imply_zero_or_complete_loss() -> None:
    rows = events().with_columns(numeric_value=pl.lit(None, dtype=pl.Float64))
    for data in (
        rows.lazy(),
        ConceptLimits().apply(rows.lazy()),
        ConceptLimits(max=300).apply(rows.lazy(), enabled=False),
        rows.lazy().with_columns(out_of_range=pl.when(pl.col("subject_id") > 0).then(True)),
    ):
        profile = summarise(N_SUBJECTS, data, HEART_RATE)
        assert profile.coverage == 0 and profile.flagged is profile.values_excluded is profile.subjects_lost is None
        html = review["render"]({CODE: {"A": review["Entry"](HEART_RATE, profile)}})
        assert "Limit data unavailable" in html and "All values excluded" not in html
    missing = summarise(N_SUBJECTS, ConceptLimits(max=300).apply(rows.lazy()), HEART_RATE)
    assert missing == review["Profile"](0, None, None, None)


def test_many_exclusions_from_few_subjects_do_not_unlock_a_warning_or_rate() -> None:
    profiles = []
    for n in (1, 9, 10):
        limited = ConceptLimits(max=30).apply(pl.concat([events(n)] * 100).lazy())
        profiles.append(summarise(N_SUBJECTS, limited, HEART_RATE))
    assert profiles[0] == profiles[1] == review["Profile"](0, None, None, None)
    assert profiles[2].values_excluded == profiles[2].subjects_lost == 100
    assert review["findings"]({"A": review["Entry"](HEART_RATE, profiles[0])}, {}) == []


def test_measurement_weighting_protects_dominant_subjects_and_small_intersections() -> None:
    base = events().with_columns(numeric_value=80.0)
    bad = base.head(60).with_columns(numeric_value=400.0)
    limits = ConceptLimits(max=300)
    dominated = pl.concat([base, bad, *([bad.head(1)] * 100)])
    profile = summarise(N_SUBJECTS, limits.apply(dominated.lazy()), HEART_RATE)
    assert profile.values_excluded is None and profile.flagged == 25 and profile.subjects_lost == 0
    # Subtracting subjects lost from subjects flagged could isolate one mixed subject.
    mixed = pl.concat([base.slice(59), bad])
    profile = summarise(N_SUBJECTS, limits.apply(mixed.lazy()), HEART_RATE)
    assert profile.flagged is profile.values_excluded is profile.subjects_lost is None


def test_coded_events_do_not_count_as_nonmissing_numeric_measurements() -> None:
    spec = review["Distribution"]("infusion", "1.0.0", ("infusion//a", "infusion//b"), "level")
    rows = events().with_columns(
        code=pl.lit(spec.codes[0]),
        numeric_value=pl.when(pl.col("subject_id") < 60).then(-1.0).when(pl.col("subject_id") < 120).then(1.0),
    )
    profile = summarise(N_SUBJECTS, ConceptLimits(min=0).apply(rows.lazy()), spec)
    assert profile.coverage == 60 and profile.flagged == profile.subjects_lost == profile.values_excluded == 50
    html = review["render"]({"infusion": {"A": review["Entry"](spec, profile)}})
    assert "First category" in html and "Values excluded" in html and "Subjects lost" in html
    # Only one subject now lacks any unflagged event, despite unchanged numeric measurements.
    additional = rows.slice(1, 59).with_columns(numeric_value=pl.lit(None, dtype=pl.Float64))
    sparse = pl.concat([rows, additional])
    profile = summarise(N_SUBJECTS, ConceptLimits(min=0).apply(sparse.lazy()), spec)
    assert profile.flagged is profile.values_excluded is profile.subjects_lost is None


def test_nearly_complete_exclusion_with_a_remaining_value_does_not_trigger_total_loss() -> None:
    data = pl.concat([events()] + [events().with_columns(numeric_value=400.0)] * 19)
    profile = summarise(N_SUBJECTS, ConceptLimits(max=300).apply(data.lazy()), HEART_RATE)
    assert profile.flagged == 100 and profile.values_excluded == 95 and profile.subjects_lost == 0
    assert "All values excluded" not in review["render"]({CODE: {"A": review["Entry"](HEART_RATE, profile)}})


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
    panel = output.read_text().split('<article id="aki_creatinine">')[1].split("</article>")[0]
    assert "AKI by creatinine" in panel and "First value" not in panel
    assert "Highest recorded AKI stage per subject" in panel and "No limits" in panel
    assert panel.count("25–30%") == 4 and "80–85%" in panel
    assert all(f'<th scope="col" class="weave-bin">{stage}</th>' in panel for stage in range(4))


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
    baseline = summarise(N_SUBJECTS, base.lazy(), spec)
    assert baseline.histogram == (100, 0, 0, 0)
    page = review["render_page"](
        {spec.code: {"A": review["Entry"](spec, baseline), "B": review["Entry"](spec, profile)}}, ""
    )
    assert "peak AKI stage of 0 in A" in page and "100–105%" not in page
    assert page.count('<td class="weave-bin">0%</td>') == 3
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
    assert "Restricted. Keep inside" in html and "80–85%" in html
    assert "HiRID" not in html
    assert all(s not in html for s in ("PRIVATE", "text_value", "2001-01", "subject_id", "http:"))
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
    assert summarise(N_SUBJECTS, base.lazy(), spec).histogram == (100, 0, 0, 0)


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
    assert entries["systolic_blood_pressure//mmHg"].profile == review["Profile"](
        0, None, None, None, limits_unavailable=True
    )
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


def histogram_entry(counts: list[int], kind: str = "value") -> "Entry":
    """Band raw counts exactly as a review does. The report itself never sees the counts."""
    codes = tuple(f"x//{i}" for i in range(len(counts))) if kind == "level" else ("x",)
    cuts = () if kind == "level" else tuple(range(1, len(counts)))
    bars = review["histogram_bands"](counts)
    return review["Entry"](
        review["Distribution"]("x", "1.0.0", codes, kind, cuts), review["Profile"](50, None, None, bars)
    )


@pytest.mark.parametrize("kind", ["value", "level"])
def test_masked_cells_keep_the_same_marker_and_do_not_affect_ranking(kind: str) -> None:
    def page(n: int) -> str:
        sparse = histogram_entry([0, n, 40 - n, 20, 40], kind)
        other = histogram_entry([0, 10, 10, 70, 10], kind)
        return review["render_page"]({"x": {"A": sparse, "B": other}}, "")

    html = page(1)
    assert html == page(9)
    assert html.count('<span aria-label="Withheld">*</span>') == 2
    assert html.count('text-anchor="middle">*</text>') == 2
    assert "--lo:None" not in html and "0%" in html
    assert 'data-prompts="differs withheld"' in html


def test_overview_ranks_differences_below_the_highlight_threshold() -> None:
    profiles = {"x": {"A": histogram_entry([20, 80]), "B": histogram_entry([30, 70])}}
    page = review["render_page"](profiles, "")
    assert 'data-points="10" data-prompts=""' in page


@pytest.mark.parametrize("kind", ["value", "level"])
def test_reported_differences_never_exceed_the_unrounded_ones(kind: str) -> None:
    rng = random.Random(0)
    reported = 0
    for _ in range(2000):
        n = rng.randint(2, 7)
        a, b = ([rng.randint(0, rng.choice((60, 900))) for _ in range(n)] for _ in range(2))
        gap = review["proven_difference"](histogram_entry(a, kind), histogram_entry(b, kind))
        if gap is None:
            continue
        points, index = gap
        window = slice(index, index + 1) if kind == "level" else slice(index + 1)
        true = 100 * sum(a[window]) / sum(a) - 100 * sum(b[window]) / sum(b)
        assert points == 0 or (points * true > 0 and abs(points) <= abs(true) + 1e-9)
        reported += points != 0
    assert reported > 500


def test_findings_name_the_release_that_stands_apart() -> None:
    usual, shifted = histogram_entry([100, 300, 400, 200]), histogram_entry([600, 250, 100, 50])

    def find(sources):
        return review["findings"](sources, review["comparisons"](sources))

    assert find({"A": usual, "B": usual}) == []
    two = find({"A": usual, "B": shifted})[0]
    assert two.kind == "differs" and set(two.releases) == {"A", "B"} and "stands apart" not in two.text
    three = find({"A": usual, "B": shifted, "C": usual})[0]
    assert three.releases == ("B",) and "B stands apart" in three.text and "in B than in" in three.text
    withheld = review["Entry"](usual.spec, None)
    missing = review["Entry"](usual.spec, None, missing=True)
    assert [f.kind for f in find({"A": usual, "B": withheld, "C": missing})] == ["missing", "withheld"]


def test_rules_show_conversions_without_reading_text_columns() -> None:
    rules = {s.code: s.rules for s in review["mapped_concepts"]("hirid/1.1.1")}
    creatinine = rules["creatinine//mg/dL"][0]
    assert creatinine.codes == "20000600" and creatinine.conversion.startswith("× 0.0113")
    for dataset in review["ICU"]:
        for folder in (ROOT / "configs/datasets" / dataset).iterdir():
            if folder.is_dir():
                for spec in review["mapped_concepts"](f"{dataset}/{folder.name}"):
                    assert spec.rules and all("text_value" not in r.conversion for r in spec.rules)


def test_page_documents_concepts_by_category_with_stable_addresses() -> None:
    html = review["render_page"](review["synthetic_project"](), "Synthetic data.")
    groups = re.findall(r'<tr class="group"><th colspan="7">([^<]+)<', html)
    assert len(groups) > 5 and groups == sorted(set(groups))
    names = re.findall(r'<tr data-name="(\w+)"', html)
    assert names and all(f'href="#{name}"' in html and f'<article id="{name}">' in html for name in names)
    assert '<article id="about">' in html and "about" not in names
    assert "−5 to −2" in html and "-5–-2" not in html
    aki = html.split('<article id="aki_creatinine">')[1].split("</article>")[0]
    assert aki.count('<td class="weave-bin">0%</td>') == 3
    assert aki.count('<span aria-label="Withheld">*</span>') == 2


def test_page_runs_only_the_shipped_script_and_has_no_network_access(tmp_path: Path) -> None:
    output = tmp_path / "preview.html"
    command = [sys.executable, str(SCRIPT), "--demo", "--output"]
    subprocess.run([*command, str(output)], check=True)
    html = output.read_text()
    scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    assert len(scripts) == html.count("<script") == 1
    digest = base64.b64encode(hashlib.sha256(scripts[0].encode()).digest()).decode()
    match = re.search(r'Content-Security-Policy" content="([^"]+)"', html)
    assert match
    policy = match[1]
    assert policy.startswith("default-src 'none';") and f"script-src 'sha256-{digest}';" in policy
    assert "connect-src" not in policy and "localStorage" not in scripts[0]
    assert "Synthetic data." in html and "Restricted." not in html and "{{" not in html
    restricted = tmp_path / "preview.restricted.html"
    assert subprocess.run([*command, str(restricted)], capture_output=True).returncode == 2
    assert not restricted.exists()
    existing = tmp_path / "PRIVATE.html"
    existing.write_text("keep")
    result = subprocess.run([*command, str(existing)], capture_output=True)
    assert result.returncode == 2 and b"PRIVATE" not in result.stderr and existing.read_text() == "keep"
