"""Lifecycle shared by release-specific processing steps and pooled exports."""

import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from time import perf_counter
from typing import ClassVar, Self

import yaml

from weavehr.config.base import BaseConfig
from weavehr.config.registry import BaseConfigRegistry
from weavehr.logging import get_logger
from weavehr.steps.base.config import BaseStepConfig, DatasetRelease
from weavehr.storage.meds import MEDSDataset
from weavehr.storage.project import WeavEHRProject
from weavehr.storage.workspace import WorkspaceDir
from weavehr.utils.loader import ensure_configs_loaded

logger = get_logger(__name__)


class ConfigurableBaseStep[SCT: BaseStepConfig, CT: BaseConfig](ABC):
    """Collect one named MEDS output and track the inputs that produced it."""

    COMPLETION_MARKER = WeavEHRProject.COMPLETION_MARKER

    def __init__(self, project: WeavEHRProject, config: SCT, registry: BaseConfigRegistry[CT]) -> None:
        ensure_configs_loaded()
        self._project = project
        self._config = config
        self._registry = registry
        self._step_name = config.name.lower()
        self._workspace_dir: WorkspaceDir | None = None
        self._dataset: MEDSDataset | None = None

    @classmethod
    @abstractmethod
    def load(cls, project: WeavEHRProject, config_path: Path) -> Self:
        """Load a step from YAML."""

    @abstractmethod
    def extract(self) -> None:
        """Write this output's data to its workspace."""

    @property
    def _scope(self) -> tuple[str, str] | tuple[()]:
        return ()

    @property
    def completion_marker(self) -> Path:
        return self._project.completion_marker(self._step_name, *self._scope)

    @property
    def output_path(self) -> Path:
        return self._project.dataset_path(self._step_name, *self._scope) / "data"

    @property
    def configs_path(self) -> Path:
        return self.completion_marker.parent / "configs"

    @property
    def input_markers(self) -> list[Path]:
        return []

    def run(self) -> None:
        """Reuse a complete output or rebuild it from a clean workspace."""
        with self._project.write_lock:
            self._run()

    def _run(self) -> None:
        marker = self.completion_marker
        inputs = self.input_markers
        if marker in inputs:
            raise ValueError(f"Step {self._step_name!r} cannot replace its own input")
        for source in inputs:
            if not source.is_file():
                raise FileNotFoundError(f"Input has no completed output (missing {source})")
        dependencies = "".join(f"{p.relative_to(self._project.path).as_posix()}\n" for p in sorted(set(inputs)))
        if not self._config.overwrite and marker.is_file() and self.output_path.is_dir():
            if marker.read_text() == dependencies:
                logger.info(
                    "Reusing completed step '%s' (set overwrite: true to rerun). Output: %s",
                    self._step_name,
                    self.output_path,
                )
                return

        started = perf_counter()
        logger.info("Running step '%s' in %s", self._step_name, marker.parent)
        self.setup_project(reset=True)
        self._write_snapshot()
        self.extract()
        self.hooks()
        self.collect()
        # A crash while writing dependencies must never publish a partial marker.
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(dependencies)
        temporary.replace(marker)
        logger.info(
            "Finished step '%s' in %.1fs. Output: %s", self._step_name, perf_counter() - started, self.output_path
        )

    def _snapshot(self) -> dict:
        return self._config.model_dump(mode="json", exclude_computed_fields=True)

    def _write_snapshot(self) -> None:
        self.configs_path.mkdir(parents=True, exist_ok=True)
        with (self.configs_path / "step.yml").open("w") as f:
            yaml.safe_dump(self._snapshot(), f, sort_keys=False)
        self.setup_config()

    def setup_config(self) -> None:
        """Snapshot resolved definitions in addition to the step's YAML settings."""
        self._project.require_writable()

    def setup_project(self, reset: bool = False) -> None:
        self._dataset = self._project.add_dataset(self._step_name, *self._scope, overwrite=reset)
        self._workspace_dir = self._project.add_workspace_dir(self._step_name, *self._scope, overwrite=reset)

    def hooks(self) -> None:
        """Optional post-extraction hooks."""

    def collect(self) -> None:
        """Move this run's files into a MEDS dataset and describe its emitted codes."""
        assert self._workspace_dir is not None and self._dataset is not None
        for source in self._workspace_dir.content:
            target = self._dataset.data_path / source.relative_to(self._workspace_dir.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, target)
        metadata = dict(self._config.dataset.metadata)
        scope = self._scope
        if scope:
            metadata["dataset_name"], metadata["dataset_version"] = scope
        self._dataset.write_metadata(metadata)
        self._dataset.write_codes()


class ReleaseStep[SCT: BaseStepConfig, CT: BaseConfig, RC: DatasetRelease](ConfigurableBaseStep[SCT, CT]):
    """Run the same step independently for each release selected by its YAML."""

    release_field: ClassVar[str]
    _active_release: RC | None = None

    @property
    def releases(self) -> list[RC]:
        return getattr(self._config.config, self.release_field)

    @property
    def release(self) -> RC:
        if self._active_release is not None:
            return self._active_release
        if len(self.releases) == 1:
            return self.releases[0]
        raise ValueError("Select a release before accessing a release-specific step output")

    @property
    def _scope(self) -> tuple[str, str]:
        return self.release.name, self.release.version

    def _snapshot(self) -> dict:
        snapshot = super()._snapshot()
        snapshot["config"][self.release_field] = [self.release.model_dump(mode="json")]
        return snapshot

    def _run(self) -> None:
        releases = self.releases
        if len({(r.name, r.version) for r in releases}) != len(releases):
            raise ValueError("A dataset release appears more than once in the step configuration")
        try:
            for self._active_release in releases:
                super()._run()
        finally:
            self._active_release = None
