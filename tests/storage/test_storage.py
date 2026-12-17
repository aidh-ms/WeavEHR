"""Tests for project, workspace, and MEDS dataset storage."""

import json
from importlib.metadata import version
from pathlib import Path

import polars as pl
import pyarrow.parquet as pq
import pytest
from meds.schema import CodeMetadataSchema, DatasetMetadataSchema

from weavehr.storage.base import FileStorage
from weavehr.storage.meds import MEDSDataset
from weavehr.storage.project import WeavEHRProject
from weavehr.storage.workspace import WorkspaceDir


class TestFileStorage:
    def test_creates_directory(self, tmp_path: Path) -> None:
        storage = FileStorage(tmp_path / "store")
        assert storage.path.is_dir()

    def test_overwrite_removes_existing_content(self, tmp_path: Path) -> None:
        target = tmp_path / "store"
        target.mkdir()
        (target / "leftover.txt").write_text("old")

        FileStorage(target, overwrite=True)
        assert target.is_dir()
        assert list(target.iterdir()) == []

    def test_no_overwrite_keeps_existing_content(self, tmp_path: Path) -> None:
        target = tmp_path / "store"
        target.mkdir()
        (target / "keep.txt").write_text("data")

        FileStorage(target, overwrite=False)
        assert (target / "keep.txt").exists()

    def test_cleanup(self, tmp_path: Path) -> None:
        storage = FileStorage(tmp_path / "store")
        storage.cleanup()
        assert not storage.path.exists()


class TestWorkspaceDir:
    def test_content_lists_parquet_recursively(self, tmp_path: Path) -> None:
        workspace = WorkspaceDir(tmp_path / "ws")
        nested = workspace.path / "a" / "b"
        nested.mkdir(parents=True)
        pl.DataFrame({"x": [1]}).write_parquet(nested / "data.parquet")
        (workspace.path / "ignore.txt").write_text("not parquet")

        assert workspace.content == [nested / "data.parquet"]


class TestWeavEHRProject:
    def test_context_manager_and_paths(self, tmp_path: Path) -> None:
        with WeavEHRProject(tmp_path / "project") as project:
            assert project.path.is_dir()
            assert project.datasets_path == project.path / "datasets"
            assert project.workspace_path == project.path / "workspace"
            assert project.exports_path == project.path / "exports"

    def test_add_workspace_and_dataset(self, tmp_path: Path) -> None:
        project = WeavEHRProject(tmp_path / "project")

        workspace = project.add_workspace_dir("extraction", "aumc", "1.5.0")
        dataset = project.add_dataset("extraction", "aumc", "1.5.0")

        assert workspace.path == project.workspace_path / "datasets/aumc/1.5.0/extraction"
        assert dataset.path == project.datasets_path / "aumc/1.5.0/extraction"
        assert workspace.path.is_dir() and dataset.data_path.is_dir() and dataset.metadata_path.is_dir()
        assert project.dataset_path("aumc") == project.exports_path / "aumc"

    def test_export_workspace_is_separate_from_release_work(self, tmp_path: Path) -> None:
        project = WeavEHRProject(tmp_path)
        release = project.add_workspace_dir("extract", "exports", "pooled")
        exported = project.add_workspace_dir("pooled", overwrite=True)

        assert release.path.is_dir()
        assert exported.path == project.workspace_path / "exports/pooled"
        assert not project.dataset_path("pooled").exists()

    def test_rediscovers_completed_releases_on_reopen(self, tmp_path: Path) -> None:
        """A reopened project can reuse earlier output only for releases with a completion marker."""
        first = WeavEHRProject(tmp_path)
        first.add_dataset("extraction", "aumc", "1.5.0")
        first.add_dataset("extraction", "aumc", "2.0")
        first.completion_marker("extraction", "aumc", "1.5.0").touch()
        reopened = WeavEHRProject(tmp_path, read_only=True)
        assert reopened.completed_releases("extraction") == [("aumc", "1.5.0")]
        assert reopened.completed_dataset("extraction", "aumc", "1.5.0").data_path.is_dir()
        with pytest.raises(FileNotFoundError):
            reopened.completed_dataset("extraction", "aumc", "2.0")

    def test_creates_subdirectories(self, tmp_path: Path) -> None:
        project = WeavEHRProject(tmp_path / "project")

        assert project.datasets_path.is_dir()
        assert project.workspace_path.is_dir()
        assert project.exports_path.is_dir()

    def test_creates_subdirectories_in_existing_root(self, tmp_path: Path) -> None:
        project_path = tmp_path / "project"
        project_path.mkdir()

        project = WeavEHRProject(project_path)

        assert project.datasets_path.is_dir()
        assert project.workspace_path.is_dir()
        assert project.exports_path.is_dir()

    def test_reopen_with_existing_subdirectories(self, tmp_path: Path) -> None:
        project_path = tmp_path / "project"
        WeavEHRProject(project_path)

        reopened = WeavEHRProject(project_path)

        assert reopened.datasets_path.is_dir()
        assert reopened.workspace_path.is_dir()
        assert reopened.exports_path.is_dir()

    def test_fresh_project_discovers_no_datasets(self, tmp_path: Path) -> None:
        project = WeavEHRProject(tmp_path / "project")
        assert project.completed_releases("extraction") == []

    def test_read_only_project_preserves_partial_datasets(self, tmp_path: Path) -> None:
        partial = tmp_path / "datasets" / "aumc" / "1.5.0" / "raw"
        partial.mkdir(parents=True)
        marker = partial / ".complete"
        marker.touch()
        with pytest.raises(NotADirectoryError):
            WeavEHRProject(marker, read_only=True)
        project = WeavEHRProject(tmp_path, read_only=True)
        dataset = MEDSDataset(partial, read_only=True)
        with pytest.raises(FileNotFoundError, match="Missing data directory"):
            project.completed_dataset("Raw", "aumc", "1.5.0")
        with pytest.raises(ValueError, match="overwrite"):
            WeavEHRProject(tmp_path, read_only=True, overwrite=True)
        with pytest.raises(PermissionError):
            project.add_dataset("raw", overwrite=True)
        with pytest.raises(PermissionError):
            project.add_workspace_dir("raw")
        with pytest.raises(PermissionError):
            project.cleanup()
        with pytest.raises(PermissionError):
            dataset.write_metadata({"dataset_name": "db", "dataset_version": "1"})
        with pytest.raises(PermissionError):
            dataset.write_codes()
        with pytest.raises(PermissionError):
            dataset.cleanup()
        assert list(partial.iterdir()) == [marker]


