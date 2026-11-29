"""Extraction step configuration models.

This module defines the configuration structure for the extraction step,
including dataset path specifications and custom extraction settings.
"""

from pathlib import Path

from pydantic import BaseModel, Field

from weavehr.steps.base.config import BaseStepConfig, DatasetRelease


class DatasetConfig(DatasetRelease):
    """Configuration for a source dataset.

    Specifies the name and file path for a source ICU dataset.

    Attributes:
        name: Name identifier for the dataset. Must match the dataset name used
            by table configurations.
        version: Version string for the dataset.
        path: Filesystem path to the dataset directory.
        optional: Skip this release when its raw dataset directory is absent.
        includes: Optional list of sections to include from the dataset config file.
        excludes: Optional list of sections to exclude from the dataset config file.
    """

    path: Path = Field(..., description="Path to the dataset.")
    optional: bool = Field(default=False, description="Skip this release if its raw dataset directory is absent.")
    includes: list[str] | None = Field(default=None, description="List of sections to include from the config file.")
    excludes: list[str] | None = Field(default=None, description="List of sections to exclude from the config file.")


class ExtractionSettings(BaseModel):
    """Global settings controlling extraction output."""

    include_event_name_in_code: bool = Field(
        default=True,
        description=(
            "Whether event names are included in generated MEDS codes by "
            "default. Individual table configs may override this setting."
        ),
    )


class CustomConfig(BaseModel):
    """Custom configuration specific to the extraction step.

    Attributes:
        data: List of source datasets to process
    """

    settings: ExtractionSettings = Field(
        default_factory=ExtractionSettings,
        description="Global extraction settings.",
    )
    data: list[DatasetConfig] = Field(
        default_factory=list,
        description="List of datasets to be extracted.",
    )


class ExtractionStepConfig(BaseStepConfig[CustomConfig]):
    """Complete configuration for the extraction step.

    Combines base step configuration with extraction-specific settings.
    """

    pass
