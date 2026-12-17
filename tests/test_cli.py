"""The `weavehr build` command: a build of a small custom dataset end to end, and its arguments."""

import shlex
from collections.abc import Iterator
from pathlib import Path

import pytest

from weavehr import cli, scan_events
from weavehr.config import inheritance
from weavehr.steps.concept.registry import concept_config_registry
from weavehr.steps.extraction.registry import dataset_config_registry
from weavehr.utils import loader

VITALS_TABLE = """\
path: vitals.csv
columns:
  - name: subject_id
    type: int64
  - name: charttime
    type: datetime
    params:
      format: "%Y-%m-%d %H:%M:%S"
  - name: heart_rate
    type: float32
event_defaults:
  subject_id: col(subject_id)
events:
  - name: VITAL
    columns:
      time: col(charttime)
      code:
        - const(hr)
      numeric_value: col(heart_rate)
"""

HEART_RATE_MAPPING = """\
type: simple
mappings:
  - pattern:
      table: vitals
      event: VITAL
      code: ^VITAL//hr$
    columns:
      numeric_value: col(numeric_value)
"""


@pytest.fixture(autouse=True)
def clean_loader(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start with empty registries and the configs not yet loaded, as `load_configs` loads once per process."""
    monkeypatch.setattr(loader, "_loaded", False)
    monkeypatch.setattr(inheritance, "_search_roots", [])
    dataset_config_registry.clear()
    concept_config_registry.clear()
    yield
    dataset_config_registry.clear()
    concept_config_registry.clear()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_build_extracts_releases_and_builds_their_concepts(tmp_path: Path) -> None:
    root, project = tmp_path / "configs", tmp_path / "project"
    heart_rates = {"custom-ds": [80, 95], "other-ds": [60]}
    releases = []
    for dataset, values in heart_rates.items():
        write(root / f"datasets/{dataset}/1.0/tables/vitals.yml", VITALS_TABLE)
        write(root / f"datasets/{dataset}/1.0/mappings/heart_rate.yml", HEART_RATE_MAPPING)
        rows = "".join(f"1,2024-01-01 {8 + i:02d}:00:00,{value}\n" for i, value in enumerate(values))
        write(tmp_path / dataset / "vitals.csv", "subject_id,charttime,heart_rate\n" + rows)
        releases.append((dataset, "1.0", tmp_path / dataset))

    cli.build(project, releases, config_roots=[root])

    for dataset, values in heart_rates.items():
        heart_rate = scan_events(project, "heart_rate", dataset=f"{dataset}/1.0").collect().sort("time")
        assert heart_rate["numeric_value"].to_list() == values

    workspace = project / "workspace"
    assert not list(workspace.iterdir())

    # Old scaffolding is cleaned on reuse without rebuilding completed outputs
    # or touching other workspaces or non-empty directories.
    old = workspace / "datasets" / "custom-ds" / "1.0"
    (old / "extraction" / "vitals" / "empty").mkdir(parents=True)
    (old / "concept" / "heart_rate" / "empty").mkdir(parents=True)
    retained = old / "concept" / "scratch" / "keep.txt"
    write(retained, "keep")
    sibling = workspace / "datasets" / "unselected" / "1.0" / "extraction" / "empty"
    sibling.mkdir(parents=True)
    published = {path: path.stat().st_mtime_ns for path in (project / "datasets").rglob("*") if path.is_file()}

    cli.build(project, releases, config_roots=[root])

    assert not (old / "extraction").exists()
    assert not (old / "concept" / "heart_rate").exists()
    assert retained.read_text() == "keep"
    assert sibling.is_dir()
    assert {path: path.stat().st_mtime_ns for path in published} == published

    # A completed release keeps its output until it is overwritten.
    write(tmp_path / "other-ds" / "vitals.csv", "subject_id,charttime,heart_rate\n1,2024-01-01 08:00:00,70\n")
    for overwrite, values in ((False, [60]), (True, [70])):
        cli.build(project, releases, config_roots=[root], overwrite=overwrite)
        heart_rate = scan_events(project, "heart_rate", dataset="other-ds/1.0").collect()
        assert heart_rate["numeric_value"].to_list() == values


def test_build_needs_the_directory_with_the_raw_files(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="custom-ds/1.0"):
        cli.build(tmp_path / "project", [("custom-ds", "1.0", tmp_path / "missing")])
    assert not (tmp_path / "project").exists()


def test_release_lowercases_the_name_and_expands_the_home_directory() -> None:
    assert cli.release("MIMIC-IV/3.1=~/raw") == ("mimic-iv", "3.1", Path.home() / "raw")


@pytest.mark.parametrize(
    ("argv", "hint"), [(["--help"], "weavehr build --help"), (["build", "--help"], "NAME/VERSION=RAW_DIR")]
)
def test_help_shows_valid_build_examples(
    argv: list[str], hint: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert hint in help_text

    # Check the displayed commands with the real parser, without accessing any raw data.
    examples = [shlex.split(line) for line in help_text.splitlines() if line.strip().startswith("weavehr build ")]
    assert examples
    monkeypatch.setattr(cli, "configure_logging", lambda **kwargs: None)
    monkeypatch.setattr(cli, "build", lambda *args, **kwargs: None)
    for example in examples:
        cli.main(example[1:])


def test_main_passes_the_build_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    monkeypatch.setattr(cli, "configure_logging", lambda **kwargs: None)
    monkeypatch.setattr(cli, "build", lambda *args, **kwargs: calls.append((args, kwargs)))

    cli.main(
        [
            "build",
            "proj",
            "mimic-iv/3.1=raw/mimic",
            "eicu-crd/2.0=raw/eicu",
            "--config-root",
            "a",
            "--config-root",
            "b",
            "--overwrite",
        ]
    )

    releases = [("mimic-iv", "3.1", Path("raw/mimic")), ("eicu-crd", "2.0", Path("raw/eicu"))]
    assert calls == [((Path("proj"), releases), {"config_roots": [Path("a"), Path("b")], "overwrite": True})]


@pytest.mark.parametrize(
    "releases", [[], ["mimic-iv=raw"], ["/3.1=raw"], ["mimic-iv/=raw"], ["mimic-iv/3.1"], ["mimic-iv/3.1="]]
)
def test_main_needs_releases_with_version_and_raw_files(monkeypatch: pytest.MonkeyPatch, releases: list[str]) -> None:
    monkeypatch.setattr(cli, "build", lambda *args, **kwargs: pytest.fail("build ran"))
    with pytest.raises(SystemExit):
        cli.main(["build", "proj", *releases])
