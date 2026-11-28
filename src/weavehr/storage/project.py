"""Storage for release-specific MEDS datasets and pooled exports."""

from pathlib import Path

import polars as pl
from filelock import FileLock

from weavehr.config.base import path_component
from weavehr.storage.base import FileStorage
from weavehr.storage.events import (
    QUERY_COLUMNS,
    concept_input_files,
    extraction_input_files,
    input_schema,
    split_dataset,
)
from weavehr.storage.meds import MEDSDataset
from weavehr.storage.workspace import WorkspaceDir


class WeavEHRProject(FileStorage):
    """A project with independent release outputs and named pooled exports."""

    COMPLETION_MARKER = ".complete"

    def __init__(self, path: Path | str, overwrite: bool = False, *, read_only: bool = False) -> None:
        super().__init__(Path(path), overwrite, read_only=read_only)
        self._write_lock = FileLock(self.path / ".write.lock")
        if not read_only:
            for directory in (self.datasets_path, self.workspace_path, self.exports_path):
                directory.mkdir(exist_ok=True)

    def __enter__(self) -> "WeavEHRProject":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        pass

    @property
    def datasets_path(self) -> Path:
        return self.path / "datasets"

    @property
    def workspace_path(self) -> Path:
        return self.path / "workspace"

    @property
    def exports_path(self) -> Path:
        return self.path / "exports"

    def dataset_path(self, step: str, dataset: str | None = None, version: str | None = None) -> Path:
        """Locate a release output, or a named export when no release is given."""
        step = path_component(step.lower())
        if dataset is None and version is None:
            return self.exports_path / step
        if dataset is None or version is None:
            raise ValueError("A release requires both a dataset name and a version")
        return self.datasets_path / path_component(dataset) / path_component(version) / step

    def workspace_dir_path(self, step: str, dataset: str | None = None, version: str | None = None) -> Path:
        path = self.dataset_path(step, dataset, version)
        if dataset is None:
            return path / "workspace"
        return self.workspace_path / path.relative_to(self.datasets_path)

    def completion_marker(self, step: str, dataset: str | None = None, version: str | None = None) -> Path:
        return self.dataset_path(step, dataset, version) / self.COMPLETION_MARKER

    def completed_releases(self, step: str) -> list[tuple[str, str]]:
        """List only releases with a completed run of this named step."""
        name = path_component(step.lower())
        return sorted(
            (marker.parents[2].name, marker.parents[1].name)
            for marker in self.datasets_path.glob("*/*/*/.complete")
            if marker.parent.name == name and marker.is_file()
        )

    def completed_dataset(self, step: str, dataset: str | None = None, version: str | None = None) -> MEDSDataset:
        """Open a completed output without creating or repairing directories."""
        marker = self.completion_marker(step, dataset, version)
        if not marker.is_file():
            raise FileNotFoundError(
                f"Step {step!r} has no completed output in {marker.parent} (missing {marker.name})."
            )
        output = MEDSDataset(marker.parent, read_only=True)
        if not output.data_path.is_dir():
            raise FileNotFoundError(f"Missing data directory for step {step!r}: {output.data_path}")
        return output

    @property
    def write_lock(self) -> FileLock:
        """Serialize writers while they select, invalidate and publish step outputs."""
        self.require_writable()
        return self._write_lock

    def _invalidate(self, marker: Path) -> None:
        """Remove dependent markers before changing their input, including downstream exports."""
        self.require_writable()
        dependents: dict[str, list[Path]] = {}
        for directory, pattern in ((self.datasets_path, "*/*/*/.complete"), (self.exports_path, "*/.complete")):
            for completed in directory.glob(pattern):
                for source in completed.read_text().splitlines():
                    dependents.setdefault(source, []).append(completed)

        def remove(path: Path) -> None:
            for dependent in dependents.pop(path.relative_to(self.path).as_posix(), []):
                remove(dependent)
            path.unlink(missing_ok=True)

        remove(marker)

    def available_inputs(
        self, *, dataset: str | None = None, concept_step: str = "concept", extraction_step: str = "extraction"
    ) -> pl.DataFrame:
        """List queryable concepts and event streams in completed step outputs.

        Filter by dataset name or name/version, or omit the filter to list all releases.
        Each row gives the dataset, version, kind, selector and selectable extension columns.
        Reads Parquet schemas only. An existing empty stream is listed, and an unmatched
        filter returns an empty DataFrame with the same columns.
        """
        name, version = split_dataset(dataset) if dataset is not None else ("", "")
        files = []
        for step, discover in ((concept_step, concept_input_files), (extraction_step, extraction_input_files)):
            for source, release_version in self.completed_releases(step):
                if (not name or source == name) and (not version or release_version == version):
                    data = self.completed_dataset(step, source, release_version).data_path
                    files.extend(discover(data, source, release_version))
        rows = []
        for file in files:
            columns = input_schema(file.path)
            extensions = [column for column in columns if column not in QUERY_COLUMNS]
            kind = "concept" if file.concept is not None else "event"
            rows.append((file.dataset, file.version, kind, file.selector, extensions))
        schema = {
            "dataset": pl.String,
            "version": pl.String,
            "kind": pl.String,
            "selector": pl.String,
            "extension_columns": pl.List(pl.String),
        }
        return pl.DataFrame(rows, schema=schema, orient="row").sort("dataset", "version", "kind", "selector")

    def add_workspace_dir(
        self, name: str, dataset: str | None = None, version: str | None = None, *, overwrite: bool = False
    ) -> WorkspaceDir:
        self.require_writable()
        return WorkspaceDir(self.workspace_dir_path(name, dataset, version), overwrite=overwrite)

    def add_dataset(
        self, name: str, dataset: str | None = None, version: str | None = None, *, overwrite: bool = False
    ) -> MEDSDataset:
        self.require_writable()
        path = self.dataset_path(name, dataset, version)
        with self.write_lock:
            if overwrite:
                self._invalidate(path / self.COMPLETION_MARKER)
            return MEDSDataset(path, overwrite=overwrite)
