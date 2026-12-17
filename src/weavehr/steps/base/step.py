"""Lifecycle shared by release-specific processing steps and pooled exports."""

import shutil
from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, ExitStack, nullcontext
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import ClassVar, Self

import yaml

from weavehr.config.base import BaseConfig
from weavehr.config.registry import BaseConfigRegistry
from weavehr.logging import _StepProgress, get_logger
from weavehr.steps.base.config import BaseStepConfig, DatasetRelease
from weavehr.storage.meds import MEDSDataset
from weavehr.storage.project import WeavEHRProject
from weavehr.storage.workspace import WorkspaceDir
from weavehr.utils.loader import ensure_configs_loaded

logger = get_logger(__name__)


class ConfigurableBaseStep[SCT: BaseStepConfig, CT: BaseConfig](ABC):
    """Abstract base class for configurable data processing steps.

    Subclasses implement `load` to read their step configuration and `extract`
    to write intermediate results to the workspace. The base class manages the
    configuration snapshot, post-extraction hooks, collection into a MEDS
    dataset and the completion marker for each output.

    Type Parameters:
        SCT: Step configuration type (must inherit from BaseStepConfig)
        CT: Configuration type for the registry (must inherit from BaseConfig)

    Attributes:
        _project: The WeavEHR project containing this step.
        _config: Configuration for this step.
        _registry: Definitions available for extraction or harmonisation.
        _workspace_dir: Workspace for the current output, set by `setup_project`.
        _dataset: MEDS dataset that receives the files during collection.
        _step_name: Lowercase step name used in output paths.
    """

    COMPLETION_MARKER = WeavEHRProject.COMPLETION_MARKER
    """File written to the output directory as the last action of a successful build."""

    def __init__(self, project: WeavEHRProject, config: SCT, registry: BaseConfigRegistry[CT]) -> None:
        """Initialize the processing step.

        Args:
            project: The WeavEHR project to operate within
            config: Configuration for this step
            registry: Registry of definitions available to this step

        Note:
            Creating the first step loads the configurations bundled with WeavEHR
            into the global registries, unless they were loaded already or
            `WEAVEHR_AUTO_LOAD_CONFIGS` disables lazy loading.
        """
        ensure_configs_loaded()
        self._project = project
        self._config = config
        self._registry = registry
        self._step_name = config.name.lower()
        self._workspace_dir: WorkspaceDir | None = None
        self._dataset: MEDSDataset | None = None
        self._run_lock = Lock()
        self._progress = _StepProgress()

    @classmethod
    @abstractmethod
    def load(cls, project: WeavEHRProject, config_path: Path) -> Self:
        """Load a step instance from a configuration file.

        Args:
            project: The WeavEHR project to operate within
            config_path: Path to the step configuration YAML file

        Returns:
            An initialized step instance
        """

    @abstractmethod
    def extract(self) -> None:
        """Execute the core data extraction logic.

        Subclasses extract or transform data and write the results to the
        current output's workspace for post-processing and collection.
        """

    @property
    def _scope(self) -> tuple[str, str] | tuple[()]:
        return ()

    @property
    def completion_marker(self) -> Path:
        """Path of the `.complete` file that records a successful build.

        The marker lives under `datasets/<dataset>/<version>/<step>/` for a
        release or `exports/<step>/` for a pooled export.
        """
        return self._project.completion_marker(self._step_name, *self._scope)

    @property
    def output_path(self) -> Path:
        """Directory holding this output's MEDS data files.

        This is the `data/` directory alongside the completion marker.
        A completed earlier run is only reused while its output still exists.
        """
        return self._project.dataset_path(self._step_name, *self._scope) / "data"

    @property
    def configs_path(self) -> Path:
        """Directory holding the configuration snapshot for the current output."""
        return self.completion_marker.parent / "configs"

    @property
    def _overwrite(self) -> bool:
        return self._config.overwrite

    @property
    def input_markers(self) -> list[Path]:
        return []

    def _select_inputs(self) -> AbstractContextManager[list[Path]]:
        return nullcontext(self.input_markers)

    def run(self) -> None:
        """Reuse a complete output or rebuild it from a clean workspace.

        Release steps check each configured dataset version independently. An
        output can be reused when overwrite is disabled, its data directory
        exists, its completion marker lists the selected inputs, and its saved
        step settings match the current settings. Use overwrite when the raw
        data or registered definitions change.

        A rebuild clears the output and workspace, saves the configuration
        snapshot, runs extraction and post-processing hooks, and collects the
        results. It writes the completion marker last, so the next run retries
        an interrupted build from scratch. Concurrent builds of the same
        release or named export share a lock. The project's `lock_timeout`
        limits how long a build waits to acquire a lock.
        """
        self._project.require_writable()
        # A step instance carries its active release and workspace across callbacks.
        if not self._run_lock.acquire(blocking=False):
            logger.info("Waiting for another run of step instance '%s'", self._step_name)
            if not self._run_lock.acquire(timeout=self._project.lock_timeout):
                raise TimeoutError(f"Timed out waiting for step instance '{self._step_name}'")
        try:
            self._run()
        finally:
            self._run_lock.release()

    def _run(self) -> None:
        marker = self.completion_marker
        with self._project.output_lock(marker), ExitStack() as inputs_held:
            with self._project.write_lock:
                inputs = sorted(set(inputs_held.enter_context(self._select_inputs())))
            # Release steps read and write within one locked release. A pooled
            # export locks its inputs in the same order as every other export.
            if not self._scope:
                for source in inputs:
                    inputs_held.enter_context(self._project.output_lock(source))
            self._build(marker, inputs)

    def _validate_inputs(self) -> None:
        """Check the configured input before reusing or resetting this output."""

    def _build(self, marker: Path, inputs: list[Path]) -> None:
        if marker in inputs:
            raise ValueError(f"Step {self._step_name!r} cannot replace its own input")
        for source in inputs:
            if not source.is_file():
                available = ", ".join("/".join(r) for r in self._project.completed_releases(source.parent.name))
                raise FileNotFoundError(
                    f"Input has no completed output (missing {source}). Available releases: {available or 'none'}"
                )
        self._validate_inputs()
        dependencies = "".join(f"{p.relative_to(self._project.path).as_posix()}\n" for p in inputs)
        with self._project.write_lock:
            reusable = not self._overwrite and marker.is_file() and marker.read_text() == dependencies
        if reusable and self.output_path.is_dir() and self._snapshot_matches():
            logger.info(
                "Reusing completed step '%s' (set overwrite: true to rerun). Output: %s",
                self._step_name,
                self.output_path,
            )
            self._prune_workspace()
            return

        started = perf_counter()
        logger.info("Running step '%s' in %s", self._step_name, marker.parent)
        label = " | ".join((self._step_name, "/".join(self._scope))) if self._scope else self._step_name
        with self._progress.display(label, started):
            self._progress.detail = "Preparing output and saving configuration"
            self.setup_project(reset=True)
            self._write_snapshot()
            self.extract()
            self._progress.detail = "Running hooks"
            self.hooks()
            self._progress.detail = "Collecting output"
            self.collect()
        self._prune_workspace()
        # A crash while writing dependencies must never publish a partial marker.
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(dependencies)
        with self._project.write_lock:
            temporary.replace(marker)
        logger.info(
            "Finished step '%s' in %.1fs. Output: %s", self._step_name, perf_counter() - started, self.output_path
        )

    def _prune_workspace(self) -> None:
        # Persistence publishes its output in the workspace itself.
        if self.output_path != self._project.workspace_dir_path(self._step_name, *self._scope):
            self._project.prune_workspace_dir(self._step_name, *self._scope)

    def _snapshot(self) -> dict:
        # Overwrite controls this invocation, not the data in the output.
        return self._config.model_dump(mode="json", exclude={"overwrite"}, exclude_computed_fields=True)

    def _read_snapshot(self) -> dict | None:
        try:
            with (self.configs_path / "step.yml").open() as f:
                saved = yaml.safe_load(f)
        except (FileNotFoundError, yaml.YAMLError, UnicodeDecodeError):
            return None
        return saved if isinstance(saved, dict) else None

    def _snapshot_matches(self) -> bool:
        saved = self._read_snapshot()
        if saved is None:
            return False
        saved.pop("overwrite", None)  # Older snapshots included the invocation flag.
        return saved == self._snapshot()

    def _write_snapshot(self) -> None:
        self.configs_path.mkdir(parents=True, exist_ok=True)
        with (self.configs_path / "step.yml").open("w") as f:
            yaml.safe_dump(self._snapshot(), f, sort_keys=False)
        self.setup_config()

    def setup_config(self) -> None:
        """Snapshot resolved definitions in addition to the step's YAML settings.

        Subclasses with table or concept definitions save those selected for the
        current release under `configs_path`.
        """
        self._project.require_writable()

    def setup_project(self, reset: bool = False) -> None:
        """Create workspace and dataset directories for the current output.

        Args:
            reset: Discard the existing contents of both directories before a
                rebuild. This invalidates the output's completion marker and
                the markers of outputs that depend on it.
        """
        self._dataset = self._project.add_dataset(self._step_name, *self._scope, overwrite=reset)
        self._workspace_dir = self._project.add_workspace_dir(self._step_name, *self._scope, overwrite=reset)

    def hooks(self) -> None:
        """Optional hook for subclasses to run after extraction and before collection."""

    def collect(self) -> None:
        """Collect workspace results into the final MEDS dataset.

        Moves all Parquet files from the workspace to the dataset's data
        directory, preserving their relative paths, then writes the dataset
        metadata and the vocabulary of codes emitted by this output.
        """
        assert self._workspace_dir is not None and self._dataset is not None
        for source in self._workspace_dir.content:
            target = self._dataset.data_path / source.relative_to(self._workspace_dir.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, target)
        metadata = dict(self._config.dataset.metadata)
        scope = self._scope
        if scope:
            metadata.setdefault("dataset_name", scope[0])
            metadata.setdefault("dataset_version", scope[1])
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

    @property
    def _overwrite(self) -> bool:
        override = self.release.overwrite
        return super()._overwrite if override is None else override

    def _snapshot(self) -> dict:
        snapshot = super()._snapshot()
        snapshot["config"][self.release_field] = [self.release.model_dump(mode="json", exclude={"overwrite"})]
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
