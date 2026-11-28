"""Interactive export from collected output, including selection across both release-specific steps."""

from functools import partial
from pathlib import Path

import polars as pl
import pytest

from tests.steps.conftest import load_concept_config, load_extracation_config
from tests.steps.test_sharding_step import event_frame, read_shards, shard_extraction, shard_input
from weavehr import ConceptStep, ExtractionStep, WeavEHRProject, scan_events


def test_scan_events_from_a_completed_pipeline(tmp_path: Path, extraction_config: Path, concept_config: Path) -> None:
    config = tmp_path / "config"
    load_extracation_config(config / "testdb" / "1.0" / "tables")
    load_concept_config(config / "concepts", [config / "testdb" / "1.0" / "mappings"])
    project = WeavEHRProject(tmp_path / "project")
    extraction_config.write_text(extraction_config.read_text().replace("name: testdb", "name: TestDB"))
    ExtractionStep.load(project, extraction_config).run()
    read_only_step = ExtractionStep.load(WeavEHRProject(project.path, read_only=True), extraction_config)
    with pytest.raises(PermissionError, match="read-only"):
        read_only_step.run()
    with pytest.raises(PermissionError, match="read-only"):
        read_only_step.setup_config()
    raw = scan_events(project, events="TestDB/vitals/CHART", dataset="TestDB")
    # Repeating a qualifying subject in the cohort must preserve the underlying event count.
    cohort = raw.filter(pl.col("text_value") == "eighty").select("dataset", "version", "subject_id")
    cohort = pl.concat([cohort, cohort])
    ConceptStep.load(project, concept_config).run()

    query = scan_events(project.path, ["heart_rate", "bmi"], dataset="testdb/1.0", events="WEIGHT", cohort=cohort)
    assert isinstance(query, pl.LazyFrame)
    rows = query.collect()
    assert rows["subject_id"].unique().to_list() == [1]
    assert rows["version"].unique().to_list() == ["1.0"]
    assert "dataset_version" not in rows.columns
    assert sorted(rows["source"].to_list()) == [
        "concept/bmi/1.0.0",
        "concept/heart_rate/1.0.0",
        "concept/heart_rate/1.0.0",
        "extraction/measurements/WEIGHT",
    ]
    assert sorted(rows.filter(pl.col("code") == "heart_rate//bpm")["numeric_value"].to_list()) == [80, 82]
    # The same stay ID is stored as an integer by extraction and as a string by the concept step.
    scan = partial(scan_events, project, dataset="testdb/1.0", extension_columns="stay_id")
    chart = scan(events="CHART")
    stay = chart.filter(pl.col("text_value") == "eighty").select("subject_id", "stay_id")
    assert stay.collect_schema()["stay_id"] == pl.Int64
    heart_rate = scan("heart_rate", cohort=stay)
    assert heart_rate.collect()["stay_id"].to_list() == ["100", "100"]
    native = scan(events="CHART", cohort=heart_rate.select("subject_id", "stay_id")).collect()
    assert native["stay_id"].to_list() == [100, 100]
    mixed = scan("heart_rate", events="CHART", cohort=stay).collect()
    assert mixed["stay_id"].to_list() == ["100"] * 4
    assert set(mixed["source"]) == {"concept/heart_rate/1.0.0", "extraction/vitals/CHART"}
    assert set(p.name for p in (project.datasets_path / "testdb/1.0").iterdir()) == {"extraction", "concept"}


def write_output(project: Path, step: str, files: dict[str, pl.DataFrame]) -> None:
    for relative, frame in files.items():
        dataset, version, filename = relative.split("/", 2)
        root = project / "datasets" / dataset / version / step
        path = root / "data" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(path)
        (root / ".complete").touch()


