"""Lifecycle shared by release-specific processing steps and pooled exports."""

import shutil
from abc import ABC, abstractmethod
from contextlib import AbstractContextManager, ExitStack, nullcontext
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import ClassVar, Literal, Self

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
        self._run_lock = Lock()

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
    def _overwrite(self) -> bool:
        return self._config.overwrite

    @property
    def input_markers(self) -> list[Path]:
        return []

    def _select_inputs(self) -> AbstractContextManager[list[Path]]:
        return nullcontext(self.input_markers)

    def run(self) -> None:
        """Reuse a complete output or rebuild it from a clean workspace."""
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
        self._run_output()

    def _run_output(self) -> Literal["built", "reused"]:
        marker = self.completion_marker
        with self._project.output_lock(marker), ExitStack() as inputs_held:
            with self._project.write_lock:
                inputs = sorted(set(inputs_held.enter_context(self._select_inputs())))
            # Release steps read and write within one locked release. A pooled
            # export locks its inputs in the same order as every other export.
            if not self._scope:
                for source in inputs:
                    inputs_held.enter_context(self._project.output_lock(source))
            return self._build(marker, inputs)

    def _validate_inputs(self) -> None:
        """Check the configured input before reusing or resetting this output."""

    def _prepare_build(self) -> None:
        """Check inputs needed for a new build before invalidating any published output."""

    def _build(self, marker: Path, inputs: list[Path]) -> Literal["built", "reused"]:
        if marker in inputs:
            raise ValueError(f"Step {self._step_name!r} cannot replace its own input")
        self._validate_inputs()
        dependencies = "".join(f"{p.relative_to(self._project.path).as_posix()}\n" for p in inputs)
        missing_input = next((source for source in inputs if not source.is_file()), None)
        with self._project.write_lock:
            published = marker.is_file()
            inputs_match = published and marker.read_text() == dependencies
        current = missing_input is None and inputs_match and self.output_path.is_dir() and self._snapshot_matches()
        if current and not self._overwrite:
            logger.info(
                "Reusing completed step '%s' (set overwrite: true to rerun). Output: %s",
                self._step_name,
                self.output_path,
            )
            return "reused"

        try:
            if missing_input is not None:
                available = self._project.completed_releases(missing_input.parent.name)
                choices = ", ".join("/".join(release) for release in available) or "none"
                raise FileNotFoundError(
                    f"Input has no completed output (missing {missing_input}). Available releases: {choices}"
                )
            self._prepare_build()
        except Exception:
            if current:
                logger.warning(
                    "Overwrite preflight failed. We are keeping the previously published output at %s.", marker.parent
                )
            elif published:
                self._project.invalidate_output(self._step_name, *self._scope)
                logger.warning(
                    "Withdrew the stale output at %s and its dependents after preflight failed. "
                    "Their files remain on disk for inspection.",
                    marker.parent,
                )
            raise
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
        with self._project.write_lock:
            temporary.replace(marker)
        logger.info(
            "Finished step '%s' in %.1fs. Output: %s", self._step_name, perf_counter() - started, self.output_path
        )
        return "built"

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
        results: list[str] = []
        failures: list[Exception] = []
        try:
            for release in releases:
                self._active_release = release
                name = f"{release.name}/{release.version}"
                try:
                    outcome = self._run_output()
                except Exception as exc:
                    exc.add_note(f"While running {self._step_name} for {name}")
                    failures.append(exc)
                    results.append(f"{name} failed")
                else:
                    results.append(f"{name} {outcome}")
        finally:
            self._active_release = None

        if len(results) != 1:
            logger.info("Step '%s': %s", self._step_name, ", ".join(results) or "no releases selected")
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup(f"Step '{self._step_name}' failed for {len(failures)} releases", failures)
