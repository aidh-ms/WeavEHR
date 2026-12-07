"""Sharding step implementation.

The sharding step takes the long-format output of a concept step or of an
extraction step and rewrites it into subject-oriented Parquet shard files. It
deliberately keeps the output long-format; wide exports such as YAIB belong in
separate export/adapter tooling.

Input files are selected by release (name or ``name/version``) and, depending on
the input, by concept or by extraction table and event. Each shard holds the core
MEDS columns, a ``dataset`` provenance column, a ``subject_namespace`` column and
the configured extension columns, in that order.

Subjects are identified by ``(subject_namespace, subject_id)``. The namespace is
the dataset name, so identical subject IDs from different datasets stay distinct,
unless the dataset belongs to a configured subject group: then it is the group's
name, and a subject ID that occurs in several members of the group is one subject.
When several versions of one dataset are explicitly requested, that dataset's
labels and namespaces are qualified by version to keep overlapping IDs separate.
Rows are sorted by subject namespace, subject, time, dataset and code, so the rows
of a grouped subject from different datasets are interleaved in time, and then by
every remaining output column, so the same input always gives the same rows in
the same order.
Without subject groups the namespace equals the dataset and shard contents and
order are the same as when keying by ``(dataset, subject_id)``.
"""

from collections import Counter
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

import polars as pl
from pydantic import ValidationError

from weavehr.logging import get_logger
from weavehr.steps.base.step import ConfigurableBaseStep
from weavehr.steps.sharding.config.sharding import ShardingConfig
from weavehr.steps.sharding.config.step import (
    DATASET_COLUMN,
    NAMESPACE_COLUMN,
    SHARD_COLUMN,
    ShardingStepConfig,
    SubjectGroupConfig,
)
from weavehr.steps.sharding.groups import subject_namespaces, validate_subject_groups
from weavehr.steps.sharding.registry import sharding_config_registry
from weavehr.storage.events import (
    InputFile,
    concept_input_files,
    extension_column_dtypes,
    extraction_input_files,
    is_concept_identifier,
    matching_concept_files,
    scan_event_file,
    split_dataset,
)
from weavehr.storage.project import WeavEHRProject

logger = get_logger(__name__)

SUBJECT_KEY = [NAMESPACE_COLUMN, "subject_id"]
"""Columns identifying a subject.

Subject IDs are only unique within a subject namespace: the dataset, or the subject
group whose members share one subject-ID space.
"""

SORT_KEY = [*SUBJECT_KEY, "time", DATASET_COLUMN, "code"]
"""Leading columns of the row order within a shard.

Time comes before dataset so that the rows of a subject from the members of a
subject group are interleaved in time rather than placed one dataset after the
other. Nulls sort first in these columns, so a subject's events without time come
before its timed events. Rows equal on these columns are ordered by
``TIE_BREAK_COLUMNS`` and the extension columns (see ``ShardingStep._sort_rows``).
"""

TIE_BREAK_COLUMNS = ["numeric_value", "text_value"]
"""Output columns after ``SORT_KEY`` that order rows equal on it, before the extension columns.

A parallel sort places rows equal on its key in any order, so without these a
rerun on the same input could write the same rows in a different order.
"""

SHARD_ROW_GROUP_SIZE = 100_000
"""Rows per Parquet row group of a shard file; only a file's last row group is smaller.

Without a fixed size the streaming Parquet sink ends a row group wherever its
threads happen to hand over their batches, so a rerun on the same input writes the
same rows into row groups of other sizes and the file differs byte for byte. With
fixed boundaries the same input gives byte-identical shard files (with the same
Polars version, which the files record as their writer).
"""