def test_available_inputs_round_trip(tmp_path: Path) -> None:
    empty = event_frame([], "unused").with_columns(pl.lit(None, dtype=pl.Int64).alias("stay_id"))
    row = event_frame([1], "X").with_columns(pl.lit("db").alias("dataset"))
    write_output(tmp_path, "raw", {"db/1/t/X.parquet": row, "db/2/t/X.parquet": row, "other/1/t/X.parquet": row})
    write_output(tmp_path, "mapped", {"db/1/vital/pulse[1]/1.0.parquet": empty})
    project = WeavEHRProject(tmp_path, read_only=True)
    steps = {"concept_step": "Mapped", "extraction_step": "Raw"}
    catalog = project.available_inputs(dataset="db/1", **steps)
    assert catalog.rows() == [
        ("db", "1", "concept", "weavehr.config.concept.vital/pulse[1].1.0", ["stay_id"]),
        ("db", "1", "event", "db/t/X", []),
    ]
    for name, version, kind, selector, extensions in catalog.iter_rows():
        rows = scan_events(
            project,
            dataset=f"{name}/{version}",
            extension_columns=extensions,
            **({"concepts": selector} if kind == "concept" else {"events": selector}),
            **steps,
        ).collect()
        assert rows.height == (0 if kind == "concept" else 1)
        assert set(extensions) <= set(rows.columns)
    assert project.available_inputs(dataset="db", **steps)["version"].to_list() == ["1", "1", "2"]
    assert project.available_inputs(**steps).height == 4
    assert project.available_inputs(dataset="absent", **steps).equals(catalog.clear())
    with pytest.raises(ValueError, match="dataset/version"):
        project.available_inputs(dataset="db/")


def test_available_inputs_only_inspects_completed_steps_and_selected_schemas(tmp_path: Path) -> None:
    project = WeavEHRProject(tmp_path, read_only=True)
    assert project.available_inputs().is_empty()
    assert not any(tmp_path.iterdir())
    write_output(tmp_path, "extraction", {"db/1/t/X.parquet": event_frame([1], "x")})
    incomplete = tmp_path / "datasets/db/1/concept/data"
    incomplete.mkdir(parents=True)
    (incomplete / "unfinished.parquet").touch()
    unrelated = tmp_path / "datasets/other/1/extraction/data/t"
    unrelated.mkdir(parents=True)
    (unrelated.parents[1] / ".complete").touch()
    (unrelated / "X.tmp.parquet").touch()  # Malformed output in a different release.
    assert project.available_inputs(dataset="db")["selector"].to_list() == ["db/t/X"]
    assert scan_events(project, events="X", dataset="db/1").collect()["code"].to_list() == ["x"]
    assert not (tmp_path / "workspace").exists()


def test_queries_use_the_project_layout_without_creating_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    with pytest.raises(FileNotFoundError, match="project"):
        scan_events(root, "x", dataset="db")
    assert not root.exists()

    write_output(root, "raw", {"db/1/table/X.parquet": event_frame([5], "x")})
    outputs = (root / "datasets").rename(root / "outputs")
    (outputs / "db/1/concept").mkdir()
    monkeypatch.setattr(WeavEHRProject, "datasets_path", property(lambda project: project.path / "outputs"))
    before = set(root.rglob("*"))

    rows = scan_events(str(root), events="X", dataset="db", extraction_step="Raw").collect()
    assert rows["code"].to_list() == ["x"]
    project = WeavEHRProject(root, read_only=True)
    with pytest.raises(FileNotFoundError, match="concept"):
        scan_events(project, "x", dataset="db")
    with pytest.raises(ValueError, match="path component"):
        scan_events(project, "x", dataset="db", concept_step="../raw")
    assert set(root.rglob("*")) == before


def test_event_names_codes_and_scoped_cohorts(tmp_path: Path) -> None:
    measure = event_frame([1, 1, 2], "item//42", stay_id=pl.Series([10, 11, 20]))
    other = event_frame([1], "other-code")
    write_output(
        tmp_path,
        "raw",
        {
            "a/1/table_a/MEAS.parquet": measure,
            "a/1/table_b/MEAS.parquet": other,
            "b/1/table_a/MEAS.parquet": other,
        },
    )
    write_output(tmp_path, "mapped", {"a/1/measure/1.0.parquet": other})
    query = partial(scan_events, tmp_path, dataset="a/1", extraction_step="Raw", concept_step="Mapped")
    combined = query("measure", events=["MEAS", "a/table_a/MEAS"], extension_columns="stay_id")
    rows = combined.collect()
    assert rows.height == 5
    assert rows["stay_id"].null_count() == 2
    assert rows["stay_id"].dtype == pl.Int64
    assert rows["time"].null_count() == 5
    assert rows.filter(pl.col("source") == "extraction/table_b/MEAS").height == 1

    keys = pl.DataFrame({"subject_id": [1, 1], "stay_id": [11, 11], "dataset": ["a", "a"], "version": ["1", "1"]})
    visits = query(events="MEAS", cohort=keys, extension_columns="stay_id").collect()
    assert visits.select("subject_id", "stay_id").rows() == [(1, 11)]
    for other_keys in [keys.with_columns(dataset=pl.lit("b")), keys.with_columns(version=pl.lit("2"))]:
        assert query(events="MEAS", cohort=other_keys, extension_columns="stay_id").collect().is_empty()
    with pytest.raises(ValueError, match="cohort keys"):
        query(events="MEAS", cohort=keys.rename({"version": "dataset_version"}), extension_columns="stay_id")
    assert query(events="MEAS", cohort=[]).collect().is_empty()
    # Exact code search works without an event filename; known event streams can narrow it.
    matches = query("measure", codes="item//42", cohort=[1]).collect()
    assert sorted(matches["code"].to_list()) == ["item//42", "item//42", "other-code"]
    assert query(events="a/table_b/MEAS", codes="item//42").collect().is_empty()
    for unknown in ["table_a", "table_a/MEAS", "a/table_a/meas", "b/table_a/MEAS"]:
        with pytest.raises(KeyError, match=unknown):
            query(events=unknown)
    with pytest.raises(ValueError, match="cohort keys"):
        query(events="MEAS", cohort=keys)


