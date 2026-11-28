"""Concurrent release writers and the inputs of a pooled export."""

import logging
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from textwrap import dedent
from threading import Event

import pytest
from filelock import Timeout

from weavehr import ExtractionStep, WeavEHRProject
from tests.steps.conftest import load_extracation_config
from tests.steps.test_crash_recovery import Pipeline


def test_independent_release_finishes_during_extraction(
    tmp_path: Path,
    extraction_config: Path,
    table_config_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    other_tables = tmp_path / "config" / "otherdb" / "1.0" / "tables"
    shutil.copytree(table_config_dir, other_tables)
    other_config = tmp_path / "other.yml"
    other_config.write_text(extraction_config.read_text().replace("name: testdb", "name: otherdb"))
    for tables in (table_config_dir, other_tables):
        load_extracation_config(tables)
    path = tmp_path / "project"
    first = ExtractionStep.load(WeavEHRProject(path), extraction_config)
    other = ExtractionStep.load(WeavEHRProject(path), other_config)
    extracting, resume = Event(), Event()
    extract = first.extract

    def pause_extraction() -> None:
        extracting.set()
        assert resume.wait(15)
        extract()

    monkeypatch.setattr(first, "extract", pause_extraction)
    with ThreadPoolExecutor(max_workers=2) as workers:
        running = workers.submit(first.run)
        try:
            assert extracting.wait(10)
            with caplog.at_level(logging.INFO), pytest.raises(Timeout):
                WeavEHRProject(path, lock_timeout=0).add_dataset("extraction", "testdb", "1.0", overwrite=True)
            assert "Waiting for writer lock" in caplog.text
            workers.submit(other.run).result(timeout=5)
            assert other.completion_marker.is_file()
            assert not first.completion_marker.is_file()
        finally:
            resume.set()
        running.result()


def test_export_holds_its_transitive_inputs_across_processes(
    tmp_path: Path, extraction_config: Path, concept_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = Pipeline(tmp_path, extraction_config, concept_config)
    project = WeavEHRProject(pipeline.project_path)
    for step in ("extraction", "concept"):
        pipeline.load(project, step).run()
    pool = pipeline.load(project, "sharding")
    extract = pool.extract

    # Try to reset extraction from a separate process while this export reads concepts.
    def during_export() -> None:
        writer = dedent("""
            import sys
            import pytest
            from filelock import Timeout
            from weavehr import WeavEHRProject

            project = WeavEHRProject(sys.argv[1], lock_timeout=0.1)
            with pytest.raises(Timeout):
                project.add_dataset("extraction", "testdb", "1.0", overwrite=True)
        """)
        subprocess.run([sys.executable, "-c", writer, str(pipeline.project_path)], check=True, timeout=15)
        extract()

    monkeypatch.setattr(pool, "extract", during_export)
    pool.run()
    assert pool.completion_marker.is_file()
    project.add_dataset("extraction", "testdb", "1.0", overwrite=True)
    assert not pool.completion_marker.exists()
