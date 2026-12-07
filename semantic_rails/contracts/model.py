"""semantic_rails.contracts.model: the v1 contract models and the metric document.

Implements the v1 contract and `MetricCatalog`, the metric document of a 0.4.0 package, version 2.
Every key with no value is left out of a dump, never written as null.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    ConfigDict,
    Field,
    StringConstraints,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from semantic_rails.shapes import MeasureClass, Operation, Shape

SemanticHash = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


class ContractShape(Shape):
    @model_serializer(mode="wrap")
    def _leave_out_absent(self, handler):
        return {k: v for k, v in handler(self).items() if v is not None}


class SemanticColumn(ContractShape):  # semantic_contract.v1.json, SemanticColumn
    name: str
    data_type: str | None = None  # left out when no catalog was read
    required_by: list[str]  # "<kind>:<name>", each once


class SemanticResource(ContractShape):
    semantic_model_id: str  # the model's name; for a rollup, the table's own name
    relation: str | None = None  # the warehouse table
    columns: list[SemanticColumn]


class SemanticPackage(ContractShape):
    package_id: str  # package: in package.yml
    namespace: str | None = None  # the same
    package_schema_version: Literal[1] = 1
    semantic_hash: SemanticHash
    resources: list[SemanticResource]


class Producer(ContractShape):
    name: Literal["semantic-rails"] = "semantic-rails"
    version: str


class SemanticContract(ContractShape):
    producer: Producer
    packages: list[SemanticPackage]


class Contract(ContractShape):  # contracts/model.py; the v1 contract
    contract_format_version: Literal[1] = 1
    semantic: SemanticContract
    binding: dict[str, Any] | None = None  # the adapter's half; the engine writes none


# ---- the metric document of a 0.4.0 package, version 2. Its JSON schema ships
# beside this module as metric_portability.v2.json, made from MetricCatalog.
class MetricPackage(ContractShape):
    id: str  # the package's name
    namespace: str  # the same name: 0.4.0 has one
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{12}$")]  # as Package.revision
    semantic_hash: SemanticHash  # the semantic_hash the v1 contract of the same package carries


class MetricMayBeAddedUp(ContractShape):  # a measure's two answers, as catalog gives them
    across_groups: bool
    across_periods: bool


class MetricCall(ContractShape):  # the smallest call that asks for a row's name
    metrics: Annotated[list[str], Field(min_length=1, max_length=1)]  # ["<name>"]


# A measure row carries these three keys from its catalog entry; a metric row carries none of them.
_MEASURE_KEYS = ("class", "allows", "may_be_added_up")


class MetricRow(ContractShape):  # one measure or metric a call may name (internal: true left out)
    model_config = ConfigDict(
        json_schema_extra={
            "if": {"properties": {"kind": {"const": "measure"}}},
            "then": {"required": list(_MEASURE_KEYS)},
            "else": {"not": {"anyOf": [{"required": [key]} for key in _MEASURE_KEYS]}},
        }
    )

    id: Annotated[str, StringConstraints(pattern=r"^metric\.")]  # "metric.<name>"
    name: str
    kind: Literal["measure", "metric"]
    formula: str  # the definition's one line as the grammar prints it
    call: MetricCall  # {"metrics": ["<name>"]}
    inputs: list[str]  # the measures it reads at any depth, sorted; empty for a measure
    # left out when it has none: a blank text is none
    description: Annotated[str, StringConstraints(pattern=r"\S")] | SkipJsonSchema[None] = None
    clocks: list[str]  # what catalog gives for the name with no caller view
    dimensions: list[str]
    class_: MeasureClass | SkipJsonSchema[None] = Field(default=None, alias="class")  # a measure
    allows: list[Operation] | SkipJsonSchema[None] = None  # a measure only
    may_be_added_up: MetricMayBeAddedUp | SkipJsonSchema[None] = None  # a measure only

    @model_validator(mode="after")
    def _one_name(self) -> MetricRow:
        if self.id != f"metric.{self.name}" or self.call.metrics != [self.name]:
            raise ValueError("a row's id is metric.<name> and its call names <name> alone")
        measure_keys = (self.class_, self.allows, self.may_be_added_up)
        if self.kind == "measure" and None in measure_keys:
            raise ValueError("a measure row carries class, allows and may_be_added_up")
        if self.kind == "metric" and any(key is not None for key in measure_keys):
            raise ValueError("a metric row carries no class, allows or may_be_added_up")
        return self


class MetricCatalog(ContractShape):  # export_contract(format="metrics")
    metric_format_version: Literal[2] = 2
    producer: Producer  # as in the contract
    package: MetricPackage
    metrics: list[MetricRow]  # sorted by name, each name once

    @model_validator(mode="after")
    def _sorted_once(self) -> MetricCatalog:
        names = [row.name for row in self.metrics]
        if names != sorted(set(names)):
            raise ValueError("the rows are sorted by name, each name once")
        return self