class ShardingStep(ConfigurableBaseStep[ShardingStepConfig, ShardingConfig]):
    """Create subject-oriented long-format shards from concept or extraction Parquet files."""

    _run_releases: dict[tuple[str, str], str] | None = None

    @classmethod
    def load(cls, project: WeavEHRProject, config_path: Path) -> "ShardingStep":
        """Load a sharding step from a YAML configuration file."""
        config = ShardingStepConfig.load(config_path)
        return cls(project, config, sharding_config_registry)

    @property
    def _input_step(self) -> str:
        config = self._config.config
        step = config.concept_step or config.extraction_step
        assert step is not None
        return step

    def _previous_releases(self) -> list[tuple[str, str]]:
        """Use the export's recorded releases to resolve short selectors on a later run."""
        snapshot = self._read_snapshot()
        if snapshot is None:
            return []
        try:
            saved = ShardingStepConfig.model_validate(snapshot).config
        except ValidationError:
            return []
        source = saved.concept_step if self._config.config.concept_step is not None else saved.extraction_step
        if source is None or source.lower() != self._input_step.lower():
            return []
        return [split_dataset(selector) for selector in saved.datasets if "/" in selector]

    def _selected_releases(self) -> dict[tuple[str, str], str]:
        """Keep the input releases fixed from lock acquisition to publication."""
        if self._run_releases is not None:
            return self._run_releases
        available = self._project.completed_releases(self._input_step)
        previous = self._previous_releases()
        selectors = self._config.config.datasets or sorted({name for name, _ in available + previous})
        if not selectors:
            raise FileNotFoundError(f"Step '{self._input_step}' has no completed output")
        choices = ", ".join("/".join(release) for release in available) or "(none)"
        selected: set[tuple[str, str]] = set()
        for selector in selectors:
            name, version = split_dataset(selector)
            if not version:
                # A second release must never silently change the subjects in an existing export.
                versions = [v for d, v in previous if d == name] or [v for d, v in available if d == name]
                if not versions:
                    raise FileNotFoundError(
                        f"Step '{self._input_step}' has no completed output for '{selector}'. Available releases: {choices}"
                    )
                if len(versions) != 1:
                    raise ValueError(
                        f"Multiple completed releases for '{name}'. Select one version in 'datasets'. "
                        f"Available releases: {choices}"
                    )
                version = versions[0]
            selected.add((name, version))
        counts = Counter(name for name, _ in selected)
        for name, count in counts.items():
            if count == 1:
                continue
            if not self._config.config.allow_multiple_versions:
                raise ValueError(
                    f"Select one version of '{name}' or explicitly set 'allow_multiple_versions: true'. "
                    f"Available releases: {choices}"
                )
            if any(split_dataset(selector) == (name, "") for selector in selectors):
                raise ValueError(
                    f"List each version of '{name}' explicitly in 'datasets'. Available releases: {choices}"
                )
            if any(name in group.datasets for group in self._config.config.subject_groups):
                raise ValueError(f"Multiple releases of '{name}' cannot belong to a subject group")
        return {release: "/".join(release) if counts[release[0]] > 1 else release[0] for release in sorted(selected)}

    def _snapshot(self) -> dict:
        snapshot = super()._snapshot()
        snapshot["config"]["datasets"] = ["/".join(release) for release in self._selected_releases()]
        return snapshot

    @contextmanager
    def _select_inputs(self) -> Generator[list[Path]]:
        self._run_releases = self._selected_releases()
        try:
            yield self.input_markers
        finally:
            self._run_releases = None

    @property
    def input_markers(self) -> list[Path]:
        releases = self._selected_releases()
        return [self._project.completion_marker(self._input_step, name, version) for name, version in releases]

    def extract(self) -> None:
        """Build subject-oriented shard files from the selected input files.

        Every check that depends on the input (completed releases, file layout,
        event selection, subject groups, extension columns) runs before the first
        shard is written, so a misconfigured run fails without partial output.

        Raises:
            FileNotFoundError: If a selected concept or extraction release has no completed run
            ValueError: If the input or the selection violates a rule of the
                sharding configuration
        """
        assert self._workspace_dir is not None
        config = self._config.config

        self._progress.detail = "Selecting input files"
        releases = self._selected_releases()
        discover = concept_input_files if config.concept_step is not None else extraction_input_files
        input_files = [
            file
            for name, version in releases
            for file in discover(
                self._project.completed_dataset(self._input_step, name, version).data_path, name, version
            )
        ]
        selected_files = self._select_input_files(input_files)
        datasets = [releases[f.dataset, f.version] for f in selected_files]
        validate_subject_groups(
            config.subject_groups,
            {label: f.version for label, f in zip(datasets, selected_files, strict=True)},
            config.config_roots,
        )

        files = [input_file.path for input_file in selected_files]
        extension_dtypes = extension_column_dtypes(selected_files, config.extension_columns)

        if not selected_files:
            logger.warning("Skipping sharding step: no input files selected from %s", self._input_step)
            return

        namespaces = subject_namespaces(config.subject_groups)

        # Subjects are keyed by (subject_namespace, subject_id): identical subject IDs from
        # different datasets are distinct subjects and must never be merged into one, unless
        # a subject group declares that its members share one subject-ID space.
        self._progress.detail = f"Identifying subjects in {len(files)} files"
        subject_keys = self._subject_keys(files, datasets=datasets, namespaces=namespaces)
        if subject_keys.is_empty():
            logger.warning("Skipping sharding step: no subjects found in selected input files")
            return

        shard_count = (subject_keys.height + config.subjects_per_shard - 1) // config.subjects_per_shard
        logger.info(
            "Writing shards (input files: %d, subjects: %d, shards: %d)", len(files), subject_keys.height, shard_count
        )

        # Assign every event its shard via a join and execute all shard sinks together, so the
        # shared scan and join are evaluated once instead of once per shard.
        lf = self._scan_core_columns(
            files, datasets=datasets, namespaces=namespaces, extension_columns=extension_dtypes
        ).join(subject_keys.lazy(), on=SUBJECT_KEY, how="inner")
        sinks = [
            self._sort_rows(
                lf.filter(pl.col(SHARD_COLUMN) == shard_idx).drop(SHARD_COLUMN), extension_dtypes
            ).sink_parquet(
                self._workspace_dir.path / self._shard_file_name(shard_idx),
                row_group_size=SHARD_ROW_GROUP_SIZE,
                mkdir=True,
                lazy=True,
            )
            for shard_idx in range(shard_count)
        ]
        self._progress.detail = f"Writing {shard_count} shards for {subject_keys.height} subjects"
        pl.collect_all(sinks, engine="streaming")

    def _select_input_files(self, selected: list[InputFile]) -> list[InputFile]:
        """Apply concept or event filters within the selected releases.

        Raises:
            ValueError: If an exact concept identifier or an entry in ``events`` or
                ``exclude_events`` matches no file in the selected releases.
        """
        config = self._config.config
        if config.concepts:
            paths = set()
            for selector in config.concepts:
                matches = matching_concept_files(selected, selector)
                if not matches and is_concept_identifier(selector):
                    raise ValueError(f"concepts entry {selector!r} matches no concept file of the selected input")
                paths.update(f.path for f in matches)
            selected = [f for f in selected if f.path in paths]

        return self._select_events(selected)

    def _select_events(self, input_files: list[InputFile]) -> list[InputFile]:
        """Keep the extraction files named by ``events`` and drop those named by ``exclude_events``.

        Both lists are checked against the files left by the dataset filter. An entry that
        matches none of them fails: a mistyped exclusion would silently keep an event and a
        mistyped inclusion would silently drop one.

        Raises:
            ValueError: If an entry matches no file
        """
        config = self._config.config
        for field_name, entries in (("events", config.events), ("exclude_events", config.exclude_events)):
            for entry in entries:
                if not any(f.matches_event(entry) for f in input_files):
                    raise ValueError(self._unmatched_event_entry_message(field_name, entry, input_files))

        selected = input_files
        if config.events:
            selected = [f for f in selected if any(f.matches_event(entry) for entry in config.events)]
        if config.exclude_events:
            selected = [f for f in selected if not any(f.matches_event(entry) for entry in config.exclude_events)]
        return selected

    @staticmethod
    def _unmatched_event_entry_message(field_name: str, entry: str, input_files: list[InputFile]) -> str:
        """Describe an unmatched selection entry together with the names that do exist at its level."""
        dataset, table, *_ = entry.split("/")
        message = f"{field_name} entry '{entry}' matches no event file of the selected input"
        events = sorted({f.event for f in input_files if f.dataset == dataset and f.table == table and f.event})
        if events:
            return f"{message}; events of {dataset}/{table}: {events}"
        tables = sorted({f.table for f in input_files if f.dataset == dataset and f.table})
        if tables:
            return f"{message}; tables of {dataset}: {tables}"
        return f"{message}; selected datasets: {sorted({f.dataset for f in input_files})}"

    def _subject_keys(
        self,
        files: list[Path],
        *,
        datasets: Sequence[str],
        namespaces: Mapping[str, str],
    ) -> pl.DataFrame:
        """Collect the selected (subject_namespace, subject_id) keys and assign each one a shard index.

        Keys are ordered by subject namespace, then subject ID, and split into consecutive
        chunks of ``subjects_per_shard`` subjects. The ``subjects`` filter applies in every
        namespace; in a subject group an ID selects the subject in all members.

        Args:
            files: The selected input files
            datasets: Dataset name of each file
            namespaces: Subject namespace of every grouped dataset

        Returns:
            One row per subject key with its shard index
        """
        lfs = [
            pl.scan_parquet(file_path, glob=False).select(
                self._namespace_column(dataset, namespaces),
                pl.lit(dataset, dtype=pl.String).alias(DATASET_COLUMN),
                pl.col("subject_id").cast(pl.Int64),
            )
            for file_path, dataset in zip(files, datasets, strict=True)
        ]
        lf = pl.concat(lfs, how="vertical").unique()

        configured_subjects = self._config.config.subjects
        if configured_subjects:
            lf = lf.filter(pl.col("subject_id").is_in(configured_subjects))

        keys_per_dataset = lf.collect(engine="streaming")
        self._log_group_overlap(keys_per_dataset, self._config.config.subject_groups)

        return (
            keys_per_dataset.select(SUBJECT_KEY)
            .unique()
            .sort(SUBJECT_KEY)
            .with_row_index(SHARD_COLUMN)
            .with_columns(pl.col(SHARD_COLUMN) // self._config.config.subjects_per_shard)
        )

    @staticmethod
    def _log_group_overlap(keys_per_dataset: pl.DataFrame, groups: Sequence[SubjectGroupConfig]) -> None:
        """Log per subject group how many subjects each member has and how many occur in several members.

        Members need not share any subject (subjects found in one member only are kept), so the
        overlap is reported rather than checked.
        """
        for group in groups:
            members = keys_per_dataset.filter(pl.col(NAMESPACE_COLUMN) == group.name)
            per_member = {
                dataset: members.filter(pl.col(DATASET_COLUMN) == dataset).height for dataset in group.datasets
            }
            shared = members.group_by("subject_id").len().filter(pl.col("len") > 1).height
            logger.info(
                "Subject group '%s': subjects per member %s, %d subject(s) in more than one member",
                group.name,
                per_member,
                shared,
            )

    @classmethod
    def _scan_core_columns(
        cls,
        files: list[Path],
        *,
        datasets: Sequence[str],
        namespaces: Mapping[str, str] | None = None,
        extension_columns: Mapping[str, pl.DataType] | None = None,
    ) -> pl.LazyFrame:
        """Scan the selected input files into the shard columns.

        The core MEDS columns are cast to their MEDS dtypes for every input, followed by
        ``dataset``, ``subject_namespace`` and the extension columns.

        Args:
            files: The selected input files
            datasets: Source dataset of each selected input file
            namespaces: Subject namespace of every grouped dataset; other datasets are
                their own namespace
            extension_columns: Extension columns with their shard dtype; files without a
                column get nulls of that dtype

        Returns:
            The concatenated scan of all files
        """
        namespaces = namespaces or {}
        extension_columns = extension_columns or {}

        return pl.concat(
            [
                scan_event_file(
                    file_path,
                    extension_columns,
                    pl.lit(dataset, dtype=pl.String).alias(DATASET_COLUMN),
                    cls._namespace_column(dataset, namespaces),
                )
                for file_path, dataset in zip(files, datasets, strict=True)
            ]
        )

    @staticmethod
    def _sort_rows(lf: pl.LazyFrame, extension_columns: Iterable[str]) -> pl.LazyFrame:
        """Sort a shard's rows into a total order over all output columns.

        Rows are ordered by ``SORT_KEY`` (nulls first), then by ``TIE_BREAK_COLUMNS`` and
        the extension columns in configured order (nulls last). Rows that still compare
        equal are equal on every column, so the order of the written rows does not depend on
        the order of the input files or rows, nor on how the parallel sort splits its work.

        Args:
            lf: The shard's rows with the output columns
            extension_columns: The configured extension columns, in configured order

        Returns:
            The sorted rows
        """
        tie_breakers = [*TIE_BREAK_COLUMNS, *extension_columns]
        return lf.sort(
            [*SORT_KEY, *tie_breakers],
            # Nulls first in the key columns keeps a subject's events without time (static
            # events) before its timed events; in a tie-breaker a missing value sorts after
            # the present ones.
            nulls_last=[False] * len(SORT_KEY) + [True] * len(tie_breakers),
        )

    @staticmethod
    def _namespace_column(dataset: str, namespaces: Mapping[str, str]) -> pl.Expr:
        """Subject namespace of a file's rows as a literal column: its group's name, else its dataset."""
        return pl.lit(namespaces.get(dataset, dataset), dtype=pl.String).alias(NAMESPACE_COLUMN)

    @staticmethod
    def _shard_file_name(shard_idx: int) -> str:
        return f"shard_{shard_idx:05d}.parquet"
