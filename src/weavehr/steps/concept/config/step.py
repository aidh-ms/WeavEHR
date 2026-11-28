"""Concept step configuration models.

This module defines the configuration structure for the concept step,
including dataset-specific concept configuration paths and extraction step references.
"""

from pydantic import BaseModel, Field

from weavehr.steps.base.config import BaseStepConfig, DatasetRelease


class DatasetConfig(DatasetRelease):
    """Source release and additional columns to preserve during harmonisation."""

    extension_columns: dict[str, str] = Field(
        default_factory=dict,
        description="Dataset-wide extraction columns to preserve in concept outputs.",
    )


class CustomConfig(BaseModel):
    """Custom configuration specific to the concept step.

    Attributes:
        extraction_step: Name of the extraction step
        mapping_configs: List of dataset-specific concept configuration values
    """

    extraction_step: str = Field(description="Name of the extraction step.")
    mapping_configs: list[DatasetConfig] = Field(
        default_factory=list, description="List of mapping-specific concept configuration values."
    )


class ConceptStepConfig(BaseStepConfig[CustomConfig]):
    """Complete configuration for the concept step.

    Combines base step configuration with concept-specific settings.
    """

    pass
