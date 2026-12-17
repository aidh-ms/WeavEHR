"""MEDS dataset storage and metadata management.

This module provides the MEDSDataset class for managing Medical Event Data
Standard (MEDS) format datasets, including directory structure, metadata
generation, and code vocabulary extraction.
"""

import json
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

import polars as pl
import pyarrow.parquet as pq
from meds.schema import CodeMetadataSchema, DatasetMetadataSchema

from weavehr.logging import get_logger
from weavehr.storage.base import FileStorage

logger = get_logger(__name__)


class MEDSDataset(FileStorage):
    """MEDS format dataset storage manager.

    Manages a MEDS-compliant dataset directory structure with separate
    data and metadata subdirectories. Provides methods for writing
    dataset metadata and extracting code vocabularies.

    Attributes:
        data_path: Path to the data subdirectory
        metadata_path: Path to the metadata subdirectory
    """

    def __init__(
        self,
        dataset_path: Path,
        overwrite: bool = False,
        *,
        read_only: bool = False,
    ) -> None:
        """Initialize the MEDS dataset storage.

        Args:
            dataset_path: Base path for the MEDS dataset
            overwrite: If True, remove existing dataset before creating
            read_only: Open the dataset without creating directories or writing metadata
        """
        super().__init__(dataset_path, overwrite, read_only=read_only)
        if not read_only:
            self.data_path.mkdir(parents=True, exist_ok=True)
            self.metadata_path.mkdir(parents=True, exist_ok=True)

    @property
    def data_path(self) -> Path:
        """Get the data subdirectory path.

        Returns:
            Path to the data directory where MEDS Parquet files are stored
        """
        return self._path / "data"

    @property
    def metadata_path(self) -> Path:
        """Get the metadata subdirectory path.

        Returns:
            Path to the metadata directory containing dataset.json and codes.parquet
        """
        return self._path / "metadata"

    def write_metadata(self, metadata: dict) -> None:
        """Write dataset metadata to dataset.json.

        Automatically adds ETL information (WeavEHR version, MEDS version,
        creation timestamp) to a copy of the provided metadata and validates
        against the MEDS schema before writing. The input dict is not modified.

        Args:
            metadata: Dictionary of dataset metadata (e.g., dataset_name, dataset_version)

        Raises:
            ValidationError: If metadata doesn't conform to MEDS DatasetMetadataSchema
        """
        self.require_writable()
        metadata = {
            **metadata,
            "etl_name": "WeavEHR",
            "etl_version": version("weavehr"),
            "meds_version": version("meds"),
            "created_at": datetime.now().isoformat(),
        }

        DatasetMetadataSchema.validate(metadata)

        logger.debug(
            "Writing dataset metadata to %s",
            self.metadata_path / "dataset.json",
        )

        with open(self.metadata_path / "dataset.json", "w") as f:
            json.dump(metadata, f, indent=4)

    def write_codes(self) -> None:
        """Extract and write the code vocabulary to codes.parquet.

        Scans all Parquet files in the data directory, extracts unique codes,
        and writes them to metadata/codes.parquet with description and
        parent_codes columns (set to null). This creates the MEDS-required
        code vocabulary file.
        """
        self.require_writable()
        logger.debug("Extracting code vocabulary from parquet files in %s", self.data_path)

        dfs = []
        for file_path in self.data_path.rglob("*.parquet"):
            _df = pl.scan_parquet(file_path, glob=False).select(pl.col("code")).unique().collect(engine="streaming")
            dfs.append(_df)

        codes_df = pl.DataFrame(
            {
                "code": pl.Series([], dtype=pl.Utf8),
                "description": pl.Series([], dtype=pl.Utf8),
                "parent_codes": pl.Series([], dtype=pl.List(pl.Utf8)),
            }
        )
        if dfs:
            codes_df = (
                pl.concat(dfs)
                .unique()
                .with_columns(
                    [
                        pl.lit(None).alias("description").cast(pl.String),
                        pl.lit(None).alias("parent_codes").cast(pl.List(pl.String)),
                    ]
                )
            )

        logger.debug(
            "Writing code vocabulary to %s",
            self.metadata_path / "codes.parquet",
        )

        # Polars writes large_string columns; cast to the exact MEDS schema so the
        # file validates with meds.schema.CodeMetadataSchema.
        pq.write_table(
            CodeMetadataSchema.align(codes_df.to_arrow()),
            self.metadata_path / "codes.parquet",
        )
