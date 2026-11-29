"""End-to-end tests for the persistence step on synthetic fixture data."""

import logging
import shutil
from pathlib import Path

import polars as pl
import pytest
import yaml

from weavehr import PersistenceStep, WeavEHRProject, dataset_config_registry
from tests.steps.conftest import load_extracation_config


def run_persistence(tmp_path: Path, extraction_config: Path) -> WeavEHRProject:
    project = WeavEHRProject(tmp_path / "project")
    load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")
    PersistenceStep.load(project, extraction_config).run()
    return project


class TestPersistenceStep:
    def test_persists_configured_columns_to_workspace(
        self, tmp_path: Path, extraction_config: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.INFO, logger="weavehr"):
            project = run_persistence(tmp_path, extraction_config)
        source_count = len(list((project.workspace_dir_path("persistence", "testdb", "1.0")).glob("*.parquet")))
        assert caplog.messages.count(f"Persisting testdb/1.0 ({source_count} source files selected)") == 1

        output = project.workspace_dir_path("persistence", "testdb", "1.0") / "vitals.parquet"
        assert pl.read_parquet(output).columns == [
            "subject_id",
            "stay_id",
            "charttime",
            "itemid",
            "valuenum",
            "valueuom",
            "value",
        ]

    def test_invalid_value_identifies_the_source(self, tmp_path: Path, data_dir: Path, extraction_config: Path) -> None:
        source = data_dir / "measurements.csv"
        source.write_text(source.read_text().replace(",80,2.0", ",invalid_weight,2.0"))

        with pytest.raises(pl.exceptions.ComputeError, match="invalid_weight") as error:
            run_persistence(tmp_path, extraction_config)

        assert "While persisting testdb/1.0/measurements" in error.value.__notes__

    def test_reads_literal_source_directory(self, tmp_path: Path, data_dir: Path, extraction_config: Path) -> None:
        raw = data_dir.rename(data_dir.with_name("release[1]"))
        decoy = shutil.copytree(raw, data_dir.with_name("release1"))
        measurements = decoy / "measurements.csv"
        measurements.write_text(measurements.read_text().replace(",80,2.0", ",99,2.0"))
        extraction_config.write_text(extraction_config.read_text().replace(str(data_dir), str(raw)))

        project = run_persistence(tmp_path, extraction_config)
        output = project.workspace_dir_path("persistence", "testdb", "1.0") / "measurements.parquet"
        assert pl.read_parquet(output)["weight_kg"].to_list() == [80.0, 60.0]

    def test_persists_csv_lookups_without_requiring_unused_parquet(
        self, tmp_path: Path, extraction_config: Path, table_config_dir: Path
    ) -> None:
        table = table_config_dir / "vitals.yml"
        table.write_text(table.read_text().replace("path: vitals.csv", "path: absent.parquet"))
        project = run_persistence(tmp_path, extraction_config)

        output = project.workspace_dir_path("persistence", "testdb", "1.0")
        assert sorted(f.name for f in output.glob("*.parquet")) == ["items.parquet", "measurements.parquet"]

    def test_lookup_removed_after_preflight_prevents_completion(
        self,
        tmp_path: Path,
        extraction_config: Path,
        table_config_dir: Path,
        data_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        project = WeavEHRProject(tmp_path / "project")
        load_extracation_config(table_config_dir)
        step = PersistenceStep.load(project, extraction_config)
        persist = step.extract

        def remove_lookup_then_persist() -> None:
            (data_dir / "items.csv").unlink()
            persist()

        monkeypatch.setattr(step, "extract", remove_lookup_then_persist)
        with pytest.raises(FileNotFoundError, match="items.csv"):
            step.run()
        assert not step.completion_marker.exists()

    def test_persists_partitioned_csv_as_one_table(
        self, tmp_path: Path, extraction_config: Path, table_config_dir: Path, data_dir: Path
    ) -> None:
        table = table_config_dir / "measurements.yml"
        table.write_text(table.read_text().replace("path: measurements.csv", "path: parts/measurements-*.csv"))
        header, first, second = (data_dir / "measurements.csv").read_text().splitlines()
        parts = data_dir / "parts"
        parts.mkdir()
        (parts / "measurements-1.csv").write_text(f"{header}\n{first}\n")
        (parts / "measurements-2.csv").write_text(f"{header}\n{second}\n")

        project = run_persistence(tmp_path, extraction_config)
        output = project.workspace_dir_path("persistence", "testdb", "1.0") / "measurements.parquet"
        assert pl.read_parquet(output)["weight_kg"].to_list() == [80.0, 60.0]

    def test_persists_partitioned_lookups_under_stable_names(
        self, tmp_path: Path, extraction_config: Path, table_config_dir: Path, data_dir: Path
    ) -> None:
        table_file = table_config_dir / "vitals.yml"
        table = yaml.safe_load(table_file.read_text())
        lookup = table["join"][0]
        table["join"] = [{**lookup, "path": path} for path in ["labels/part-*.csv", "units/part-*.csv", "codes-?.csv"]]
        table_file.write_text(yaml.safe_dump(table))
        for name, path in [("labels", "labels/part-0.csv"), ("units", "units/part-0.csv"), ("codes", "codes-0.csv")]:
            shard = data_dir / path
            shard.parent.mkdir(exist_ok=True)
            shard.write_text(f"itemid,label\n1,{name}\n")

        project = run_persistence(tmp_path, extraction_config)
        output = project.workspace_dir_path("persistence", "testdb", "1.0")
        assert {p.stem for p in output.glob("*.parquet")} == {"vitals", "measurements", "labels", "units", "codes"}
        for name in ["labels", "units", "codes"]:
            assert pl.read_parquet(output / f"{name}.parquet")["label"].to_list() == [name]

    def test_unnameable_lookup_glob_fails_before_build(
        self, tmp_path: Path, extraction_config: Path, table_config_dir: Path, data_dir: Path
    ) -> None:
        table = table_config_dir / "vitals.yml"
        table.write_text(table.read_text().replace("path: items.csv", 'path: "*-lookup.csv"'))
        (data_dir / "items.csv").rename(data_dir / "items-lookup.csv")

        with pytest.raises(ValueError, match="Cannot name persisted lookup") as error:
            run_persistence(tmp_path, extraction_config)
        assert "*-lookup.csv" in str(error.value)
        project = WeavEHRProject(tmp_path / "project")
        assert not project.completion_marker("persistence", "testdb", "1.0").exists()

    def test_colliding_lookup_outputs_preserve_previous_build(
        self, tmp_path: Path, extraction_config: Path, table_config_dir: Path, data_dir: Path
    ) -> None:
        project = run_persistence(tmp_path, extraction_config)
        marker = project.completion_marker("persistence", "testdb", "1.0")
        published_at = marker.stat().st_mtime_ns
        output = project.workspace_dir_path("persistence", "testdb", "1.0") / "items.parquet"
        previous = output.read_bytes()

        table_path = table_config_dir / "vitals.yml"
        table = yaml.safe_load(table_path.read_text())
        lookup = table["join"][0]
        table["join"] = []
        for label in ["labels/lookup", "units/lookup"]:
            (data_dir / label).mkdir(parents=True)
            shutil.copyfile(data_dir / "items.csv", data_dir / label / "part-0.csv")
            table["join"].append({**lookup, "path": f"{label}/part-*.csv"})
        table_path.write_text(yaml.safe_dump(table))
        dataset_config_registry.clear()
        load_extracation_config(table_config_dir)
        extraction_config.write_text("overwrite: true\n" + extraction_config.read_text())

        with pytest.raises(ValueError) as error:
            PersistenceStep.load(project, extraction_config).run()
        assert all(
            name in str(error.value)
            for name in ["lookup.parquet", "labels/lookup/part-*.csv", "units/lookup/part-*.csv"]
        )
        assert marker.stat().st_mtime_ns == published_at
        assert output.read_bytes() == previous

    def test_rerun_is_skipped_while_workspace_exists(self, tmp_path: Path, extraction_config: Path) -> None:
        project = run_persistence(tmp_path, extraction_config)
        output = project.workspace_dir_path("persistence", "testdb", "1.0") / "vitals.parquet"
        first_mtime = output.stat().st_mtime_ns

        run_persistence(tmp_path, extraction_config)

        assert output.stat().st_mtime_ns == first_mtime

    def test_rerun_after_workspace_removed_persists_again(self, tmp_path: Path, extraction_config: Path) -> None:
        """The persisted tables are the workspace, so removing it must re-run the step."""
        project = run_persistence(tmp_path, extraction_config)
        shutil.rmtree(project.workspace_dir_path("persistence", "testdb", "1.0"))

        run_persistence(tmp_path, extraction_config)

        assert (project.workspace_dir_path("persistence", "testdb", "1.0") / "vitals.parquet").exists()
