"""Tests for the complex-concept transformer base.

Covers the machinery every complex concept inherits and none of them should
have to re-test: resolving dependencies through the registry, the strict and
tolerant policies for one that cannot be resolved, and the MEDS shape of what
gets written. ``transform`` itself is trivial here — what is under test is
everything around it.
"""

from datetime import datetime
from pathlib import Path
from typing import cast

import polars as pl
import pytest

from weavehr.steps.concept.config.complex import ComplexDatasetConceptConfig
from weavehr.steps.concept.config.concept import ConceptConfig, ConceptLimits
from weavehr.steps.concept.config.step import ConceptStepConfig
from weavehr.steps.concept.step import ConceptStep
from weavehr.steps.concept.transformer.base import BaseConceptTransformer

T0 = datetime(2024, 1, 1, 0, 0)
DATASET = "testdb"
DATASET_VERSION = "1.0"


class Step:
    """Minimal stand-in for the concept step: a registry and an output root."""

    apply_concept_limits = ConceptStep.apply_concept_limits

    def __init__(
        self,
        root: Path,
        *concepts: ConceptConfig,
        apply_limits: bool = True,
    ) -> None:
        self._registry = {concept.identifier: concept for concept in concepts}
        self._root = root
        self._config = ConceptStepConfig(
            name="Concept",
            version="1.0.0",
            config={
                "extraction_step": "Extraction",
                "apply_limits": apply_limits,
            },
        )

    def concept_output_file(self, concept: ConceptConfig, dataset: str, version: str) -> Path:
        return self._root / concept.name / concept.version / dataset / f"{version}.parquet"


class Recording(BaseConceptTransformer):
    """Records what was resolved and passes the first dependency through."""

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        self.dependencies = dependencies
        first = next(iter(dependencies.values()))
        return first.select("subject_id", "time", "numeric_value")


class TolerantRecording(Recording):
    strict_dependencies = False


class TextProducing(BaseConceptTransformer):
    """Produces a text_value and no numeric_value."""

    strict_dependencies = False

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        first = next(iter(dependencies.values()))
        return first.select("subject_id", "time", text_value=pl.lit("present"))


@pytest.fixture
def concept() -> ConceptConfig:
    return ConceptConfig(
        name="derived",
        version="1.0.0",
        unit="points",
        extension_columns={"dataset": 'col("dataset")'},
    )


def source(name: str, version: str = "1.0.0", unit: str = "u") -> ConceptConfig:
    return ConceptConfig(name=name, version=version, unit=unit)


def write_output(step: Step, concept: ConceptConfig, *values: float) -> None:
    output_file = step.concept_output_file(concept, DATASET, DATASET_VERSION)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "subject_id": [1] * len(values),
            "time": [T0] * len(values),
            "numeric_value": list(values),
        },
        schema={"subject_id": pl.Int64, "time": pl.Datetime(time_unit="us"), "numeric_value": pl.Float32},
    ).write_parquet(output_file)


def config(*identifiers: str) -> ComplexDatasetConceptConfig:
    return ComplexDatasetConceptConfig(
        name="derived",
        version=DATASET_VERSION,
        dataset=DATASET,
        concept_transformer="unused",
        concepts=list(identifiers),
    )


def output_of(step: Step, concept: ConceptConfig) -> pl.DataFrame:
    return pl.read_parquet(step.concept_output_file(concept, DATASET, DATASET_VERSION))


def test_dependencies_are_resolved_and_keyed_by_name(tmp_path: Path, concept: ConceptConfig) -> None:
    creatinine, urine = source("creatinine"), source("urine_output")
    step = Step(tmp_path, creatinine, urine)
    write_output(step, creatinine, 2.0)
    write_output(step, urine, 300.0)

    transformer = Recording(concept, config(creatinine.identifier, urine.identifier), cast(ConceptStep, step))
    transformer()

    # keyed by unversioned name, so a transform can refer to inputs without pinning a version
    assert list(transformer.dependencies) == ["creatinine", "urine_output"]


def test_output_carries_the_meds_columns(tmp_path: Path, concept: ConceptConfig) -> None:
    creatinine = source("creatinine")
    step = Step(tmp_path, creatinine)
    write_output(step, creatinine, 2.0)

    Recording(concept, config(creatinine.identifier), cast(ConceptStep, step))()
    written = output_of(step, concept)

    assert written["code"].to_list() == [concept.code]
    assert written["numeric_value"].to_list() == [2.0]
    assert written.schema["numeric_value"] == pl.Float32
    assert written["text_value"].to_list() == [None]  # filled in even though transform produced none
    assert written["dataset"].to_list() == [DATASET]  # extension column


class Flagging(Recording):
    """Declares extension columns of its own, as a transformer with an event contract does."""

    extension_columns = {"flag": 'const("set")', "dataset": 'const("transformer")'}


