"""Extraction step implementation for converting ICU data to MEDS format.

This module implements the ExtractionStep class that orchestrates the extraction
of data from source CSV files, applies transformations via callbacks, performs
joins, and outputs MEDS-compliant Parquet files.
"""

import gc
from collections.abc import Iterator
from pathlib import Path
from stat import S_ISDIR
from typing import Callable

import polars as pl
import pyarrow as pa
import pyarrow.dataset as ds
from polars import LazyFrame

from weavehr.callbacks.interpreter import parse_expr
from weavehr.logging import get_logger
from weavehr.steps.base.step import ReleaseStep, SkipRelease
from weavehr.steps.extraction.config.event import EventConfig
from weavehr.steps.extraction.config.step import DatasetConfig, ExtractionStepConfig
from weavehr.steps.extraction.config.table import BaseTableConfig, TableConfig, TableType
from weavehr.steps.extraction.registry import dataset_config_registry
from weavehr.storage.project import WeavEHRProject

logger = get_logger(__name__)


class _ArrowScannerAdapter:
    def __init__(self, scanner: ds.Scanner):
        self._scanner = scanner
        self.schema = scanner.projected_schema

    def to_batches(self, **kwargs):
        return self._scanner.to_batches()


class ExtractionStep(ReleaseStep[ExtractionStepConfig, TableConfig, DatasetConfig]):
    """Data extraction step for transforming source ICU data to MEDS format.

    Reads CSV files specified in TableConfig objects, applies pre/post callbacks,
    performs table joins, extracts events with column mappings, and writes
    MEDS-compliant Parquet files to the workspace directory.
    """

    release_field = "data"
    _resolved_sources: dict[str, Path | list[Path]]

    @classmethod
    def load(cls, project: WeavEHRProject, config_path: Path) -> "ExtractionStep":
        """Load an extraction step from a configuration file.

        Args:
            project: The WeavEHR project to operate within
            config_path: Path to the extraction configuration YAML file

        Returns:
            An initialized ExtractionStep instance
        """
        config = ExtractionStepConfig.load(config_path)
        return cls(project, config, dataset_config_registry)

    @property
    def _tables(self) -> list[TableConfig]:
        cfg = self.release
        return self._registry.filter(cfg.name, cfg.version, includes=cfg.includes, excludes=cfg.excludes)

    def _validate_inputs(self) -> None:
        cfg = self.release
        if not self._tables:
            # Earlier runs could publish a release with no selected table definitions or data.
            if (
                self.completion_marker.is_file()
                and (self.configs_path / "step.yml").is_file()
                and not (self.configs_path / "table").exists()
                and not any(self.output_path.rglob("*.parquet"))
            ):
                self._project.invalidate_output(self._step_name, *self._scope)
            raise ValueError(
                f"No tables selected for {cfg.name}/{cfg.version}. "
                f"Check the dataset version and table filters (includes={cfg.includes}, excludes={cfg.excludes})."
            )

        if cfg.includes:
            registered = {table.identifier for table in self._registry.filter(cfg.name, cfg.version)}
            unknown = [name for name in cfg.includes if self._registry.get_identifier(name) not in registered]
            if unknown:
                raise ValueError(f"Unknown table includes for {cfg.name}/{cfg.version}: {', '.join(unknown)}")

    def _required_sources(self) -> Iterator[BaseTableConfig]:
        """Yield the source definitions read by this release, including lookup tables."""
        return (source for table in self._tables for source in (table, *table.join))

    def _prepare_build(self) -> None:
        cfg = self.release
        release = f"{cfg.name}/{cfg.version}"
        try:
            mode = cfg.path.stat().st_mode
        except FileNotFoundError as exc:
            if cfg.optional:
                raise SkipRelease(f"optional raw dataset directory is absent: {cfg.path}") from exc
            raise FileNotFoundError(f"Raw dataset directory missing for {release}: {cfg.path}") from exc
        if not S_ISDIR(mode):
            raise NotADirectoryError(f"Expected a raw dataset directory for {release}: {cfg.path}")

        source_paths = {source.path for source in self._required_sources()}
        resolved: dict[str, Path | list[Path]] = {}
        missing = []
        for source_path in sorted(source_paths):
            try:
                resolved[source_path] = self._resolve_source(source_path, cfg.path)
            except FileNotFoundError as exc:
                missing.append(str(exc))
        if missing:
            raise FileNotFoundError(f"Missing source files for {release}:\n" + "\n".join(missing))
        # Keep the partition list fixed even if a file disappears between preflight and scanning.
        self._resolved_sources = resolved

    def _snapshot(self) -> dict:
        snapshot = super()._snapshot()
        # Optionality controls this invocation and has no effect on extracted data.
        snapshot["config"][self.release_field][0].pop("optional")
        return snapshot

    def setup_config(self) -> None:
        """Snapshot the resolved tables selected for this release."""
        self._project.require_writable()
        for table in self._tables:
            table.save(self.configs_path)

    def extract(self) -> None:
        """Extract the selected tables from this release into its own workspace."""
        cfg = self.release
        tables = self._tables
        logger.info("Extracting %s/%s (%d tables selected)", cfg.name, cfg.version, len(tables))
        for table in tables:
            logger.debug("Extracting table %s/%s/%s", cfg.name, cfg.version, table.name)
            try:
                self._extract(table)
            except Exception as exc:
                exc.add_note(f"While extracting {cfg.name}/{cfg.version}/{table.name}")
                raise

    def _extract(self, table: TableConfig) -> None:
        lf = self.build_table_frame(
            table, lambda source: self._scan_source(source, self._resolved_sources[source.path])
        )

        include_event_name = (
            table.settings.include_event_name_in_code
            if table.settings.include_event_name_in_code is not None
            else self._config.config.settings.include_event_name_in_code
        )

        # Ensure output directory exists
        assert self._workspace_dir is not None
        output_data_path = self._workspace_dir.path / table.name
        output_data_path.mkdir(parents=True, exist_ok=True)

        # Events with the same name (e.g. one source column split by unit) share one output file
        event_frames: dict[str, list[LazyFrame]] = {}
        for event in table.events:
            logger.debug(
                "Processing event %s for table %s",
                event.name,
                table.name,
            )
            event_frames.setdefault(event.name, []).append(self.build_event_frame(lf, event, include_event_name))

        sinks = [
            pl.concat(frames, how="vertical").sink_parquet(output_data_path / f"{event_name}.parquet", lazy=True)
            for event_name, frames in event_frames.items()
        ]
        if table.type == TableType.PARQUET:
            # Parquet sources are cheap to re-read for each event (only the needed columns
            # and row groups). Writing all events at once would run their scans side by side,
            # which costs memory without being faster.
            for sink in sinks:
                sink.collect()
        else:
            # Writing all events in one query lets Polars parse and join the CSV once and
            # share it between the events, instead of repeating that work for every event.
            pl.collect_all(sinks)

        del lf, sinks
        gc.collect()

    @classmethod
    def build_table_frame(cls, table: TableConfig, scan: Callable[[BaseTableConfig], LazyFrame]) -> LazyFrame:
        """Build the joined and transformed frame of a table, before it is split into events.

        Args:
            table: Configuration of the table to build
            scan: Returns the raw frame of a table or join table (typed by its declared columns).
                Separated from the processing so the pipeline can be checked on empty frames.

        Returns:
            LazyFrame after table/join callbacks, filters and transformations
        """
        lf = cls._prepare_table(scan(table), table)

        for join_table in table.join:
            # Use broadcast join with small right table
            logger.debug(
                "Joining table %s with %s",
                table.name,
                join_table.path,
            )
            join_lf = cls._prepare_table(scan(join_table), join_table)

            lf = lf.join(
                join_lf,
                coalesce=True,  # Reduces memory by coalescing join keys
                **join_table.join_params,
            )

            lf = cls._apply_callbacks(
                lf,
                join_table.post_join_callbacks,
                callback_type="Post-join callback",
            )
            lf = cls._apply_filters(
                lf,
                join_table.post_join_filters,
                callback_type="Post-join filter",
            )

        lf = cls._apply_callbacks(
            lf,
            table.post_join_callbacks,
            callback_type="Table post-join callback",
        )
        lf = cls._apply_filters(
            lf,
            table.post_join_filters,
            callback_type="Table post-join filter",
        )
        return cls._apply_transformations(
            lf,
            table.transformations,
            callback_type="Table transformation",
        )

    @classmethod
    def build_event_frame(cls, lf: LazyFrame, event: EventConfig, include_event_name: bool) -> LazyFrame:
        """Map a table frame to the MEDS columns of one event.

        Args:
            lf: Table frame from `build_table_frame`
            event: Configuration of the event to extract
            include_event_name: Whether the event name becomes part of the code

        Returns:
            LazyFrame with the MEDS columns plus the event's extension columns
        """
        event_lf = lf

        event_lf = cls._apply_callbacks(
            event_lf,
            event.pre_callbacks,
            callback_type="Event pre-callback",
        )

        # Add missing columns
        if event.columns.text_value is None:
            event_lf = event_lf.with_columns(pl.lit(None, dtype=pl.String).alias("text_value"))
        if event.columns.numeric_value is None:
            event_lf = event_lf.with_columns(pl.lit(None, dtype=pl.Float32).alias("numeric_value"))

        # Rename columns
        columns = event.columns.model_dump()
        extension = columns.pop("extension")
        columns.pop("code", None)

        for col_name, col_expr in columns.items():
            if col_expr is not None:
                event_lf = event_lf.with_columns(
                    cls._parse_expr(
                        event_lf,
                        col_expr,
                        callback_type="Event column mapping",
                    ).alias(col_name)
                )

        for col_name, col_expr in extension.items():
            if col_expr is not None:
                event_lf = event_lf.with_columns(
                    cls._parse_expr(
                        event_lf,
                        col_expr,
                        callback_type="Event extension mapping",
                    ).alias(col_name)
                )

        # Create code column.
        #
        # Event-specific code structure:
        # code_prefix // [event_name //] columns.code // code_suffix
        #
        # The event name is included by default and can be disabled through
        # the global extraction settings or a table-specific override.
        code_expr = cls._build_code_expr(event_lf, event, include_event_name)

        # Add constructed MEDS code column
        event_lf = event_lf.with_columns(code_expr)

        # Apply event callbacks
        event_lf = cls._apply_callbacks(
            event_lf,
            event.callbacks,
            callback_type="Event callback",
        )

        event_lf = cls._apply_filters(
            event_lf,
            event.filters,
            callback_type="Event filter",
        )

        event_lf = cls._apply_transformations(
            event_lf,
            event.transformations,
            callback_type="Event transformation",
        )

        # Reorder columns
        event_lf = event_lf.select(
            [
                pl.col("subject_id").cast(pl.Int64),
                pl.col("time").cast(pl.Datetime(time_unit="us")),
                pl.col("code").cast(pl.String),
                pl.col("numeric_value").cast(pl.Float32, strict=False),
                pl.col("text_value").cast(pl.String),
            ]
            + [pl.col(col) for col in event.columns.extension.keys()]
        )

        event_lf = cls._apply_filters(
            event_lf,
            event.output_filters,
            callback_type="Event output filter",
        )

        return event_lf

    @staticmethod
    def _resolve_source(source_path: str, path: Path) -> Path | list[Path]:
        """Resolve a table path to a concrete source for Polars scanners.

        A plain path must point at a single existing file. A path containing a
        glob character (``*``, ``?`` or ``[``) is expanded relative to the
        dataset root, which supports datasets distributed as many partitioned
        files (e.g. HiRID's ``observation_tables/parquet/part-*.parquet``).
        Both ``scan_parquet`` and ``scan_csv`` accept the resulting list.
        """
        if any(char in source_path for char in "*?["):
            matches = sorted(candidate for candidate in path.glob(source_path) if candidate.is_file())
            if not matches:
                raise FileNotFoundError(f"no files match ({path / source_path})")
            return matches

        file_path = path / source_path
        if not file_path.is_file():
            raise FileNotFoundError(f"file not found ({file_path})")
        return file_path

    @classmethod
    def _scan_table(cls, table: BaseTableConfig, path: Path) -> pl.LazyFrame:
        """Scan a table from Parquet or CSV, restricted and cast to its declared columns.

        Args:
            table: Configuration for the table to read
            path: Base path to the data directory

        Returns:
            LazyFrame with the transformed table data
        """
        return cls._scan_source(table, cls._resolve_source(table.path, path))

    @staticmethod
    def _scan_source(table: BaseTableConfig, source: Path | list[Path]) -> pl.LazyFrame:
        """Read the previously resolved source files using the declared schema."""
        if table.type == TableType.PARQUET:
            sources = [source] if isinstance(source, Path) else source
            arrow_dataset = ds.dataset(sources, format="parquet")

            required_columns = list(table.dtypes.keys())

            decimal256_columns = {
                field.name
                for field in arrow_dataset.schema
                if field.name in required_columns and pa.types.is_decimal256(field.type)
            }

            if decimal256_columns:
                logger.debug(
                    "Reading Parquet with PyArrow fallback for Decimal256 columns: %s",
                    sorted(decimal256_columns),
                )

                columns = {
                    name: (ds.field(name).cast(pa.float64()) if name in decimal256_columns else ds.field(name))
                    for name in required_columns
                }

                scanner = arrow_dataset.scanner(columns=columns)
                lf = pl.scan_pyarrow_dataset(_ArrowScannerAdapter(scanner))
            else:
                lf = pl.scan_parquet(source, glob=False)
                lf = lf.select(required_columns)

            # Parquet carries its own schema, so cast the non-temporal columns to
            # the declared dtypes. Datetime columns ("datetime" maps to String)
            # are handled below to support both native timestamps and strings.
            casts = [pl.col(col.name).cast(col.dtype, strict=False) for col in table.columns if col.type != "datetime"]
            if casts:
                lf = lf.with_columns(casts)
        else:
            lf = pl.scan_csv(
                source,
                glob=False,
                schema_overrides=table.dtypes,
                infer_schema=False,
                low_memory=True,
            )
            lf = lf.select(table.dtypes.keys())

        return lf

    @classmethod
    def _prepare_table(cls, lf: LazyFrame, table: BaseTableConfig) -> pl.LazyFrame:
        """Apply pre-callbacks, pre-filters, datetime conversion, callbacks and filters to a scanned table.

        Args:
            lf: Frame from `_scan_table`
            table: Configuration for the table

        Returns:
            LazyFrame with the transformed table data
        """
        lf = cls._apply_callbacks(
            lf,
            table.pre_callbacks,
            callback_type="Table pre-callback",
        )
        lf = cls._apply_filters(
            lf,
            table.pre_filters,
            callback_type="Table pre-filter",
        )

        datetime_cols = [col for col in table.columns if col.type == "datetime"]
        if datetime_cols:
            # CSV reads datetimes as strings; Parquet may store them either as
            # native temporal types or as strings, so branch on the actual dtype.
            schema = lf.collect_schema()
            for col in datetime_cols:
                if schema.get(col.name) == pl.String:
                    lf = lf.with_columns(pl.col(col.name).str.to_datetime(**col.params).alias(col.name))
                else:
                    lf = lf.with_columns(pl.col(col.name).cast(pl.Datetime("us"), strict=False).alias(col.name))

        lf = cls._apply_callbacks(
            lf,
            table.callbacks,
            callback_type="Table callback",
        )
        lf = cls._apply_filters(
            lf,
            table.filters,
            callback_type="Table filter",
        )

        return lf

    @classmethod
    def _build_code_expr(
        cls,
        lf: LazyFrame,
        event: EventConfig,
        include_event_name: bool,
    ) -> pl.Expr:
        """Build the MEDS code expression for an event.

        The final event-specific code is built as:

            code_prefix // [event_name //] columns.code // code_suffix

        Whether the event name is included is controlled by the global
        extraction-step setting. A table-specific setting may override it.
        """

        prefix_parts = [
            cls._parse_expr(
                lf,
                expr,
                callback_type="Event code prefix",
            )
            for expr in event.code_prefix
        ]

        event_code_parts = [
            cls._parse_expr(
                lf,
                expr,
                callback_type="Event code part",
            )
            for expr in event.columns.code
        ]

        suffix_parts = [
            cls._parse_expr(
                lf,
                expr,
                callback_type="Event code suffix",
            )
            for expr in event.code_suffix
        ]

        code_parts = list(prefix_parts)

        if include_event_name:
            event_name = pl.lit(event.name, dtype=pl.String)

            # Avoid duplicating the event name when it is already the first
            # configured code component. Prefix components are intentionally
            # ignored here because they precede the event name.
            if event_code_parts:
                first_event_code_part = event_code_parts[0].cast(pl.String)
                event_name = (
                    pl.when(first_event_code_part == event.name)
                    .then(pl.lit(None, dtype=pl.String))
                    .otherwise(event_name)
                )

            code_parts.append(event_name)

        code_parts.extend(event_code_parts)
        code_parts.extend(suffix_parts)
        if len(code_parts) == 1:
            return code_parts[0].cast(pl.String).alias("code")

        return pl.concat_str(
            [expr.cast(pl.String) for expr in code_parts],
            separator="//",
            ignore_nulls=True,
        ).alias("code")

    @staticmethod
    def _parse_expr(lf: LazyFrame, expr: str, callback_type: str) -> pl.Expr:
        """Parse a configured expression and validate that it returns a Polars expression."""
        result = parse_expr(lf, expr)

        if not isinstance(result, pl.Expr):
            raise TypeError(f"{callback_type} {expr!r} must return a Polars Expr, got {type(result).__name__}")

        return result

    @classmethod
    def _apply_callbacks(
        cls,
        lf: LazyFrame,
        callbacks: list[str],
        callback_type: str,
    ) -> LazyFrame:
        """Apply expression callbacks with LazyFrame.with_columns."""
        for expr in callbacks:
            lf = lf.with_columns(
                cls._parse_expr(
                    lf,
                    expr,
                    callback_type=callback_type,
                )
            )

        return lf

    @classmethod
    def _apply_filters(
        cls,
        lf: LazyFrame,
        filters: list[str],
        callback_type: str,
    ) -> LazyFrame:
        """Apply expression filters with LazyFrame.filter."""
        for expr in filters:
            lf = lf.filter(
                cls._parse_expr(
                    lf,
                    expr,
                    callback_type=callback_type,
                )
            )

        return lf

    @staticmethod
    def _apply_transformations(
        lf: LazyFrame,
        transformations: list[str],
        callback_type: str,
    ) -> LazyFrame:
        """Apply frame transformations that return LazyFrame objects."""
        for expr in transformations:
            result = parse_expr(lf, expr)

            if not isinstance(result, LazyFrame):
                raise TypeError(f"{callback_type} {expr!r} must return a LazyFrame, got {type(result).__name__}")

            lf = result

        return lf
