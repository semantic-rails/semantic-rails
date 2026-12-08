"""The loader: nothing changes after load, and the loader reads no variable."""

from __future__ import annotations

import dataclasses

import pytest
from pydantic import ValidationError

POSTGRES_PACKAGE = """package: shop
warehouse: postgres
schema: analytics
connection:
  host: db.internal
  port: 5432
  database: shop
  user_env: SHOP_PG_USER
  password_env: SHOP_PG_PASSWORD
"""


# ---------------------------------------------------------------- assigning to a field raises
def _things_in(loaded):
    """Every frozen dataclass value reachable in a loaded Pigeon, by a name for the failure message."""
    yield "loaded", loaded
    yield "graph", loaded.graph
    for name, model in loaded.models.items():
        yield f"models[{name}]", model
        for i, key in enumerate(model.keys):
            yield f"models[{name}].keys[{i}]", key
        for i, clock in enumerate(model.clocks):
            yield f"models[{name}].clocks[{i}]", clock
        if model.snapshot is not None:
            yield f"models[{name}].snapshot", model.snapshot
    for name, measure in loaded.measures.items():
        yield f"measures[{name}]", measure
        yield f"measures[{name}].governance", measure.governance
        yield f"measures[{name}].tree", measure.tree
    for name, metric in loaded.metrics.items():
        yield f"metrics[{name}]", metric
    for name, entity in loaded.graph.entities.items():
        yield f"graph.entities[{name}]", entity
    for i, link in enumerate(loaded.graph.links):
        yield f"graph.links[{i}]", link
    for i, route in enumerate(loaded.graph.routes):
        yield f"graph.routes[{i}]", route


def test_assigning_to_any_field_of_the_loaded_package_or_anything_in_it_raises(pigeon_load):
    for where, value in _things_in(pigeon_load.loaded):
        first = dataclasses.fields(value)[0].name
        before = getattr(value, first)
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, first, None)
        assert getattr(value, first) == before, where


def test_assigning_to_a_field_of_the_load_result_raises(pigeon_load):
    with pytest.raises(dataclasses.FrozenInstanceError):
        pigeon_load.loaded = None


def test_assigning_to_a_field_of_the_public_package_raises(pigeon_load):
    with pytest.raises(ValidationError):
        pigeon_load.package.name = "other"


# ---------------------------------------------------------------- assigning to an item of a mapping raises
def _mappings_in(loaded):
    yield "models", loaded.models
    yield "measures", loaded.measures
    yield "metrics", loaded.metrics
    yield "graph.entities", loaded.graph.entities
    for name, model in loaded.models.items():
        yield f"models[{name}].derived", model.derived
        yield f"models[{name}].rollups", model.rollups
    for name, entity in loaded.graph.entities.items():
        yield f"graph.entities[{name}].attributes", entity.attributes


def test_assigning_to_an_item_of_any_mapping_in_the_loaded_package_raises_type_error(pigeon_load):
    for where, mapping in _mappings_in(pigeon_load.loaded):
        with pytest.raises(TypeError):
            mapping["x"] = None
        assert "x" not in mapping, where


def test_deleting_an_item_of_a_mapping_in_the_loaded_package_raises_type_error(pigeon_load):
    with pytest.raises(TypeError):
        del pigeon_load.loaded.models["accounts"]
    assert "accounts" in pigeon_load.loaded.models


def test_the_connection_map_cannot_be_changed(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "package.yml",
        "schema: pigeon\n",
        "schema: pigeon\nconnection: {path: pigeon.duckdb}\n",
    )
    loaded = load(pigeon_texts).loaded
    with pytest.raises(TypeError):
        loaded.connection["path"] = "other.duckdb"


# ---------------------------------------------------------------- every sequence is a tuple
def test_every_sequence_in_the_loaded_package_is_a_tuple(pigeon_load):
    loaded = pigeon_load.loaded
    for model in loaded.models.values():
        for value in (model.keys, model.clocks, model.dimensions, model.measures):
            assert isinstance(value, tuple), model.name
        for key in model.keys:
            assert isinstance(key.columns, tuple)
    for measure in loaded.measures.values():
        assert isinstance(measure.tags, tuple)
    for metric in loaded.metrics.values():
        assert isinstance(metric.for_, tuple) and isinstance(metric.tags, tuple)
    assert isinstance(loaded.graph.links, tuple) and isinstance(loaded.graph.routes, tuple)
    for entity in loaded.graph.entities.values():
        assert isinstance(entity.disallowed_names, tuple) and isinstance(
            entity.unique_models, tuple
        )


def test_the_load_result_findings_are_a_tuple(pigeon_load):
    assert isinstance(pigeon_load.findings, tuple)


def test_the_public_package_findings_are_a_tuple(pigeon_load):
    assert isinstance(pigeon_load.package.findings, tuple)


# ---------------------------------------------------------------- the public dump
def test_the_public_package_dumps_exactly_its_six_fields(pigeon_load):
    assert list(pigeon_load.package.model_dump()) == [
        "name",
        "root",
        "revision",
        "warehouse",
        "timezone",
        "findings",
    ]


def test_the_public_package_dump_holds_no_connection_even_when_package_yml_has_one(
    pigeon_texts, load
):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE
    dump = load(pigeon_texts).package.model_dump(mode="json")
    assert "connection" not in dump
    assert "db.internal" not in str(dump) and "SHOP_PG_PASSWORD" not in str(dump)


def test_the_public_package_dump_is_the_pigeon_values(pigeon_load):
    dump = pigeon_load.package.model_dump(mode="json")
    assert (
        dump["name"],
        dump["revision"],
        dump["warehouse"],
        dump["timezone"],
        dump["findings"],
    ) == ("pigeon", pigeon_load.loaded.revision, "duckdb", "UTC", [])


# ---------------------------------------------------------------- the loader reads no variable
def test_the_load_is_the_same_whether_or_not_an_env_name_is_set(pigeon_texts, load, monkeypatch):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE
    monkeypatch.delenv("SHOP_PG_PASSWORD", raising=False)
    monkeypatch.delenv("SHOP_PG_USER", raising=False)
    unset = load(dict(pigeon_texts))
    monkeypatch.setenv("SHOP_PG_PASSWORD", "value-the-loader-must-not-read")
    monkeypatch.setenv("SHOP_PG_USER", "reader")
    set_ = load(dict(pigeon_texts))
    assert unset.findings == set_.findings
    assert unset.loaded.revision == set_.loaded.revision
    assert dict(unset.loaded.connection) == dict(set_.loaded.connection)


def test_the_loaded_package_never_holds_a_variable_value(pigeon_texts, load, monkeypatch):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE
    monkeypatch.setenv("SHOP_PG_PASSWORD", "value-the-loader-must-not-read")
    result = load(pigeon_texts)
    assert "value-the-loader-must-not-read" not in repr(result)
    assert dict(result.loaded.connection)["password_env"] == "SHOP_PG_PASSWORD"


def test_a_package_names_its_secret_by_env_name_and_loads_with_it_unset(
    pigeon_texts, load, monkeypatch
):
    pigeon_texts["package.yml"] = POSTGRES_PACKAGE
    monkeypatch.delenv("SHOP_PG_PASSWORD", raising=False)
    result = load(pigeon_texts)
    assert result.findings == () and result.loaded is not None
