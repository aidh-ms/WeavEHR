"""End-to-end tests for the extraction step on synthetic fixture data."""

import logging
import shutil
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from textwrap import dedent

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from weavehr import ConceptStep, ExtractionStep, PersistenceStep, WeavEHRProject, dataset_config_registry, scan_events
from weavehr.steps.extraction.config.table import BaseTableConfig
from tests.steps.conftest import load_concept_config, load_extracation_config


def run_extraction(
    tmp_path: Path,
    extraction_config: Path,
    *,
    include_event_name_in_code: bool | None = None,
) -> WeavEHRProject:
    if include_event_name_in_code is not None:
        text = extraction_config.read_text()
        text = text.replace(
            "config:\n",
            f"config:\n  settings:\n    include_event_name_in_code: {str(include_event_name_in_code).lower()}\n",
            1,
        )
        extraction_config.write_text(text)

    project = WeavEHRProject(tmp_path / "project")

    load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")

    extraction_step = ExtractionStep.load(
        project,
        extraction_config,
    )
    extraction_step.run()

    return project


class TestExtractionStep:
    @pytest.mark.parametrize("extension", ["csv", "parquet"])
    @pytest.mark.parametrize("filename", ["part-0", "part-*"])
    def test_globs_apply_only_to_configured_table_path(self, tmp_path: Path, extension: str, filename: str) -> None:
        source = tmp_path / "release[1]"
        for directory, value in [(source, 10), (tmp_path / "release1", 99)]:
            directory.mkdir()
            frame = pl.DataFrame({"value": [value]})
            path = directory / f"part-0.{extension}"
            if extension == "csv":
                frame.write_csv(path)
            else:
                frame.write_parquet(path)
        table = BaseTableConfig.model_validate(
            {"path": f"{filename}.{extension}", "columns": [{"name": "value", "type": "int64"}]}
        )

        assert ExtractionStep._scan_table(table, source).collect()["value"].to_list() == [10]

    @pytest.mark.parametrize("extension", ["csv", "parquet"])
    def test_losing_one_matched_partition_fails_the_release(
        self,
        tmp_path: Path,
        data_dir: Path,
        table_config_dir: Path,
        extraction_config: Path,
        monkeypatch: pytest.MonkeyPatch,
        extension: str,
    ) -> None:
        table = table_config_dir / "measurements.yml"
        table.write_text(table.read_text().replace("measurements.csv", f"part-*.{extension}"))
        rows = pl.read_csv(data_dir / "measurements.csv")
        for index in range(2):
            part = data_dir / f"part-{index}.{extension}"
            if extension == "csv":
                rows.slice(index, 1).write_csv(part)
            else:
                rows.slice(index, 1).write_parquet(part)

        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(table_config_dir)
        step = ExtractionStep.load(project, extraction_config)
        extract = step.extract

        def lose_second_partition() -> None:
            (data_dir / f"part-1.{extension}").unlink()
            extract()

        monkeypatch.setattr(step, "extract", lose_second_partition)
        with pytest.raises(FileNotFoundError):
            step.run()
        assert not step.completion_marker.exists()

    def test_writes_meds_parquet_per_event(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_extraction(tmp_path, extraction_config)

        output = project.datasets_path / "testdb/1.0/extraction/data/vitals/CHART.parquet"
        assert output.exists()

        df = pl.read_parquet(output)
        assert df.height == 4
        assert df.schema["subject_id"] == pl.Int64
        assert df.schema["time"] == pl.Datetime(time_unit="us")
        assert df.schema["code"] == pl.String
        assert df.schema["numeric_value"] == pl.Float32
        assert df.schema["text_value"] == pl.String
        assert "stay_id" in df.columns  # extension column preserved

    def test_output_is_moved_from_workspace_to_dataset(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_extraction(tmp_path, extraction_config)

        data_path = project.dataset_path("extraction", "testdb", "1.0") / "data"
        assert sorted(p.relative_to(data_path).as_posix() for p in data_path.rglob("*.parquet")) == [
            "measurements/HEIGHT.parquet",
            "measurements/WEIGHT.parquet",
            "vitals/CHART.parquet",
        ]
        assert not list((project.workspace_dir_path("extraction", "testdb", "1.0")).rglob("*.parquet"))

    @pytest.mark.parametrize(
        ("include_event_name", "expected_codes"),
        [
            (
                False,
                {
                    "220045//Heart Rate//bpm",
                    "220050//Systolic BP//mmHg",
                    "999999//units",
                },
            ),
            (
                True,
                {
                    "CHART//220045//Heart Rate//bpm",
                    "CHART//220050//Systolic BP//mmHg",
                    "CHART//999999//units",
                },
            ),
        ],
    )
    def test_code_encodes_provenance(
        self,
        tmp_path: Path,
        extraction_config: Path,
        include_event_name: bool,
        expected_codes: set[str],
    ) -> None:
        project = run_extraction(
            tmp_path,
            extraction_config,
            include_event_name_in_code=include_event_name,
        )
        df = pl.read_parquet(project.dataset_path("extraction", "testdb", "1.0") / "data" / "vitals" / "CHART.parquet")

        assert set(df["code"].to_list()) == expected_codes

    def test_join_and_values(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_extraction(tmp_path, extraction_config)
        df = pl.read_parquet(
            project.dataset_path("extraction", "testdb", "1.0") / "data" / "vitals" / "CHART.parquet"
        ).sort("time")

        heart_rates = df.filter(pl.col("code").str.contains("Heart Rate"))
        assert heart_rates["numeric_value"].to_list() == [80.0, 82.0]
        assert heart_rates["text_value"].to_list() == ["eighty", None]
        assert heart_rates["time"].to_list() == [
            datetime(2024, 1, 1, 8, 0),
            datetime(2024, 1, 1, 9, 0),
        ]

    @pytest.mark.parametrize(
        ("include_event_name", "weight_code", "height_code"),
        [
            (False, "PRE//kg//POST", "m"),
            (True, "PRE//WEIGHT//kg//POST", "HEIGHT//m"),
        ],
    )
    def test_multiple_events_per_table(
        self,
        tmp_path: Path,
        extraction_config: Path,
        include_event_name: bool,
        weight_code: str,
        height_code: str,
    ) -> None:
        project = run_extraction(
            tmp_path,
            extraction_config,
            include_event_name_in_code=include_event_name,
        )
        base = project.dataset_path("extraction", "testdb", "1.0") / "data" / "measurements"

        weight = pl.read_parquet(base / "WEIGHT.parquet")
        height = pl.read_parquet(base / "HEIGHT.parquet")

        assert weight["code"].unique().to_list() == [weight_code]
        assert height["code"].unique().to_list() == [height_code]
        assert weight["numeric_value"].to_list() == [80.0, 60.0]
        assert height["numeric_value"].to_list() == [2.0, 1.5]

    def test_events_with_the_same_name_share_one_file(
        self, tmp_path: Path, extraction_config: Path, table_config_dir: Path
    ) -> None:
        """Like eICU's two CENTRAL_VENOUS_PRESSURE events, which split one column by unit."""
        measurements = table_config_dir / "measurements.yml"
        measurements.write_text(
            measurements.read_text().split("events:\n")[0]
            + dedent(
                """\
                events:
                  - name: WEIGHT
                    columns:
                      code:
                        - const(heavy)
                      numeric_value: col(weight_kg)
                    filters:
                      - drop_if(weight_kg <= 70)
                  - name: WEIGHT
                    columns:
                      code:
                        - const(light)
                      numeric_value: col(weight_kg)
                    filters:
                      - drop_if(weight_kg > 70)
                  - name: HEIGHT
                    columns:
                      code:
                        - const(m)
                      numeric_value: col(height_m)
                """
            )
        )

        project = run_extraction(tmp_path, extraction_config)

        weight = pl.read_parquet(
            project.dataset_path("extraction", "testdb", "1.0") / "data" / "measurements" / "WEIGHT.parquet"
        )
        assert weight.select("code", "numeric_value").rows() == [("WEIGHT//heavy", 80.0), ("WEIGHT//light", 60.0)]

        output_dir = project.dataset_path("extraction", "testdb", "1.0") / "data" / "measurements"
        assert sorted(p.name for p in output_dir.iterdir()) == ["HEIGHT.parquet", "WEIGHT.parquet"]

    @pytest.mark.parametrize(
        ("include_event_name", "expected_code"),
        [
            (False, "220045//Heart Rate//bpm"),
            (True, "CHART//220045//Heart Rate//bpm"),
        ],
    )
    def test_metadata_written(
        self,
        tmp_path: Path,
        extraction_config: Path,
        include_event_name: bool,
        expected_code: str,
    ) -> None:
        project = run_extraction(
            tmp_path,
            extraction_config,
            include_event_name_in_code=include_event_name,
        )
        metadata_path = project.dataset_path("extraction", "testdb", "1.0") / "metadata"

        assert (metadata_path / "dataset.json").exists()

        codes = pl.read_parquet(metadata_path / "codes.parquet")
        assert expected_code in codes["code"].to_list()

    def test_vocabulary_and_snapshot_follow_table_selection(self, tmp_path: Path, extraction_config: Path) -> None:
        with extraction_config.open("a") as f:
            f.write('      includes: ["testdb.1.0.measurements"]\n')
        project = run_extraction(tmp_path, extraction_config)
        output = project.completed_dataset("extraction", "testdb", "1.0")
        assert {p.name for p in (output.path / "configs" / "table").rglob("*.yml")} == {"measurements.yml"}
        assert set(pl.read_parquet(output.metadata_path / "codes.parquet")["code"]) == {
            "PRE//WEIGHT//kg//POST",
            "HEIGHT//m",
        }

    def test_rerun_is_skipped_after_workspace_removed(self, tmp_path: Path, extraction_config: Path) -> None:
        """The workspace is empty after a run, so removing it must not trigger a full re-extraction."""
        project = run_extraction(tmp_path, extraction_config)
        output = project.dataset_path("extraction", "testdb", "1.0") / "data" / "vitals" / "CHART.parquet"
        first_mtime = output.stat().st_mtime_ns
        shutil.rmtree(project.workspace_dir_path("extraction", "testdb", "1.0"))

        load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")
        ExtractionStep.load(project, extraction_config).run()

        assert output.stat().st_mtime_ns == first_mtime

    def test_rerun_after_interrupted_run_starts_from_scratch(
        self, tmp_path: Path, extraction_config: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")
        step = ExtractionStep.load(project, extraction_config)

        def crash() -> None:
            raise RuntimeError("simulated crash after extraction, before collect")

        # Both step directories exist after the crash, but the run never completed.
        monkeypatch.setattr(step, "hooks", crash)
        with caplog.at_level(logging.INFO, logger="weavehr"), pytest.raises(RuntimeError):
            step.run()
        assert not any(msg.startswith("Finished step") for msg in caplog.messages)
        marker = project.dataset_path("extraction", "testdb", "1.0") / ".complete"
        assert (project.workspace_dir_path("extraction", "testdb", "1.0")).exists()
        assert (project.dataset_path("extraction", "testdb", "1.0")).exists()
        assert not marker.exists()

        load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")
        ExtractionStep.load(project, extraction_config).run()

        dataset_output = project.dataset_path("extraction", "testdb", "1.0") / "data" / "vitals" / "CHART.parquet"
        assert dataset_output.exists(), "interrupted run was treated as complete and skipped"
        assert pl.read_parquet(dataset_output).height == 4
        assert (project.dataset_path("extraction", "testdb", "1.0") / "metadata" / "codes.parquet").exists()
        assert marker.exists()

    def test_rerun_after_dataset_removed_does_not_duplicate_rows(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_extraction(tmp_path, extraction_config)
        shutil.rmtree(project.dataset_path("extraction", "testdb", "1.0"))

        load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")
        ExtractionStep.load(project, extraction_config).run()

        dataset_output = project.dataset_path("extraction", "testdb", "1.0") / "data" / "vitals" / "CHART.parquet"
        assert pl.read_parquet(dataset_output).height == 4

    @pytest.mark.parametrize("step_type", [ExtractionStep, PersistenceStep])
    def test_unknown_release_is_not_published(
        self, tmp_path: Path, extraction_config: Path, step_type: type[ExtractionStep]
    ) -> None:
        extraction_config.write_text(extraction_config.read_text().replace('version: "1.0"', 'version: "1.O"'))
        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")
        step = step_type.load(project, extraction_config)
        with pytest.raises(ValueError, match=r"No tables selected for testdb/1\.O"):
            step.run()
        assert not step.completion_marker.exists()

    def test_retry_withdraws_previously_published_empty_release(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_extraction(tmp_path, extraction_config)
        extraction_config.write_text(extraction_config.read_text().replace('version: "1.0"', 'version: "1.O"'))
        bogus = project.add_dataset("extraction", "testdb", "1.O").path
        (bogus / "configs").mkdir()
        shutil.copyfile(extraction_config, bogus / "configs/step.yml")
        marker = bogus / ".complete"
        marker.touch()
        export_marker = project.add_dataset("pool").path / ".complete"
        export_marker.write_text(marker.relative_to(project.path).as_posix() + "\n")
        with pytest.raises(ValueError, match="Specify dataset"):
            scan_events(project, events="CHART", dataset="testdb")

        with pytest.raises(ValueError, match="No tables selected"):
            ExtractionStep.load(project, extraction_config).run()
        assert not marker.exists() and not export_marker.exists()
        assert scan_events(project, events="CHART", dataset="testdb").collect().height == 4

    def test_unmatched_table_filter_preserves_completed_output(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_extraction(tmp_path, extraction_config)
        output = project.completed_dataset("extraction", "testdb", "1.0")
        marker = project.completion_marker("extraction", "testdb", "1.0")
        published_at = marker.stat().st_mtime_ns
        with extraction_config.open("a") as f:
            f.write('      includes: ["nonexistent"]\n')
        with pytest.raises(ValueError, match="No tables selected for testdb/1.0"):
            ExtractionStep.load(project, extraction_config).run()
        assert marker.stat().st_mtime_ns == published_at
        assert (output.data_path / "vitals/CHART.parquet").exists()

    def test_schema_error_identifies_the_table(self, tmp_path: Path, data_dir: Path, extraction_config: Path) -> None:
        source = data_dir / "measurements.csv"
        source.write_text(source.read_text().replace("weight_kg", "renamed_weight", 1))

        with pytest.raises(pl.exceptions.ColumnNotFoundError, match="weight_kg") as error:
            run_extraction(tmp_path, extraction_config)

        assert "While extracting testdb/1.0/measurements" in error.value.__notes__

    def test_missing_selected_inputs_fail_together_and_can_be_restored(
        self, tmp_path: Path, table_config_dir: Path, data_dir: Path, extraction_config: Path
    ) -> None:
        # A missing primary input and a lookup glob matching only a directory.
        vitals = table_config_dir / "vitals.yml"
        vitals.write_text(vitals.read_text().replace("path: items.csv", "path: item*.csv"))
        (data_dir / "items-directory.csv").mkdir()
        missing = [data_dir / "measurements.csv", data_dir / "items.csv"]
        originals = [path.read_bytes() for path in missing]
        for path in missing:
            path.unlink()
        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(table_config_dir)
        step = ExtractionStep.load(project, extraction_config)

        with pytest.raises(FileNotFoundError) as error:
            step.run()
        assert "measurements.csv" in str(error.value)
        assert "item*.csv" in str(error.value)
        assert not step.completion_marker.exists()

        for path, content in zip(missing, originals, strict=True):
            path.write_bytes(content)
        step.run()
        assert step.completion_marker.is_file()
        clean = WeavEHRProject(tmp_path / "clean")
        ExtractionStep.load(clean, extraction_config).run()
        expected = clean.completed_dataset("extraction", "testdb", "1.0").data_path
        for file in expected.rglob("*.parquet"):
            actual = step.output_path / file.relative_to(expected)
            assert pl.read_parquet(actual).equals(pl.read_parquet(file))

    def test_input_disappearing_during_extraction_cannot_publish_partial_output(
        self,
        tmp_path: Path,
        data_dir: Path,
        table_config_dir: Path,
        extraction_config: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        load_extracation_config(table_config_dir)
        project = WeavEHRProject(tmp_path / "project")
        step = ExtractionStep.load(project, extraction_config)
        extract = step.extract

        def lose_lookup_before_scan() -> None:
            (data_dir / "items.csv").unlink()
            extract()

        monkeypatch.setattr(step, "extract", lose_lookup_before_scan)
        with pytest.raises(FileNotFoundError, match=r"items\.csv"):
            step.run()
        assert not step.completion_marker.exists()

    def test_later_release_finishes_when_first_source_directory_is_absent(
        self,
        tmp_path: Path,
        table_config_dir: Path,
        data_dir: Path,
        extraction_config: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        source = data_dir.rename(tmp_path / "second-source")
        second_tables = shutil.copytree(table_config_dir, tmp_path / "config/testdb/2.0/tables")
        with extraction_config.open("a") as f:
            f.write(f'    - name: testdb\n      version: "2.0"\n      path: {source}\n')
        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(table_config_dir)
        load_extracation_config(second_tables)
        step = ExtractionStep.load(project, extraction_config)
        with caplog.at_level(logging.INFO, logger="weavehr"), pytest.raises(FileNotFoundError, match=str(data_dir)):
            step.run()
        assert any("testdb/1.0 failed" in msg and "testdb/2.0 built" in msg for msg in caplog.messages)
        assert not project.completion_marker("extraction", "testdb", "1.0").exists()
        output = project.completed_dataset("extraction", "testdb", "2.0")
        assert pl.read_parquet(output.data_path / "vitals/CHART.parquet").height == 4

        shutil.copytree(source, data_dir)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="weavehr"):
            step.run()
        assert any("testdb/1.0 built" in msg and "testdb/2.0 reused" in msg for msg in caplog.messages)

    def test_multiple_failed_releases_raise_their_individual_errors(
        self,
        tmp_path: Path,
        table_config_dir: Path,
        data_dir: Path,
        extraction_config: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        (data_dir / "items.csv").unlink()
        missing = tmp_path / "absent"
        second_tables = shutil.copytree(table_config_dir, tmp_path / "config/testdb/2.0/tables")
        with extraction_config.open("a") as f:
            f.write(f'    - name: testdb\n      version: "2.0"\n      path: {missing}\n')
        load_extracation_config(table_config_dir)
        load_extracation_config(second_tables)
        project = WeavEHRProject(tmp_path / "project")
        with caplog.at_level(logging.INFO, logger="weavehr"), pytest.raises(ExceptionGroup) as group:
            ExtractionStep.load(project, extraction_config).run()
        assert any("testdb/1.0 failed" in msg and "testdb/2.0 failed" in msg for msg in caplog.messages)
        first, second = group.value.exceptions
        assert isinstance(first, FileNotFoundError) and "items.csv" in str(first)
        assert isinstance(second, FileNotFoundError) and str(missing) in str(second)
        for error, version in [(first, "1.0"), (second, "2.0")]:
            assert any(f"testdb/{version}" in note for note in error.__notes__)
            assert not project.completion_marker("extraction", "testdb", version).exists()

    def test_rejects_optional_release_key(self, tmp_path: Path, extraction_config: Path) -> None:
        with extraction_config.open("a") as f:
            f.write("      optional: true\n")
        project = WeavEHRProject(tmp_path / "project")
        with pytest.raises(ValidationError, match="optional"):
            ExtractionStep.load(project, extraction_config)

    def test_changed_table_selection_offline_withdraws_old_output_and_dependents(
        self, tmp_path: Path, extraction_config: Path, concept_config: Path, data_dir: Path
    ) -> None:
        project = run_extraction(tmp_path, extraction_config)
        load_concept_config(tmp_path / "config/concepts", [tmp_path / "config/testdb/1.0/mappings"])
        concepts = ConceptStep.load(project, concept_config)
        concepts.run()
        extraction_marker = project.completion_marker("extraction", "testdb", "1.0")
        concept_marker = project.completion_marker("concept", "testdb", "1.0")
        export_marker = project.add_dataset("pool").path / ".complete"
        export_marker.write_text(concept_marker.relative_to(project.path).as_posix() + "\n")
        extracted = project.completed_dataset("extraction", "testdb", "1.0").data_path / "vitals/CHART.parquet"
        derived = project.completed_dataset("concept", "testdb", "1.0").data_path / "heart_rate/1.0.0.parquet"
        timestamps = {path: path.stat().st_mtime_ns for path in (extracted, derived)}

        offline = data_dir.rename(tmp_path / "offline")
        with extraction_config.open("a") as f:
            f.write('      includes: ["testdb.1.0.measurements"]\n')
        step = ExtractionStep.load(project, extraction_config)
        with pytest.raises(FileNotFoundError, match=str(data_dir)):
            step.run()

        assert not any(marker.exists() for marker in (extraction_marker, concept_marker, export_marker))
        assert {path: path.stat().st_mtime_ns for path in timestamps} == timestamps
        with pytest.raises(FileNotFoundError, match="no completed output"):
            concepts.run()
        assert not concept_marker.exists()

        offline.rename(data_dir)
        step.run()
        assert extraction_marker.exists()
        assert not extracted.exists()
        assert (step.output_path / "measurements/WEIGHT.parquet").exists()

    def test_reuse_offline_and_failed_overwrite_preserve_published_outputs(
        self, tmp_path: Path, extraction_config: Path, data_dir: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        project = run_extraction(tmp_path, extraction_config)
        marker = project.completion_marker("extraction", "testdb", "1.0")
        data = project.completed_dataset("extraction", "testdb", "1.0").data_path / "vitals/CHART.parquet"
        export_marker = project.add_dataset("pool").path / ".complete"
        export_marker.write_text(marker.relative_to(project.path).as_posix() + "\n")
        timestamps = {path: path.stat().st_mtime_ns for path in (marker, data, export_marker)}

        data_dir.rename(tmp_path / "offline")
        ExtractionStep.load(project, extraction_config).run()
        assert {path: path.stat().st_mtime_ns for path in timestamps} == timestamps

        with extraction_config.open("a") as f:
            f.write("      overwrite: true\n")
        with caplog.at_level(logging.WARNING, logger="weavehr"), pytest.raises(FileNotFoundError, match=str(data_dir)):
            ExtractionStep.load(project, extraction_config).run()
        assert any(
            f"keeping the previously published output at {marker.parent}" in record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
        )
        assert {path: path.stat().st_mtime_ns for path in timestamps} == timestamps
        assert pl.read_parquet(data).height == 4

    @pytest.mark.parametrize("selector", ["includes", "excludes"])
    def test_mixed_valid_and_unknown_table_selectors_fail(
        self, tmp_path: Path, extraction_config: Path, table_config_dir: Path, selector: str
    ) -> None:
        with extraction_config.open("a") as f:
            f.write(f'      {selector}: ["testdb.1.0.measurements", "testdb.1.0.vitlas"]\n')
        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(table_config_dir)
        step = ExtractionStep.load(project, extraction_config)
        with pytest.raises(ValueError, match="vitlas"):
            step.run()
        assert not step.completion_marker.exists()

    def test_header_only_selected_table_completes_without_excluded_sources(
        self, tmp_path: Path, extraction_config: Path, data_dir: Path
    ) -> None:
        with extraction_config.open("a") as f:
            f.write('      includes: ["testdb.1.0.measurements"]\n')
        (data_dir / "vitals.csv").unlink()
        (data_dir / "items.csv").unlink()
        measurements = data_dir / "measurements.csv"
        measurements.write_text(measurements.read_text().splitlines(keepends=True)[0])

        project = run_extraction(tmp_path, extraction_config)
        output = project.completed_dataset("extraction", "testdb", "1.0")
        assert pl.read_parquet(output.data_path / "measurements/WEIGHT.parquet").is_empty()
        assert not (output.data_path / "vitals").exists()

    def test_config_snapshot_saved_to_project(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_extraction(tmp_path, extraction_config)
        snapshot = project.dataset_path("extraction", "testdb", "1.0") / "configs/table/testdb/1.0/vitals.yml"
        assert snapshot.exists()

    def test_skipped_step_keeps_config_snapshot(
        self, tmp_path: Path, extraction_config: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        project = run_extraction(tmp_path, extraction_config)
        snapshot = project.dataset_path("extraction", "testdb", "1.0") / "configs/table/testdb/1.0/vitals.yml"
        original = snapshot.read_text()

        # Change a table config after the completed run, then re-run without overwrite.
        table_dir = tmp_path / "config" / "testdb" / "1.0" / "tables"
        vitals = table_dir / "vitals.yml"
        vitals.write_text(
            vitals.read_text().replace("numeric_value: col(valuenum)", "numeric_value: col(valuenum) * 2")
        )
        dataset_config_registry.clear()
        load_extracation_config(table_dir)
        with caplog.at_level(logging.INFO, logger="weavehr"):
            step = ExtractionStep.load(project, extraction_config)
            step.run()

        assert caplog.messages == [
            f"Reusing completed step 'extraction' (set overwrite: true to rerun). Output: {step.output_path}"
        ]
        assert snapshot.read_text() == original

    def test_reads_parquet_source_with_native_types(self, tmp_path: Path) -> None:
        """A parquet source (the default format) with native timestamp/int/float types."""
        data_dir = tmp_path / "data" / "pqdb"
        data_dir.mkdir(parents=True)
        pl.DataFrame(
            {
                "subject_id": pl.Series([1, 2], dtype=pl.Int32),  # narrower than declared int64
                "charttime": [datetime(2024, 1, 1, 8, 0), datetime(2024, 1, 2, 10, 0)],
                "valuenum": [80.0, 120.0],
            }
        ).write_parquet(data_dir / "vitals.parquet")

        config_dir = tmp_path / "config" / "pqdb" / "1.0" / "tables"
        config_dir.mkdir(parents=True)
        # No `type:` set -> inferred as parquet from the `.parquet` extension.
        (config_dir / "vitals.yml").write_text(
            """\
path: vitals.parquet
columns:
  - name: subject_id
    type: int64
  - name: charttime
    type: datetime
    params:
      format: "%Y-%m-%d %H:%M:%S"
  - name: valuenum
    type: float32
event_defaults:
  subject_id: col(subject_id)
  time: col(charttime)
events:
  - name: CHART
    columns:
      code:
        - const("CHART")
      numeric_value: col(valuenum)
"""
        )

        config_file = tmp_path / "extraction.yml"
        config_file.write_text(
            f"""\
name: Extraction
version: 1.0.0

config:
  data:
    - name: pqdb
      version: "1.0"
      path: {data_dir}
"""
        )

        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(config_dir)
        ExtractionStep.load(project, config_file).run()

        output = project.dataset_path("extraction", "pqdb", "1.0") / "data" / "vitals" / "CHART.parquet"
        assert output.exists()

        df = pl.read_parquet(output).sort("subject_id")
        assert df.schema["time"] == pl.Datetime(time_unit="us")  # native timestamp handled
        assert df["time"].to_list() == [datetime(2024, 1, 1, 8, 0), datetime(2024, 1, 2, 10, 0)]
        assert df["numeric_value"].to_list() == [80.0, 120.0]
        assert df["code"].to_list() == ["CHART", "CHART"]

    def test_reads_parquet_source_with_decimal256(self, tmp_path: Path) -> None:
        """Decimal256 source columns are read through the PyArrow fallback."""
        data_dir = tmp_path / "data" / "decimaldb"
        data_dir.mkdir(parents=True)

        table = pa.table(
            {
                "subject_id": pa.array([1, 2], type=pa.int64()),
                "charttime": pa.array(
                    [datetime(2024, 1, 1, 8, 0), datetime(2024, 1, 2, 10, 0)],
                    type=pa.timestamp("us"),
                ),
                "valuenum": pa.array(
                    [Decimal("80.25"), Decimal("120.50")],
                    type=pa.decimal256(76, 38),
                ),
            }
        )
        pq.write_table(table, data_dir / "vitals.parquet")

        config_dir = tmp_path / "config" / "decimaldb" / "1.0" / "tables"
        config_dir.mkdir(parents=True)
        (config_dir / "vitals.yml").write_text(
            dedent("""
path: vitals.parquet
columns:
  - name: subject_id
    type: int64
  - name: charttime
    type: datetime
    params:
      format: "%Y-%m-%d %H:%M:%S"
  - name: valuenum
    type: float32
event_defaults:
  subject_id: col(subject_id)
  time: col(charttime)
events:
  - name: CHART
    columns:
      code:
        - const("CHART")
      numeric_value: col(valuenum)
""")
        )

        config_file = tmp_path / "extraction.yml"
        config_file.write_text(
            dedent(f"""
name: Extraction
version: 1.0.0
config:
  data:
    - name: decimaldb
      version: "1.0"
      path: {data_dir}
""")
        )

        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(config_dir)
        ExtractionStep.load(project, config_file).run()

        output = project.dataset_path("extraction", "decimaldb", "1.0") / "data" / "vitals" / "CHART.parquet"
        df = pl.read_parquet(output).sort("subject_id")

        assert df.height == 2
        assert df.schema["numeric_value"] == pl.Float32
        assert df["numeric_value"].to_list() == pytest.approx([80.25, 120.5])

    def test_reads_glob_partitioned_parquet(self, tmp_path: Path) -> None:
        """A glob path reads many partitioned part files (e.g. HiRID's raw dumps)."""
        parts_dir = tmp_path / "data" / "partdb" / "observation_tables" / "parquet"
        parts_dir.mkdir(parents=True)
        pl.DataFrame({"subject_id": [1], "charttime": [datetime(2024, 1, 1, 8, 0)], "valuenum": [80.0]}).write_parquet(
            parts_dir / "part-0.parquet"
        )
        pl.DataFrame(
            {"subject_id": [2], "charttime": [datetime(2024, 1, 2, 10, 0)], "valuenum": [120.0]}
        ).write_parquet(parts_dir / "part-1.parquet")

        config_dir = tmp_path / "config" / "partdb" / "1.0" / "tables"
        config_dir.mkdir(parents=True)
        (config_dir / "observations.yml").write_text(
            """\
path: observation_tables/parquet/*.parquet
columns:
  - name: subject_id
    type: int64
  - name: charttime
    type: datetime
    params:
      format: "%Y-%m-%d %H:%M:%S"
  - name: valuenum
    type: float32
event_defaults:
  subject_id: col(subject_id)
  time: col(charttime)
events:
  - name: OBS
    columns:
      code:
        - const("OBS")
      numeric_value: col(valuenum)
"""
        )

        config_file = tmp_path / "extraction.yml"
        config_file.write_text(
            f"""\
name: Extraction
version: 1.0.0
config_files:
  - path: {config_dir}
config:
  data:
    - name: partdb
      version: "1.0"
      path: {tmp_path / "data" / "partdb"}
"""
        )

        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(tmp_path / "config" / "partdb" / "1.0" / "tables")
        ExtractionStep.load(project, config_file).run()

        output = project.dataset_path("extraction", "partdb", "1.0") / "data" / "observations" / "OBS.parquet"
        df = pl.read_parquet(output).sort("subject_id")
        # both part files are read and concatenated
        assert df.height == 2
        assert df["numeric_value"].to_list() == [80.0, 120.0]

    def test_first_distinct_after_join_keeps_file_order(self, tmp_path: Path) -> None:
        """The streaming lookup join must not reorder rows ahead of order-dependent filters."""
        data_dir = tmp_path / "data" / "joindb"
        data_dir.mkdir(parents=True)
        n = 200_000
        events = pl.select(i=pl.int_range(n)).select(
            subject_id=(pl.col("i") % 500).cast(pl.Int64),
            itemid=(pl.col("i").hash(2) % 50).cast(pl.Int64),
            value=pl.col("i").cast(pl.Float32),
            charttime=pl.lit(datetime(2024, 1, 1)),
        )
        events.write_parquet(data_dir / "events.parquet")
        pl.DataFrame({"itemid": list(range(50)), "label": [f"item{i}" for i in range(50)]}).write_parquet(
            data_dir / "items.parquet"
        )

        config_dir = tmp_path / "config" / "joindb" / "1.0" / "tables"
        config_dir.mkdir(parents=True)
        (config_dir / "events.yml").write_text(
            """\
path: events.parquet
columns:
  - name: subject_id
    type: int64
  - name: itemid
    type: int64
  - name: value
    type: float32
  - name: charttime
    type: datetime
join:
  - name: items
    path: items.parquet
    columns:
      - name: itemid
        type: int64
      - name: label
        type: str
    both_on:
      - itemid
event_defaults:
  subject_id: col(subject_id)
  time: col(charttime)
events:
  - name: EVENT
    columns:
      code:
        - col(label)
      numeric_value: col(value)
    filters:
      - first_distinct(subject_id)
"""
        )

        config_file = tmp_path / "extraction.yml"
        config_file.write_text(
            f"""\
name: Extraction
version: 1.0.0
config_files:
  - path: {config_dir}
config:
  data:
    - name: joindb
      version: "1.0"
      path: {data_dir}
"""
        )

        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(config_dir)
        ExtractionStep.load(project, config_file).run()

        output = project.dataset_path("extraction", "joindb", "1.0") / "data" / "events" / "EVENT.parquet"
        df = pl.read_parquet(output).sort("subject_id")
        expected = events.filter(pl.col("subject_id").is_first_distinct()).sort("subject_id")
        assert df["numeric_value"].to_list() == expected["value"].to_list()
