"""Configuration classes for processing steps.

This module defines Pydantic models for configuring processing steps,
including dataset metadata, configuration file references, and step-specific
settings.
"""

from abc import ABCMeta

from pydantic import BaseModel, Field, field_validator

from weavehr.config.base import BaseConfig, DatasetName, path_component


class DatasetRelease(BaseModel):
    """A configured source dataset and release."""

    name: DatasetName
    version: str
    overwrite: bool | None = Field(default=None, description="Override the step's overwrite setting for this release.")

    _validate_component = field_validator("name", "version")(path_component)


class DatasetConfig(BaseModel):
    """Configuration for dataset metadata.

    Specifies metadata to be associated with the output dataset produced
    by a processing step.

    Attributes:
        metadata: Dictionary of metadata key-value pairs
    """

    metadata: dict[str, str] = Field(
        default_factory=dict,
        description="Metadata to be associated with the dataset.",
    )


class BaseStepConfig[T: BaseModel](BaseConfig, metaclass=ABCMeta):
    """Abstract base configuration for processing steps.

    Extends BaseConfig with step-specific settings including workspace
    management, external configuration files, and dataset output configuration.

    Type Parameters:
        T: The type of step-specific configuration (must be a BaseModel)

    Attributes:
        overwrite: Whether to run the step again even if an earlier run completed
        config: Step-specific configuration object
        dataset: Dataset metadata configuration
    """

    overwrite: bool = Field(
        False,
        description=(
            "Whether to run the step again even if an earlier run completed. The step's workspace "
            "and dataset are emptied first."
        ),
    )
    config: T = Field(..., description="Additional configuration specific to the step.")
    dataset: DatasetConfig = Field(
        default_factory=DatasetConfig,
        description="Configuration for the dataset produced by the step.",
    )