class TestMEDSDataset:
    def test_write_metadata(self, tmp_path: Path) -> None:
        dataset = MEDSDataset(tmp_path / "ds")
        dataset.write_metadata({"dataset_name": "test", "dataset_version": "1.0"})

        metadata = json.loads((dataset.metadata_path / "dataset.json").read_text())
        assert metadata["dataset_name"] == "test"
        assert metadata["etl_name"] == "WeavEHR"
        assert metadata["etl_version"] == version("weavehr")
        assert metadata["meds_version"] == version("meds")
        assert "created_at" in metadata
        DatasetMetadataSchema.validate(metadata)

    def test_write_metadata_does_not_mutate_input(self, tmp_path: Path) -> None:
        dataset = MEDSDataset(tmp_path / "ds")
        metadata = {"dataset_name": "test", "dataset_version": "1.0"}
        dataset.write_metadata(metadata)

        assert metadata == {"dataset_name": "test", "dataset_version": "1.0"}

    def test_write_metadata_rejects_invalid_schema(self, tmp_path: Path) -> None:
        dataset = MEDSDataset(tmp_path / "ds")
        with pytest.raises(Exception):
            dataset.write_metadata({"dataset_name": 123})  # wrong type

    def test_write_codes_collects_unique_codes(self, tmp_path: Path) -> None:
        dataset = MEDSDataset(tmp_path / "ds")
        subdir = dataset.data_path / "table"
        subdir.mkdir()
        pl.DataFrame({"code": ["a//1", "b//2", "a//1"]}).write_parquet(subdir / "x.parquet")
        pl.DataFrame({"code": ["c//3"]}).write_parquet(subdir / "y.parquet")

        dataset.write_codes()

        codes = pl.read_parquet(dataset.metadata_path / "codes.parquet")
        assert sorted(codes["code"].to_list()) == ["a//1", "b//2", "c//3"]
        assert codes["description"].null_count() == 3

    def test_write_codes_with_no_data(self, tmp_path: Path) -> None:
        dataset = MEDSDataset(tmp_path / "ds")
        dataset.write_codes()

        codes = pl.read_parquet(dataset.metadata_path / "codes.parquet")
        assert codes.height == 0
        assert "code" in codes.columns

    @pytest.mark.parametrize("with_data", [True, False])
    def test_write_codes_matches_meds_schema(self, tmp_path: Path, with_data: bool) -> None:
        dataset = MEDSDataset(tmp_path / "ds")
        if with_data:
            pl.DataFrame({"code": ["a//1", "b//2"]}).write_parquet(dataset.data_path / "x.parquet")

        dataset.write_codes()

        CodeMetadataSchema.validate(pq.read_table(dataset.metadata_path / "codes.parquet"))
