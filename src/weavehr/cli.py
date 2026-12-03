"""The `weavehr` command: build a WeavEHR project from the raw files of dataset releases."""

import argparse
from collections.abc import Sequence
from pathlib import Path

from weavehr.logging import configure_logging
from weavehr.steps.concept.config.step import ConceptStepConfig
from weavehr.steps.concept.registry import concept_config_registry
from weavehr.steps.concept.step import ConceptStep
from weavehr.steps.extraction.config.step import ExtractionStepConfig
from weavehr.steps.extraction.registry import dataset_config_registry
from weavehr.steps.extraction.step import ExtractionStep
from weavehr.storage.project import WeavEHRProject
from weavehr.utils.loader import load_configs


Release = tuple[str, str, Path]
"""A dataset release: name, version and the directory with its raw files."""


def build(
    project: Path, releases: Sequence[Release], *, config_roots: Sequence[Path] = (), overwrite: bool = False
) -> None:
    """Extract dataset releases into `project` and build all concepts mapped for them.

    The steps are named Extraction and Concept, as in the user guide's step configs. The bundled configurations are
    loaded, preceded by `config_roots` (see `load_configs`). Completed releases are skipped unless `overwrite` is set.
    """
    for name, version, path in releases:
        # extraction skips a table whose file is missing, so a mistyped directory would complete an empty release
        if not path.is_dir():
            raise FileNotFoundError(f"Raw files path {path} of {name}/{version} is not a directory")
    load_configs(custom_config_path=list(config_roots), dataset_filter=sorted({name for name, _, _ in releases}))
    data = [{"name": name, "version": version, "path": str(path.resolve())} for name, version, path in releases]
    mappings = [{"name": name, "version": version} for name, version, _ in releases]
    extraction = ExtractionStepConfig(name="Extraction", version="1.0.0", overwrite=overwrite, config={"data": data})
    # rebuilding an extraction invalidates its concepts, so the concept step needs no overwrite of its own
    concept = ConceptStepConfig(
        name="Concept", version="1.0.0", config={"extraction_step": "Extraction", "mapping_configs": mappings}
    )
    with WeavEHRProject(project) as weavehr_project:
        ExtractionStep(weavehr_project, extraction, dataset_config_registry).run()
        ConceptStep(weavehr_project, concept, concept_config_registry).run()


def release(value: str) -> Release:
    """Parse `<name>/<version>=<raw files>`."""
    dataset, _, path = value.partition("=")
    name, _, version = dataset.partition("/")
    if not (name and version and path):
        raise argparse.ArgumentTypeError(f"expected <name>/<version>=<raw files>, got {value!r}")
    # dataset names are lower case, as step configs make them; the shell does not expand `~` after `mimic-iv/3.1=`
    return name.lower(), version, Path(path).expanduser()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="weavehr", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build_parser = commands.add_parser("build", help="extract dataset releases and build their concepts")
    build_parser.add_argument("project", type=Path, help="project directory, created if missing")
    build_parser.add_argument(
        "releases",
        type=release,
        nargs="+",
        metavar="NAME/VERSION=RAW",
        help="a dataset release and the directory with its raw files, e.g. mimic-iv/3.1=/data/mimiciv/3.1",
    )
    build_parser.add_argument(
        "--config-root",
        type=Path,
        action="append",
        default=[],
        help="additional configuration root with the layout of the bundled configs/ (repeatable)",
    )
    build_parser.add_argument("--overwrite", action="store_true", help="rebuild releases that have already completed")
    args = parser.parse_args(argv)

    configure_logging(level="INFO")
    build(args.project, args.releases, config_roots=args.config_root, overwrite=args.overwrite)