def test_stay_cohort_preserves_leading_zeros_and_validates_subject_dtype(tmp_path: Path) -> None:
    write_output(tmp_path, "extraction", {"db/1/t/X.parquet": event_frame([1], "X", stay_id=pl.Series([7]))})
    query = partial(scan_events, tmp_path, dataset="db", events="X", extension_columns="stay_id")
    keys = pl.DataFrame({"subject_id": [1], "stay_id": ["007"]})
    assert query(cohort=keys).collect().is_empty()
    with pytest.raises(TypeError, match=r"subject_id.*String.*Int64"):
        query(cohort=keys.with_columns(pl.col("subject_id").cast(pl.String)).lazy())


def test_mixed_query_rejects_conflicts_within_extraction(tmp_path: Path) -> None:
    raw = event_frame([1], "x", stay_id=pl.Series([7]))
    text = raw.with_columns(pl.col("stay_id").cast(pl.String))
    write_output(tmp_path, "concept", {"db/1/heart_rate/1.parquet": text})
    write_output(tmp_path, "extraction", {"db/1/t/X.parquet": raw, "db/1/t/Y.parquet": text})
    with pytest.raises(ValueError, match="conflicting dtypes"):
        scan_events(tmp_path, "heart_rate", events="db/t", dataset="db", extension_columns="stay_id")


def test_subject_ids_from_series_and_iterables(tmp_path: Path) -> None:
    class IntegerLike:
        def __index__(self) -> int:
            return 2

    write_output(tmp_path, "extraction", {"db/1/t/X.parquet": event_frame([-1, 2, 2], "x")})
    query = partial(scan_events, tmp_path, dataset="db", events="X")
    ids = pl.Series("ids", [2, None, 2], dtype=pl.Int32)
    for cohort in (ids, {2}, iter([IntegerLike(), 2**64 - 1])):
        assert query(cohort=cohort).collect()["subject_id"].to_list() == [2, 2]


def test_cohort_integer_widths_preserve_subject_ids(tmp_path: Path) -> None:
    write_output(tmp_path, "extraction", {"db/1/t/X.parquet": event_frame([-1, 2], "x")})
    query = partial(scan_events, tmp_path, dataset="db", events="X")
    # The unsigned ID lies outside the event ID range and must never match -1.
    keys = pl.LazyFrame({"subject_id": [2, 2**64 - 1]}, schema={"subject_id": pl.UInt64})
    assert query(cohort=keys).collect()["subject_id"].to_list() == [2]


@pytest.mark.parametrize("bad_cohort", [1, "101", b"1", ["101"], [1, True], iter([1, 2.0]), pl.Series([1.0])])
def test_invalid_subject_id_sequence_fails_at_scan_time(tmp_path: Path, bad_cohort: object) -> None:
    write_output(tmp_path, "extraction", {"db/1/t/X.parquet": event_frame([1], "x")})
    with pytest.raises(TypeError, match="(?i)cohort|subject"):
        scan_events(tmp_path, dataset="db", events="X", cohort=bad_cohort)  # ty: ignore[invalid-argument-type]


