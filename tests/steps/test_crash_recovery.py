"""Crash recovery: a step interrupted at any point must never look complete, and the next run must repair it.

Each test interrupts one step of an extraction -> concept -> sharding pipeline at one point of its
lifecycle, checks that the interrupted step left no completion marker, then re-runs the pipeline and
compares every dataset with a clean run.
"""

import json
import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import polars as pl
import pytest
import yaml

import weavehr.storage.base
from weavehr import ConceptStep, ExtractionStep, PersistenceStep, ShardingStep, WeavEHRProject
from weavehr.steps.base.step import ConfigurableBaseStep
from weavehr.storage.meds import MEDSDataset
from tests.steps.conftest import load_concept_config, load_extracation_config

STEPS: dict[str, type[ConfigurableBaseStep]] = {
    "extraction": ExtractionStep,
    "concept": ConceptStep,
    "sharding": ShardingStep,
}

# Points in a step's lifecycle at which the crash happens
CRASH_POINTS = [
    "after_config_snapshot",
    "during_first_write",
    "during_last_write",
    "during_collect",
    "during_metadata",
    "before_marker",
]


class SimulatedCrash(BaseException):
    """Like Ctrl-C or a killed process: not caught by ``except Exception``."""


def crash(*args: Any, **kwargs: Any) -> None:
    raise SimulatedCrash