@pytest.mark.parametrize("apply_limits", [True, False])
def test_transformer_extension_columns_and_concept_limits_apply(tmp_path: Path, apply_limits: bool) -> None:
    concept = ConceptConfig(
        name="derived",
        version="1.0.0",
        unit="points",
        limits=ConceptLimits(min=0, max=10),
        extension_columns={"dataset": 'col("dataset")'},
    )
    creatinine = source("creatinine")
    step = Step(tmp_path, creatinine, apply_limits=apply_limits)
    write_output(step, creatinine, -1.0, 2.0, 50.0)

    Flagging(concept, config(creatinine.identifier), cast(ConceptStep, step))()
    written = output_of(step, concept)

    assert written.height == 3

    if apply_limits:
        assert written["numeric_value"].to_list() == [None, 2.0, None]
        assert written["out_of_range"].to_list() == [True, False, True]
    else:
        assert written["numeric_value"].to_list() == [-1.0, 2.0, 50.0]
        assert written["out_of_range"].to_list() == [None, None, None]
    assert written["flag"].to_list() == ["set"] * 3
    assert written["dataset"].to_list() == [DATASET] * 3  # the concept's own expression wins


def test_preserved_infusion_metadata_reaches_a_downstream_transform(tmp_path: Path, concept: ConceptConfig) -> None:
    norepinephrine = source("norepinephrine_rate", unit="mcg/kg/min")
    step = Step(tmp_path, norepinephrine)
    write_output(step, norepinephrine, 0.25, 0.125, 0.0)
    path = step.concept_output_file(norepinephrine, DATASET, DATASET_VERSION)
    dependency = pl.read_parquet(path).with_columns(
        pl.Series("orderid", ["101", "102", "102"]),
        pl.Series("linkorderid", ["101", "101", "101"]),
        pl.Series("event", ["INFUSION_START", "INFUSION_START", "INFUSION_END"]),
        pl.lit("100").alias("stay_id"),
    )
    dependency.write_parquet(path)

    transformer = Recording(concept, config(norepinephrine.identifier), cast(ConceptStep, step))
    transformer()
    received = transformer.dependencies["norepinephrine_rate"].collect()
    assert received.select("numeric_value", "orderid", "linkorderid", "event", "stay_id").rows() == [
        (0.25, "101", "101", "INFUSION_START", "100"),
        (0.125, "102", "101", "INFUSION_START", "100"),
        (0.0, "102", "101", "INFUSION_END", "100"),
    ]


def test_a_transform_may_produce_text_instead_of_a_number(tmp_path: Path, concept: ConceptConfig) -> None:
    marker = source("marker")
    step = Step(tmp_path, marker)
    write_output(step, marker, 1.0)

    TextProducing(concept, config(marker.identifier), cast(ConceptStep, step))()
    written = output_of(step, concept)

    assert written["text_value"].to_list() == ["present"]
    assert written["numeric_value"].to_list() == [None]


class TestStrictDependencies:
    """The default policy: a declared dependency that cannot be resolved is fatal."""

    def test_unknown_identifier_raises(self, tmp_path: Path, concept: ConceptConfig) -> None:
        step = Step(tmp_path)
        with pytest.raises(ValueError):
            Recording(concept, config("absent.1.0.0"), cast(ConceptStep, step))()

    def test_missing_output_raises(self, tmp_path: Path, concept: ConceptConfig) -> None:
        creatinine = source("creatinine")
        step = Step(tmp_path, creatinine)  # registered, but never computed for this dataset
        with pytest.raises(FileNotFoundError):
            Recording(concept, config(creatinine.identifier), cast(ConceptStep, step))()


class TestTolerantDependencies:
    """The opt-in policy for concepts that degrade to the inputs a dataset has."""

    def test_a_missing_dependency_is_skipped(self, tmp_path: Path, concept: ConceptConfig) -> None:
        creatinine, urine = source("creatinine"), source("urine_output")
        step = Step(tmp_path, creatinine, urine)
        write_output(step, creatinine, 2.0)  # urine never computed for this dataset

        transformer = TolerantRecording(
            concept, config(creatinine.identifier, urine.identifier), cast(ConceptStep, step)
        )
        transformer()

        assert list(transformer.dependencies) == ["creatinine"]
        assert output_of(step, concept)["numeric_value"].to_list() == [2.0]

    def test_nothing_is_written_when_no_dependency_resolves(self, tmp_path: Path, concept: ConceptConfig) -> None:
        urine = source("urine_output")
        step = Step(tmp_path, urine)

        TolerantRecording(concept, config(urine.identifier), cast(ConceptStep, step))()

        # the concept is simply not computable for this dataset; no empty parquet is left behind
        assert not step.concept_output_file(concept, DATASET, DATASET_VERSION).exists()


def test_duplicate_dependency_names_are_rejected(tmp_path: Path, concept: ConceptConfig) -> None:
    """Two versions of one concept collide on name, and a transform addresses
    its inputs by name — so neither can be chosen without making the output
    depend on the order the mapping stored its dependencies in."""
    first, second = source("creatinine", version="1.0.0"), source("creatinine", version="2.0.0")
    step = Step(tmp_path, first, second)
    write_output(step, first, 2.0)
    write_output(step, second, 9.0)

    with pytest.raises(ValueError, match="creatinine"):
        Recording(concept, config(first.identifier, second.identifier), cast(ConceptStep, step))()


