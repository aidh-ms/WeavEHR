"""Storage for release-specific MEDS datasets and pooled exports."""

from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from errno import EEXIST, ENOTEMPTY
from math import isfinite
from pathlib import Path
from shutil import rmtree

import polars as pl
from filelock import FileLock, Timeout

from weavehr.config.base import path_component
from weavehr.logging import get_logger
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

logger = get_logger(__name__)


class WeavEHRProject(FileStorage):
    """WeavEHR project directory manager.

    Extraction and concept steps store MEDS datasets under `datasets/<dataset>/<version>/<step>/`.
    A pooled export stores its dataset under `exports/<step>/`. Each of these outputs has its
    own data, metadata and configuration snapshot. The corresponding directory under
    `workspace/` holds the step's working files.
    """

    COMPLETION_MARKER = ".complete"
    """File written in an output directory after a successful run."""

    def __init__(
        self, path: Path | str, overwrite: bool = False, *, read_only: bool = False, lock_timeout: float = 3600
    ) -> None:
        """Initialize the WeavEHR project.

        Args:
            path: Base path for the project.
            overwrite: If True, remove the entire existing project directory before creating
                it again. This also removes its locks, so all jobs using the project must have stopped.
            read_only: Open an existing project for inspection without creating or repairing directories.
            lock_timeout: Maximum seconds to wait for a lock. Use zero to fail immediately
                when a lock is held.
        """
        if not isfinite(lock_timeout) or lock_timeout < 0:
            raise ValueError("lock_timeout must be a finite, non-negative number of seconds")
        super().__init__(Path(path), overwrite, read_only=read_only)
        self.lock_timeout = lock_timeout
        if not read_only:
            for directory in (self.datasets_path, self.workspace_path, self.exports_path):
                directory.mkdir(exist_ok=True)

    def __enter__(self) -> "WeavEHRProject":
        """Return the project for use in a `with` statement."""
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """Leave the project on disk when the context exits."""
        pass

    @property
    def datasets_path(self) -> Path:
        """Directory containing step outputs grouped by dataset and version."""
        return self.path / "datasets"

    @property
    def workspace_path(self) -> Path:
        """Directory containing intermediate files for release steps and exports."""
        return self.path / "workspace"

    @property
    def exports_path(self) -> Path:
        """Directory containing pooled MEDS datasets by export step name."""
        return self.path / "exports"

    def dataset_path(self, step: str, dataset: str | None = None, version: str | None = None) -> Path:
        """Locate a release output, or a named export when no release is given."""
        step = path_component(step.lower())
        if dataset is None and version is None:
            return self.exports_path / step
        if dataset is None or version is None:
            raise ValueError("A release requires both a dataset name and a version")
        return self.datasets_path / path_component(dataset.lower()) / path_component(version) / step

    def workspace_dir_path(self, step: str, dataset: str | None = None, version: str | None = None) -> Path:
        """Return the working directory for the corresponding release output or export."""
        output = self.dataset_path(step, dataset, version)
        return self.workspace_path / output.relative_to(self.path)

    def completion_marker(self, step: str, dataset: str | None = None, version: str | None = None) -> Path:
        """Return the marker path for a release output or export, including before its first run."""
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
        """Open a step's collected dataset read-only, checking its current state on disk.

        Supply both dataset and version for a release, or omit both for a named export.

        Raises:
            FileNotFoundError: If the completion marker or data directory is missing.
        """
        marker = self.completion_marker(step, dataset, version)
        if not marker.is_file():
            raise FileNotFoundError(
                f"Step {step!r} has no completed output in {marker.parent} (missing {marker.name})."
            )
        output = MEDSDataset(marker.parent, read_only=True)
        if not output.data_path.is_dir():
            raise FileNotFoundError(f"Missing data directory for step {step!r}: {output.data_path}")
        return output

    @contextmanager
    def _lock(self, path: Path) -> Generator[None]:
        self.require_writable()
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(path.resolve(), is_singleton=True)
        try:
            acquired = lock.acquire(timeout=0)
        except Timeout:
            logger.info("Waiting for writer lock %s (timeout %ss)", path, self.lock_timeout)
            acquired = lock.acquire(timeout=self.lock_timeout)
        with acquired:
            yield

    @property
    def write_lock(self) -> AbstractContextManager[None]:
        """Guard short operations on completion markers and shared workspace parents."""
        return self._lock(self.path / ".write.lock")

    def output_lock(self, marker: Path) -> AbstractContextManager[None]:
        """Keep a release's data stable, or serialize builds of one named export."""
        parent = marker.parent
        scope = parent.parent if parent.is_relative_to(self.datasets_path) else parent
        return self._lock(self.path / ".locks" / scope.relative_to(self.path) / ".lock")

    def invalidate_output(self, step: str, dataset: str | None = None, version: str | None = None) -> None:
        """Withdraw a published output and its dependents, preserving their files for inspection."""
        marker = self.completion_marker(step, dataset, version)
        with self.output_lock(marker), self.write_lock:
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
        """Open or create the workspace directory for one step output.

        Args:
            name: Name of the step.
            dataset: Source dataset name. Omit together with version for a named export.
            version: Source dataset version.
            overwrite: If True, remove the existing workspace for this output before creating it again.

        Returns:
            The workspace for this release step or export.
        """
        with self.output_lock(self.completion_marker(name, dataset, version)):
            path = self.workspace_dir_path(name, dataset, version)
            # Other releases may prune shared parents. Keep the lock only for
            # creating directories, not while removing old workspace contents.
            if overwrite and path.exists():
                rmtree(path)
            with self.write_lock:
                return WorkspaceDir(path)

    def prune_workspace_dir(self, name: str, *scope: str) -> None:
        """Remove empty directories in one output's workspace and its empty parents."""
        self.require_writable()
        path = self.workspace_dir_path(name, *scope)
        workspace = self.workspace_path
        parents = [parent for parent in path.parents if parent.is_relative_to(workspace)]
        if any(directory.is_symlink() for directory in (path, *parents)):
            return

        def remove_empty(directory: Path) -> bool:
            try:
                directory.rmdir()
            except FileNotFoundError:
                return True
            except OSError as exc:
                if exc.errno not in (ENOTEMPTY, EEXIST):
                    raise
                return False
            return True

        # The output lock covers this tree; do not walk sibling workspaces.
        with self.output_lock(self.completion_marker(name, *scope)):
            for directory, _, _ in path.walk(top_down=False):
                remove_empty(directory)
            # Shared parents must not disappear during another release's mkdir.
            with self.write_lock:
                for parent in parents:
                    if parent == workspace or not remove_empty(parent):
                        break

    def add_dataset(
        self, name: str, dataset: str | None = None, version: str | None = None, *, overwrite: bool = False
    ) -> MEDSDataset:
        """Open or create the MEDS dataset for one step output.

        Args:
            name: Name of the step.
            dataset: Source dataset name. Omit together with version for a named export.
            version: Source dataset version.
            overwrite: If True, invalidate this output and all dependent outputs, then
                remove and recreate this output's directory. Dependent files stay on disk.

        Returns:
            The writable MEDS dataset for this release step or export.
        """
        self.require_writable()
        path = self.dataset_path(name, dataset, version)
        marker = path / self.COMPLETION_MARKER
        with self.output_lock(marker):
            if overwrite:
                self.invalidate_output(name, dataset, version)
            return MEDSDataset(path, overwrite=overwrite)