def test_versions_and_incomplete_output(tmp_path: Path) -> None:
    row = event_frame([5], "x")
    write_output(
        tmp_path,
        "concept",
        {
            "db/1/x/1.parquet": row,
            "db/1/x/2.parquet": row,
            "db/2/x/1.parquet": row,
        },
    )
    with pytest.raises(ValueError, match="Available versions"):
        scan_events(tmp_path, "x", dataset="db")
    with pytest.raises(ValueError, match=r"x\.1.*x\.2"):
        scan_events(tmp_path, "x", dataset="db/1")
    assert scan_events(tmp_path, "x.2", dataset="db/1").collect()["source"].to_list() == ["concept/x/2"]
    with pytest.raises(KeyError, match="x/2"):
        scan_events(tmp_path, "x/2", dataset="db/1")
    with pytest.raises(KeyError, match="missing"):
        scan_events(tmp_path, ["x.1", "missing"], dataset="db/1")
    with pytest.raises(FileNotFoundError, match="extraction"):
        scan_events(tmp_path, events="x", dataset="db/1")
    (tmp_path / "datasets/db/1/concept/.complete").unlink()
    with pytest.raises(FileNotFoundError, match="concept"):
        scan_events(tmp_path, "x", dataset="db/1")
    assert scan_events(tmp_path, "x", dataset="db/2").collect().height == 1


@pytest.mark.parametrize(
    ("selector", "subject_id"),
    [
        ("heart_rate.1.0.0", 1),
        ("weavehr.config.concept.heart_rate.2.0.0", 2),
        ("weavehr.config.concept.heart_rate.1.0.0.9.9.9", 3),
        ("vital/heart_rate.1.0.0", 4),
        ("vital/heart_rate", 4),
    ],
)
def test_versioned_concept_selectors_match_sharding(tmp_path: Path, selector: str, subject_id: int) -> None:
    files = {
        "testdb/1.0/heart_rate/1.0.0.parquet": event_frame([1], "heart_rate//bpm"),
        "testdb/1.0/heart_rate/2.0.0.parquet": event_frame([2], "heart_rate//bpm"),
        # An exact ID wins even when another concept's literal name is identical to the ID.
        "testdb/1.0/heart_rate.1.0.0/9.9.9.parquet": event_frame([3], "dotted-name"),
        "testdb/1.0/vital/heart_rate/1.0.0.parquet": event_frame([4], "nested-concept"),
    }
    output = shard_input(tmp_path, files, {"concept_step": "Concept", "concepts": [selector]})
    (shard,) = read_shards(output)
    rows = scan_events(tmp_path / "project", selector, dataset="testdb").collect()
    assert rows["subject_id"].to_list() == shard["subject_id"].to_list() == [subject_id]


def test_missing_concept_version_never_falls_back_to_a_literal_name(tmp_path: Path) -> None:
    files = {
        "other/1.0/heart_rate/1.0.0.parquet": event_frame([1], "heart_rate//bpm"),
        "testdb/1.0/heart_rate/2.0.0.parquet": event_frame([2], "heart_rate//bpm"),
        "testdb/1.0/heart_rate.1.0.0/9.9.9.parquet": event_frame([3], "dotted-name"),
    }
    selectors = ["heart_rate.2.0.0", "heart_rate.1.0.0"]
    config = {"concept_step": "Concept", "datasets": ["testdb"], "concepts": selectors}
    with pytest.raises(ValueError, match=r"heart_rate\.1\.0\.0"):
        shard_input(tmp_path, files, config)
    with pytest.raises(KeyError, match=r"heart_rate\.1\.0\.0"):
        scan_events(tmp_path / "project", selectors, dataset="testdb")


@pytest.mark.parametrize(
    ("selector", "expected"),
    [("testdb/vitals", ["chart", "weight"]), ("testdb/vitals/CHART", ["chart"])],
)
def test_qualified_event_selectors_match_sharding(tmp_path: Path, selector: str, expected: list[str]) -> None:
    files = {
        "testdb/1.0/vitals/CHART.parquet": event_frame([1], "chart"),
        "testdb/1.0/vitals/WEIGHT.parquet": event_frame([1], "weight"),
        "testdb/1.0/labs/CHART.parquet": event_frame([1], "other-table"),
        "other/1.0/vitals/CHART.parquet": event_frame([1], "other-dataset"),
    }
    (shard,) = read_shards(shard_extraction(tmp_path, files, datasets=["testdb"], events=[selector]))
    rows = scan_events(tmp_path / "project", events=selector, dataset="testdb").collect()
    assert sorted(rows["code"].to_list()) == sorted(shard["code"].to_list()) == expected