def test_dependencies_are_resolved_in_a_stable_order(tmp_path: Path, concept: ConceptConfig) -> None:
    """Resolution order does not depend on how the mapping stores its concepts."""
    creatinine, urine = source("creatinine"), source("urine_output")
    step = Step(tmp_path, creatinine, urine)
    write_output(step, creatinine, 2.0)
    write_output(step, urine, 300.0)

    forwards = Recording(concept, config(creatinine.identifier, urine.identifier), cast(ConceptStep, step))
    backwards = Recording(concept, config(urine.identifier, creatinine.identifier), cast(ConceptStep, step))
    forwards()
    backwards()

    assert list(forwards.dependencies) == list(backwards.dependencies) == ["creatinine", "urine_output"]


class FallbackTransformer(BaseConceptTransformer):
    """Use a valid alternative when the primary value is missing."""

    def transform(self, dependencies: dict[str, pl.LazyFrame]) -> pl.LazyFrame:
        return (
            dependencies["measurement_a"]
            .join(
                dependencies["measurement_b"].select(
                    "subject_id",
                    "time",
                    pl.col("numeric_value").alias("fallback"),
                ),
                on=["subject_id", "time"],
            )
            .with_columns(pl.coalesce("numeric_value", "fallback").alias("numeric_value"))
        )


class PropagatingTransformer(FallbackTransformer):
    """Explicitly preserve a flag returned by the transformer."""

    propagate_out_of_range = True


@pytest.mark.parametrize(
    ("limits", "expected_value", "expected_flag"),
    [
        (ConceptLimits(), 5.0, None),
        (ConceptLimits(min=0, max=10), 5.0, False),
        (ConceptLimits(min=0, max=4), None, True),
    ],
)
def test_fallback_does_not_inherit_invalid_primary_flag(
    tmp_path: Path,
    limits: ConceptLimits,
    expected_value: float | None,
    expected_flag: bool | None,
) -> None:
    primary = source("measurement_a")
    fallback = source("measurement_b")

    concept = ConceptConfig(
        name="derived",
        version="1.0.0",
        unit="u",
        limits=limits,
    )

    step = Step(tmp_path, primary, fallback)

    write_output(step, primary, -1.0)
    write_output(step, fallback, 5.0)

    path = step.concept_output_file(primary, DATASET, DATASET_VERSION)

    invalid = ConceptLimits(min=0).apply(pl.scan_parquet(path)).collect()
    invalid.write_parquet(path)

    FallbackTransformer(
        concept,
        config(primary.identifier, fallback.identifier),
        cast(ConceptStep, step),
    )()

    written = output_of(step, concept)

    assert written.height == 1
    assert written["numeric_value"].to_list() == [expected_value]
    assert written["out_of_range"].to_list() == [expected_flag]


@pytest.mark.parametrize("apply_limits", [True, False])
def test_transformer_can_explicitly_propagate_upstream_violation(
    tmp_path: Path,
    apply_limits: bool,
) -> None:
    primary = source("measurement_a")
    fallback = source("measurement_b")
    concept = source("derived")

    step = Step(tmp_path, primary, fallback, apply_limits=apply_limits)

    write_output(step, primary, -1.0)
    write_output(step, fallback, 5.0)

    path = step.concept_output_file(primary, DATASET, DATASET_VERSION)

    invalid = ConceptLimits(min=0).apply(pl.scan_parquet(path)).collect()
    invalid.write_parquet(path)

    PropagatingTransformer(
        concept,
        config(primary.identifier, fallback.identifier),
        cast(ConceptStep, step),
    )()

    written = output_of(step, concept)

    assert written.height == 1

    if apply_limits:
        assert written["numeric_value"].to_list() == [None]
        assert written["out_of_range"].to_list() == [True]
    else:
        assert written["numeric_value"].to_list() == [5.0]
        assert written["out_of_range"].to_list() == [None]


class ReservedColumnTransformer(Recording):
    """Attempts to overwrite the reserved limit-validation column."""

    extension_columns = {"out_of_range": "const(1)"}


@pytest.mark.parametrize("extension_source", ["concept", "transformer"])
def test_complex_rejects_reserved_limit_column(
    tmp_path: Path,
    extension_source: str,
) -> None:
    primary = source("measurement")

    concept = ConceptConfig(
        name="derived",
        version="1.0.0",
        extension_columns=({"out_of_range": "const(1)"} if extension_source == "concept" else {}),
    )

    step = Step(tmp_path, primary)
    write_output(step, primary, 5.0)

    transformer_class = ReservedColumnTransformer if extension_source == "transformer" else Recording

    with pytest.raises(ValueError, match="out_of_range is reserved"):
        transformer_class(
            concept,
            config(primary.identifier),
            cast(ConceptStep, step),
        )()

    assert not step.concept_output_file(concept, DATASET, DATASET_VERSION).exists()
