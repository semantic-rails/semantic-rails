"""The loader: attributes that change over time."""

from __future__ import annotations

import pytest

from semantic_rails.package_model import KeyLine, LinkDef, ModelDef

PLANS = """table: account_plans
keys:
  account_id: unique account
valid: [valid_from, valid_to]
dimensions: [tier]
"""

MEMBERSHIPS = """table: memberships
keys:
  user_id: unique user
  account_id: {kind} account
valid: [valid_from, valid_to]
"""


@pytest.fixture
def with_plans(pigeon_texts, load):
    pigeon_texts["models/account_plans.yml"] = PLANS
    return load(pigeon_texts)


def test_a_dated_side_table_loads_with_no_finding(with_plans, show):
    assert with_plans.findings == (), show(with_plans)


def test_a_dated_side_table_is_the_model_its_file_writes(with_plans):
    assert with_plans.loaded.models["account_plans"] == ModelDef(
        name="account_plans",
        file="models/account_plans.yml",
        table="account_plans",
        keys=(KeyLine(("account_id",), "unique", "account", None, 3),),
        derived={},
        clocks=(),
        dimensions=("tier",),
        measures=(),
        snapshot=None,
        valid=("valid_from", "valid_to"),
        shared=False,
        rollups={},
        description=None,
    )


def test_a_dated_side_table_is_a_unique_model_of_its_entity(with_plans):
    account = with_plans.loaded.graph.entities["account"]
    assert (account.primary_model, account.unique_models) == ("accounts", ("account_plans",))


def test_an_attribute_of_a_dated_side_table_belongs_to_its_entity_from_that_table(with_plans):
    attributes = with_plans.loaded.graph.entities["account"].attributes
    assert attributes == {
        "account_name": "accounts",
        "plan": "accounts",
        "region": "accounts",
        "tier": "account_plans",
    }


@pytest.mark.parametrize(
    "kind, cardinality", [("foreign", "many_to_one"), ("unique", "one_to_one")]
)
def test_a_link_held_by_a_dated_model_is_dated_with_the_cardinality_of_its_key(
    pigeon_texts, load, edit, show, kind, cardinality
):
    pigeon_texts["models/memberships.yml"] = MEMBERSHIPS.format(kind=kind)
    edit(pigeon_texts, "graph.yml", "user -> account: users", "user -> account: memberships")
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded.graph.links[0] == LinkDef(
        "user", "account", "->", "memberships", cardinality, True, None, 10
    )


def test_a_link_held_by_a_model_without_valid_is_not_dated(pigeon_load):
    assert [link.dated for link in pigeon_load.loaded.graph.links] == [False, False]
