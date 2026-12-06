"""Concept step configuration models.

This module defines the configuration structure for the concept step,
including dataset-specific concept configuration paths and extraction step references.
"""

from pydantic import BaseModel, Field

from weavehr.steps.base.config import BaseStepConfig, DatasetRelease


class DatasetConfig(DatasetRelease):
    """Configuration for a source dataset release to harmonise.

    Attributes:
        name: Name of the dataset whose mappings to use.
        version: Version of the dataset whose mappings to use.
        overwrite: Override the step's overwrite setting for this release.
        extension_columns: Dataset-wide extraction columns to preserve in concept outputs.
    """

    extension_columns: dict[str, str] = Field(
        default_factory=dict,
        description="Dataset-wide extraction columns to preserve in concept outputs.",
    )


class CustomConfig(BaseModel):
    """Custom configuration specific to the concept step.

    Attributes:
        extraction_step: Name of the extraction step
        apply_limits: Whether to apply global concept limits
        mapping_configs: List of dataset-specific concept configuration values
    """

    extraction_step: str = Field(description="Name of the extraction step.")
    apply_limits: bool = Field(
        default=True,
        description=(
            "Apply global concept limits, setting out-of-range numeric values "
            "to null and flagging them without removing events."
        ),
    )
    mapping_configs: list[DatasetConfig] = Field(
        default_factory=list, description="List of mapping-specific concept configuration values."
    )


class ConceptStepConfig(BaseStepConfig[CustomConfig]):
    """Complete configuration for the concept step.

    Combines base step configuration with concept-specific settings.
    """

    pass