def count_writes(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record the paths of all parquet files written while the patch is active."""
    written: list[Path] = []
    original = pl.LazyFrame.sink_parquet

    def sink_parquet(self: pl.LazyFrame, path: Any, *args: Any, **kwargs: Any) -> Any:
        written.append(Path(path))
        return original(self, path, *args, **kwargs)

    monkeypatch.setattr(pl.LazyFrame, "sink_parquet", sink_parquet)
    return written


def crash_on_write(monkeypatch: pytest.MonkeyPatch, n: int) -> None:
    """Crash in the middle of the n-th parquet write, leaving a truncated file behind."""
    calls = 0
    original = pl.LazyFrame.sink_parquet

    def sink_parquet(self: pl.LazyFrame, path: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == n:
            Path(path).write_bytes(b"PAR1 truncated")
            raise SimulatedCrash
        return original(self, path, *args, **kwargs)

    monkeypatch.setattr(pl.LazyFrame, "sink_parquet", sink_parquet)


def crash_after(original: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        original(*args, **kwargs)
        raise SimulatedCrash

    return wrapper


class Pipeline:
    def __init__(self, tmp_path: Path, extraction_config: Path, concept_config: Path) -> None:
        self.tmp_path = tmp_path
        self.configs = {
            "extraction": extraction_config,
            "concept": concept_config,
            "sharding": tmp_path / "sharding.yml",
        }
        self.configs["sharding"].write_text(
            "name: Sharding\nversion: 1.0.0\n\nconfig:\n  concept_step: Concept\n"
            "  datasets:\n    - testdb\n  concepts:\n    - heart_rate\n    - patient_weight\n  subjects_per_shard: 1\n"
        )
        load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")
        load_concept_config(tmp_path / "config" / "concepts", [tmp_path / "config" / "testdb" / "1.0" / "mappings"])

        self.project_path = tmp_path / "project"
        self.reference_path = tmp_path / "reference"
        self.writes: dict[str, int] = {}

    def load(self, project: WeavEHRProject, step: str, *, overwrite: bool = False) -> ConfigurableBaseStep:
        config = self.configs[step]
        if overwrite:
            config = self.tmp_path / f"{step}-overwrite.yml"
            config.write_text(
                self.configs[step].read_text().replace("version: 1.0.0\n", "version: 1.0.0\noverwrite: true\n", 1)
            )
        return STEPS[step].load(project, config)

    def run(self, path: Path) -> None:
        with WeavEHRProject(path) as project:
            for step in STEPS:
                self.load(project, step).run()

    def run_reference(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Run the pipeline cleanly, counting the parquet writes of each step."""
        with WeavEHRProject(self.reference_path) as project:
            for step in STEPS:
                with monkeypatch.context() as m:
                    written = count_writes(m)
                    self.load(project, step).run()
                self.writes[step] = len(written)

    def run_until_crash(
        self, target: str, point: str, monkeypatch: pytest.MonkeyPatch, *, overwrite: bool = False
    ) -> None:
        with WeavEHRProject(self.project_path) as project:
            for step in STEPS:
                instance = self.load(project, step, overwrite=overwrite and step == target)
                if step != target:
                    instance.run()
                    continue

                with monkeypatch.context() as m:
                    self.install_crash(m, project, step, point)
                    with pytest.raises(SimulatedCrash):
                        instance.run()
                return

    def install_crash(self, m: pytest.MonkeyPatch, project: WeavEHRProject, step: str, point: str) -> None:
        if point == "after_config_snapshot":
            m.setattr(ConfigurableBaseStep, "_write_snapshot", crash_after(ConfigurableBaseStep._write_snapshot))
        elif point == "during_first_write":
            crash_on_write(m, 1)
        elif point == "during_last_write":
            crash_on_write(m, self.writes[step])
        elif point == "during_collect":
            # after the first file was transferred into the dataset (copied or moved)
            transfers = 0

            def crash_on_second(original: Callable[..., Any]) -> Callable[..., Any]:
                def transfer(src: Any, dst: Any) -> Any:
                    nonlocal transfers
                    transfers += 1
                    if transfers == 2:
                        raise SimulatedCrash
                    return original(src, dst)

                return transfer

            m.setattr(shutil, "copy", crash_on_second(shutil.copy))
            m.setattr(shutil, "move", crash_on_second(shutil.move))
        elif point == "during_metadata":
            m.setattr(MEDSDataset, "write_codes", crash)
        elif point == "before_marker":
            m.setattr(ConfigurableBaseStep, "collect", crash_after(ConfigurableBaseStep.collect))
        elif point == "during_dataset_reset":
            # the deletion of the old dataset stops before it reaches the completion marker
            dataset = output_dir(project.path, step)
            original_rmtree = weavehr.storage.base.rmtree

            def rmtree(path: Any) -> None:
                if Path(path) != dataset:
                    return original_rmtree(path)
                for file in sorted(dataset.rglob("*"), reverse=True):
                    if file.is_file() and file.name != ConfigurableBaseStep.COMPLETION_MARKER:
                        file.unlink()
                raise SimulatedCrash

            m.setattr(weavehr.storage.base, "rmtree", rmtree)
        else:
            raise ValueError(point)

    def assert_matches_reference(self) -> None:
        for step in STEPS:
            assert dataset_contents(self.project_path, step) == dataset_contents(self.reference_path, step), step
            assert marker(self, step).is_file(), step
        assert not list((self.project_path / "workspace").rglob("_concept_routed_sources*"))


def output_dir(project_path: Path, step: str) -> Path:
    project = WeavEHRProject(project_path, read_only=True)
    return project.dataset_path(step) if step == "sharding" else project.dataset_path(step, "testdb", "1.0")


def dataset_contents(project_path: Path, step: str) -> dict[str, list[tuple]]:
    """Rows of every parquet file of a step's dataset (data and metadata), by relative path."""
    dataset = output_dir(project_path, step)
    return {
        path.relative_to(dataset).as_posix(): pl.read_parquet(path).sort(pl.all()).rows()
        for path in sorted(dataset.rglob("*.parquet"))
    }


@pytest.fixture
def pipeline(
    tmp_path: Path, extraction_config: Path, concept_config: Path, monkeypatch: pytest.MonkeyPatch
) -> Pipeline:
    pipeline = Pipeline(tmp_path, extraction_config, concept_config)
    pipeline.run_reference(monkeypatch)
    return pipeline


def marker(pipeline: Pipeline, step: str) -> Path:
    return output_dir(pipeline.project_path, step) / ConfigurableBaseStep.COMPLETION_MARKER


@pytest.mark.parametrize("point", CRASH_POINTS)
@pytest.mark.parametrize("step", STEPS)
def test_interrupted_first_run_is_redone(
    pipeline: Pipeline, step: str, point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline.run_until_crash(step, point, monkeypatch)
    assert not marker(pipeline, step).exists(), "an interrupted run looks complete"

    pipeline.run(pipeline.project_path)

    pipeline.assert_matches_reference()


@pytest.mark.parametrize("point", [*CRASH_POINTS, "during_dataset_reset"])
@pytest.mark.parametrize("step", STEPS)
def test_interrupted_overwrite_run_is_redone(
    pipeline: Pipeline, step: str, point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline.run(pipeline.project_path)

    pipeline.run_until_crash(step, point, monkeypatch, overwrite=True)
    assert not marker(pipeline, step).exists(), "an interrupted run looks complete"

    pipeline.run(pipeline.project_path)

    pipeline.assert_matches_reference()


@pytest.mark.parametrize("point", ["during_first_write", "during_last_write"])
def test_interrupted_persistence_is_redone(
    tmp_path: Path, extraction_config: Path, point: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    load_extracation_config(tmp_path / "config" / "testdb" / "1.0" / "tables")

    def persisted(path: Path) -> dict[str, list[tuple]]:
        workspace = path / "workspace" / "datasets" / "testdb" / "1.0" / "persistence"
        return {
            p.relative_to(workspace).as_posix(): pl.read_parquet(p).rows() for p in sorted(workspace.rglob("*.parquet"))
        }

    with WeavEHRProject(tmp_path / "reference") as project, monkeypatch.context() as m:
        written = count_writes(m)
        PersistenceStep.load(project, extraction_config).run()

    with WeavEHRProject(tmp_path / "project") as project:
        with monkeypatch.context() as m:
            crash_on_write(m, 1 if point == "during_first_write" else len(written))
            with pytest.raises(SimulatedCrash):
                PersistenceStep.load(project, extraction_config).run()
        assert not project.completion_marker("persistence", "testdb", "1.0").exists()

        PersistenceStep.load(project, extraction_config).run()

    assert persisted(tmp_path / "project") == persisted(tmp_path / "reference")


@pytest.mark.parametrize("step_overwrite", [False, True])
def test_adding_retrying_and_replacing_one_release(
    tmp_path: Path,
    extraction_config: Path,
    concept_config: Path,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    step_overwrite: bool,
) -> None:
    """After publishing v1, add v2, interrupt it, then change only v1 under custom step names."""
    configs = tmp_path / "config"
    first = configs / "testdb" / "1.0"
    second = configs / "testdb" / "2.0"
    for folder, filename in [("tables", "measurements.yml"), ("mappings", "patient_weight.yml")]:
        (second / folder).mkdir(parents=True)
        shutil.copy(first / folder / filename, second / folder / filename)
    for release in (first, second):
        load_extracation_config(release / "tables")
    load_concept_config(configs / "concepts", [first / "mappings", second / "mappings"])

    project = WeavEHRProject(tmp_path / "project")
    extract = yaml.safe_load(extraction_config.read_text())
    extract["name"] = "Raw"
    concepts = yaml.safe_load(concept_config.read_text())
    concepts.update(name="Clinical")
    concepts["config"]["extraction_step"] = "Raw"
    extraction_config.write_text(yaml.safe_dump(extract))
    concept_config.write_text(yaml.safe_dump(concepts))
    sharding_config = tmp_path / "pool.yml"
    sharding_config.write_text(
        "name: Cohort\nversion: 1.0.0\nconfig:\n  concept_step: Clinical\n"
        "  datasets: [testdb/1.0]\n  concepts: [heart_rate]\n"
    )

    # Global markers from a project using the old layout do not describe any release.
    for step_name in ("raw", "clinical"):
        old_dir = project.datasets_path / step_name
        old_dir.mkdir()
        (old_dir / ".complete").touch()

    def harmonise() -> None:
        ExtractionStep.load(project, extraction_config).run()
        ConceptStep.load(project, concept_config).run()

    def markers(version: str) -> list[int]:
        return [project.completion_marker(step, "testdb", version).stat().st_mtime_ns for step in ("Raw", "Clinical")]

    harmonise()
    ShardingStep.load(project, sharding_config).run()
    v1_markers = markers("1.0")
    for conf, key, path in [(extract, "data", extraction_config), (concepts, "mapping_configs", concept_config)]:
        entries = conf["config"][key]
        entries.append({**entries[0], "version": "2.0"})
        path.write_text(yaml.safe_dump(conf))
    with monkeypatch.context() as m:
        crash_on_write(m, 1)
        with pytest.raises(SimulatedCrash):
            harmonise()
    assert markers("1.0") == v1_markers
    assert not project.completion_marker("Raw", "testdb", "2.0").exists()
    harmonise()
    assert markers("1.0") == v1_markers
    v2_markers = markers("2.0")
    assert project.completion_marker("Cohort").is_file()
    for version in ("1.0", "2.0"):
        for step, key in [("Raw", "data"), ("Clinical", "mapping_configs")]:
            output = project.completed_dataset(step, "testdb", version)
            snapshot = yaml.safe_load((output.path / "configs" / "step.yml").read_text())
            assert [(r["name"], r["version"]) for r in snapshot["config"][key]] == [("testdb", version)]
    v2 = project.completed_dataset("Clinical", "testdb", "2.0")
    assert pl.read_parquet(v2.metadata_path / "codes.parquet")["code"].to_list() == ["patient_weight//kg"]
    pooled = project.completed_dataset("Cohort")
    assert pl.read_parquet(pooled.metadata_path / "codes.parquet")["code"].to_list() == ["heart_rate//bpm"]

    extract["overwrite"] = step_overwrite
    extract["config"]["data"][0]["overwrite"] = True
    if step_overwrite:
        extract["config"]["data"][1]["overwrite"] = False
    extraction_config.write_text(yaml.safe_dump(extract))
    vitals = data_dir / "vitals.csv"
    vitals.write_text(vitals.read_text().replace("220045,80,bpm", "220045,99,bpm"))
    ExtractionStep.load(project, extraction_config).run()
    assert not project.completion_marker("Clinical", "testdb", "1.0").exists()
    assert not project.completion_marker("Cohort").exists()
    assert markers("2.0") == v2_markers

    ConceptStep.load(project, concept_config).run()
    ShardingStep.load(project, sharding_config).run()
    assert markers("2.0") == v2_markers
    shards = project.completed_dataset("Cohort").data_path
    assert sorted(pl.read_parquet(shards / "*.parquet")["numeric_value"].to_list()) == [82, 99]


def test_changed_release_config_rebuilds_only_its_dependents(
    tmp_path: Path, extraction_config: Path, concept_config: Path
) -> None:
    pipeline = Pipeline(tmp_path, extraction_config, concept_config)
    config = yaml.safe_load(concept_config.read_text())
    config["dataset"] = {"metadata": {"dataset_name": "Research cohort", "dataset_version": "2026"}}
    concept_config.write_text(yaml.safe_dump(config))
    pipeline.run(pipeline.project_path)
    project = WeavEHRProject(pipeline.project_path)
    extraction = project.completion_marker("extraction", "testdb", "1.0")
    extracted_at = extraction.stat().st_mtime_ns
    config["config"]["mapping_configs"][0]["extension_columns"] = {}
    concept_config.write_text(yaml.safe_dump(config))
    pipeline.load(project, "concept").run()
    result = project.completed_dataset("concept", "testdb", "1.0")
    metadata = json.loads((result.metadata_path / "dataset.json").read_text())
    assert (metadata["dataset_name"], metadata["dataset_version"]) == ("Research cohort", "2026")
    assert "stay_id" not in pl.read_parquet_schema(result.data_path / "heart_rate/1.0.0.parquet")
    assert extraction.stat().st_mtime_ns == extracted_at
    assert not project.completion_marker("sharding").exists()


def test_concept_run_waits_for_concurrent_extraction_overwrite(
    tmp_path: Path, extraction_config: Path, concept_config: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = Pipeline(tmp_path, extraction_config, concept_config)
    pipeline.run(pipeline.project_path)
    writer = WeavEHRProject(pipeline.project_path)
    reader = WeavEHRProject(pipeline.project_path)
    extraction = pipeline.load(writer, "extraction", overwrite=True)
    concept = pipeline.load(reader, "concept")
    vitals = data_dir / "vitals.csv"
    vitals.write_text(vitals.read_text().replace("220045,80,bpm", "220045,99,bpm"))
    extracting, resume, started = Event(), Event(), Event()
    real_extract = extraction.extract

    def pause_extraction() -> None:
        extracting.set()
        assert resume.wait(10)
        real_extract()

    def run_concept() -> None:
        started.set()
        concept.run()

    monkeypatch.setattr(extraction, "extract", pause_extraction)
    with ThreadPoolExecutor(max_workers=2) as workers:
        upstream = workers.submit(extraction.run)
        try:
            assert extracting.wait(10)
            assert not reader.completion_marker("concept", "testdb", "1.0").exists()
            downstream = workers.submit(run_concept)
            assert started.wait(10)
            with pytest.raises(TimeoutError):
                downstream.result(timeout=0.1)
        finally:
            resume.set()
        upstream.result()
        downstream.result()

    data = reader.completed_dataset("concept", "testdb", "1.0").data_path
    assert sorted(pl.read_parquet(data / "heart_rate" / "1.0.0.parquet")["numeric_value"].to_list()) == [82, 99]
