"""Extract and harmonise raw ICU data into MEDS Parquet files."""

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


_BUILD_EPILOG = """\
examples:
  %(prog)s project mimic-iv/3.1=/data/mimic
  %(prog)s project mimic-iv/3.1=/data/mimic eicu-crd/2.0=/data/eicu
  %(prog)s project my-icu/1.0=/data/local --config-root ./configs

MEDS Parquet output per release:
  PROJECT/datasets/NAME/VERSION/extraction/  Native events
  PROJECT/datasets/NAME/VERSION/concept/     Harmonised concepts

dataset names and versions:
  https://github.com/aidh-ms/WeavEHR/tree/main/configs/datasets"""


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
    """Parse `NAME/VERSION=RAW_DIR`."""
    dataset, _, path = value.partition("=")
    name, _, version = dataset.partition("/")
    if not (name and version and path):
        raise argparse.ArgumentTypeError(f"invalid release {value!r}. See 'weavehr build --help' for examples.")
    # dataset names are lower case, as step configs make them; the shell does not expand `~` after `mimic-iv/3.1=`
    return name.lower(), version, Path(path).expanduser()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="weavehr",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "example:\n"
            "  %(prog)s build project mimic-iv-demo/2.2=/data/demo\n\n"
            "Run 'weavehr build --help' for options and more examples."
        ),
    )
    commands = parser.add_subparsers(title="commands", dest="command", required=True)
    build_parser = commands.add_parser(
        "build",
        help="create or update a project from one or more dataset releases",
        description=(
            "Extract native events and harmonise all mapped clinical concepts.\n"
            "WeavEHR reuses completed releases by default."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_BUILD_EPILOG,
    )
    build_parser.add_argument("project", type=Path, metavar="PROJECT", help="Output directory to create or reuse.")
    build_parser.add_argument(
        "releases",
        type=release,
        nargs="+",
        metavar="NAME/VERSION=RAW_DIR",
        help=(
            "Give one argument per release. NAME/VERSION selects the dataset configuration. "
            "RAW_DIR contains the raw tables (for MIMIC-IV, the parent of hosp/ and icu/). "
            "Missing tables are skipped with a warning."
        ),
    )
    build_parser.add_argument(
        "--config-root",
        type=Path,
        action="append",
        default=[],
        metavar="DIR",
        help=(
            "Search DIR/datasets/ and DIR/concepts/ before the bundled configurations. "
            "Repeat in priority order, highest first."
        ),
    )
    build_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Rebuild only the listed releases. Use this after changing raw files or mappings.",
    )
    args = parser.parse_args(argv)

    configure_logging(level="INFO")
    build(args.project, args.releases, config_roots=args.config_root, overwrite=args.overwrite)
