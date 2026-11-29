"""Persistence step implementation.

The persistence step uses an extraction configuration to determine which
source CSV columns are required and writes those columns as Parquet files.
The generated files are independent artifacts and are not used by the
extraction step.
"""

import re
from collections.abc import Iterator
from glob import has_magic
from pathlib import Path

import polars as pl
from polars.datatypes import DataTypeClass

from weavehr.logging import get_logger
from weavehr.steps.extraction.config.step import ExtractionStepConfig
from weavehr.steps.extraction.config.table import (
    BaseTableConfig,
    TableConfig,
    TableType,
)
from weavehr.steps.extraction.registry import dataset_config_registry
from weavehr.steps.extraction.step import ExtractionStep
from weavehr.storage.project import WeavEHRProject

logger = get_logger(__name__)


class PersistenceStep(ExtractionStep):
    """Persist configured source CSV columns as Parquet files."""

    _sources: dict[tuple[Path, ...], tuple[str, dict[str, DataTypeClass]]]

    @classmethod
    def load(
        cls,
        project: WeavEHRProject,
        config_path: Path,
    ) -> "PersistenceStep":
        """Load the persistence step from an extraction configuration."""
        config = ExtractionStepConfig.load(config_path)

        # extraction.yml defines name: Extraction. Use a copied configuration
        # with a distinct step name so that this step gets its own workspace.
        config = config.model_copy(update={"name": "Persistence"})

        return cls(
            project,
            config,
            dataset_config_registry,
        )

    def _required_sources(self) -> Iterator[BaseTableConfig]:
        """Persistence only consumes CSV sources, including CSV lookup tables."""
        return (source for source in super()._required_sources() if source.type in {TableType.CSV, TableType.CSVGZ})

    def _prepare_build(self) -> None:
        super()._prepare_build()
        self._sources = {}
        output_sources: dict[str, str] = {}
        for table in self._required_sources():
            paths = self._resolved_sources[table.path]
            files = tuple(p.resolve() for p in paths) if isinstance(paths, list) else (paths.resolve(),)
            if files not in self._sources:
                name = table.name if isinstance(table, TableConfig) else self._get_table_name(table.path)
                if has_magic(name):
                    raise ValueError(f"Persisted table name {name!r} for {table.path!r} contains a wildcard")
                if name in output_sources:
                    raise ValueError(
                        f"Persistence output '{name}.parquet' would be written by both "
                        f"'{output_sources[name]}' and '{table.path}'."
                    )
                output_sources[name] = table.path
                self._sources[files] = (name, {})

            _, dtypes = self._sources[files]
            for column_name, dtype in table.dtypes.items():
                if column_name in dtypes and dtypes[column_name] != dtype:
                    raise ValueError(
                        f"Conflicting dtypes for column '{column_name}' in source table '{table.path}': "
                        f"{dtypes[column_name]} and {dtype}"
                    )
                dtypes[column_name] = dtype

    def extract(self) -> None:
        """Persist the source columns selected by the extraction configuration."""
        assert self._workspace_dir is not None
        dataset = self.release
        logger.info("Persisting %s/%s (%d source files selected)", dataset.name, dataset.version, len(self._sources))
        for source_files, (table_name, dtypes) in self._sources.items():
            try:
                self._persist_table(
                    source_files=source_files,
                    table_name=table_name,
                    dtypes=dtypes,
                )
            except Exception as exc:
                exc.add_note(f"While persisting {dataset.name}/{dataset.version}/{table_name}")
                raise

    def _persist_table(
        self,
        source_files: tuple[Path, ...],
        table_name: str,
        dtypes: dict[str, DataTypeClass],
    ) -> None:
        """Persist configured source columns with their declared data types."""
        assert self._workspace_dir is not None

        if not dtypes:
            logger.warning(
                "Skipping source table '%s': no columns are configured",
                table_name,
            )
            return

        output_file = self._workspace_dir.path / f"{table_name}.parquet"
        output_file.parent.mkdir(parents=True, exist_ok=True)

        logger.debug(
            "Persisting %d configured columns from source table '%s' from %s to %s",
            len(dtypes),
            table_name,
            source_files,
            output_file,
        )

        pl.scan_csv(
            list(source_files),
            glob=False,
            schema_overrides=dtypes,
            infer_schema=False,
            low_memory=True,
        ).select(
            list(dtypes),
        ).sink_parquet(
            output_file,
        )

    @staticmethod
    def _get_table_name(table_path: str) -> str:
        """Derive an output table name from a source file path."""
        path = Path(table_path)
        filename = path.name
        if has_magic(filename):
            parent = path.parent.name
            if parent and parent != ".." and not has_magic(parent):
                return parent
            prefix = re.split(r"[*?\[]", filename, maxsplit=1)[0].rstrip(".-_")
            if prefix:
                return prefix
            raise ValueError(
                f"Cannot name persisted lookup {table_path!r}. "
                "Use a named partition directory or a literal filename prefix."
            )

        for suffix in (
            ".csv.gz",
            ".csv.bz2",
            ".csv.zip",
            ".csv",
            ".gz",
        ):
            if filename.lower().endswith(suffix):
                return filename[: -len(suffix)]

        return Path(filename).stem

    @property
    def output_path(self) -> Path:
        """The persisted source tables stay in the workspace (see `collect`)."""
        return self._project.workspace_dir_path(self._step_name, self.release.name, self.release.version)

    def collect(self) -> None:
        """Skip MEDS collection for persisted source tables."""
        logger.debug(
            "Skipping MEDS collection for step '%s'; persisted source tables remain in the workspace",
            self._step_name,
        )
