"""The graph resolves each declared relationship before ordinary routing starts."""

import pytest

from semantic_rails.routing import plain_ways


def shop(link="order -> customer:", extra=None):
    return {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": "entities: [order, customer]\nlinks:\n  " + link + "\n",
        "models/orders.yml": "table: orders\nkeys:\n  order_id: primary order\n  cust_id: foreign customer\n",
        "models/customers.yml": "table: customers\nkeys:\n  cust_id: primary customer\ndimensions: [tier]\n",
        "models/payments.yml": "table: payments\nkeys:\n  order_id: foreign order\nmeasures:\n  paid: sum(amount)\n",
        **(extra or {}),
    }


@pytest.mark.parametrize(
    "spelling,inferred",
    [
        ("order -> customer:", True),
        ("order -> customer: {model: orders.yml}", False),
        ("order -> customer: orders.yml", False),
        ("order -> customer: orders", False),
    ],
)
def test_spelling_does_not_change_the_resolved_route_or_revision(load, spelling, inferred):
    files = shop(spelling)
    current, baseline = load(files), load(shop("order -> customer: orders"))
    assert current.findings == ()
    assert current.loaded.sha256 == baseline.loaded.sha256
    (link,) = current.loaded.graph.links
    assert (link.model, link.arrow, link.inferred, link.optional) == (
        "orders",
        "->",
        inferred,
        False,
    )
    assert plain_ways(current.loaded, "payments", "customer") == plain_ways(
        baseline.loaded, "payments", "customer"
    )


def test_optional_link_records_missing_parent_policy_and_keeps_direction(load):
    current = load(shop("order ->? customer:"))
    (link,) = current.loaded.graph.links
    assert link.optional and link.cardinality == "many_to_one"
    assert current.loaded.sha256 != load(shop()).loaded.sha256
    assert not plain_ways(current.loaded, "customers", "order")


def test_two_eligible_models_require_an_explicit_choice(load):
    other = {
        "models/history.yml": "table: history\nkeys:\n  order_id: unique order\n  buyer_id: foreign customer\n"
    }
    files = shop(extra=other)
    failed = load(files)
    assert failed.loaded is None
    (problem,) = [f for f in failed.findings if f.file == "graph.yml" and f.line == 3]
    diagnostic = problem.problem + problem.fix
    assert problem.code == "link_model_ambiguous"
    assert "orders.yml" in diagnostic and "history.yml" in diagnostic
    assert "order -> customer: history.yml" in problem.fix
    picked = load(shop("order -> customer: history.yml", extra=other))
    assert picked.loaded.graph.links[0].model == "history"
    pinned = load(shop("order -> customer: orders.yml", extra=other))
    assert pinned.loaded.sha256 != picked.loaded.sha256


def test_role_and_wrong_key_kind_cannot_create_a_second_candidate(load):
    role = (
        "table: accounts\nkeys:\n  order_id: unique order\n  payer_id: foreign customer as payer\n"
    )
    foreign = "table: returns\nkeys:\n  order_id: foreign order\n  cust_id: foreign customer\n"
    files = shop(extra={"models/accounts.yml": role, "models/returns.yml": foreign})
    assert load(files).loaded.graph.links[0].model == "orders"
    del files["models/orders.yml"]
    result = load(files)
    assert result.loaded is None
    assert any(f.code == "link_keys_not_held" and f.line == 3 for f in result.findings)


def test_two_foreign_keys_only_supply_an_explicit_membership_link(load):
    other = {
        "models/history.yml": "table: history\nunique: [order_id, cust_id]\nkeys:\n  order_id: foreign order\n  cust_id: foreign customer\n"
    }
    members = load(shop("order <-> customer:", extra=other)).loaded
    (link,) = members.graph.links
    assert (link.model, link.arrow, link.cardinality) == ("history", "<->", None)
    assert not plain_ways(members, "payments", "customer")
    assert load(shop("order -> customer: history.yml", extra=other)).loaded is None


def test_independently_unique_endpoints_enable_reverse_readings(load):
    files = shop()
    files["models/orders.yml"] = files["models/orders.yml"].replace(
        "foreign customer", "unique customer"
    )
    package = load(files).loaded
    assert package.graph.links[0].cardinality == "one_to_one"
    assert plain_ways(package, "customers", "order")


def test_two_event_tables_and_a_membership_are_distinct_bridge_choices(load):
    pair = "\nkeys:\n  order_id: foreign order\n  cust_id: foreign customer\n"
    files = {
        f"models/{name}.yml": f"table: {name}{pair}"
        for name in ("activity", "logins", "memberships")
    }
    failed = load(shop("order <-> customer:", extra=files))
    assert failed.loaded is None
    assert any("activity.yml, logins.yml, memberships.yml" in f.problem for f in failed.findings)
    bridge = load(shop("order <-> customer: memberships.yml", extra=files))
    legacy = load(shop("order <-> customer: memberships", extra=files))
    assert bridge.loaded.sha256 == legacy.loaded.sha256
    assert bridge.loaded.graph.links[0].model == "memberships"


@pytest.mark.parametrize("first,second", [("->", "->?"), ("->?", "->")])
def test_duplicate_parent_policies_offer_one_choice(load, first, second):
    result = load(shop(f"order {first} customer:\n  order {second} customer: orders"))
    (problem,) = [f for f in result.findings if f.code == "link_defined_twice"]
    assert problem.line == 4 and "required" in problem.fix and "optional" in problem.fix
    assert "role" not in problem.fix


@pytest.mark.parametrize(
    "line",
    [
        "order <-> customer: orders.yml",
        "order -> customer: via orders.yml",
        "order -> customer: ../orders.yml",
        "order -> customer: orders.sql",
        "order -> customer: no_such_model.yml",
        "order -> customer: payments.yml",
        "order ->? customer:\n  order->?customer:",
    ],
)
def test_bad_binding_is_refused_on_the_link_line(load, line):
    result = load(shop(line))
    assert result.loaded is None
    assert any(f.file == "graph.yml" and f.line == 3 + line.count("\n") for f in result.findings)
