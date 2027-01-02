"""The router: `plain_ways` and `default_way`."""

from __future__ import annotations

import pytest

from semantic_rails.refusal import ByName
from semantic_rails.routing import EntityWay, Hop, WayChoice, default_way, plain_ways

PIGEON_MODELS = (
    "accounts",
    "users",
    "campaigns",
    "email_sends",
    "sms_sends",
    "credit_balances_daily",
)
PIGEON_ENTITIES = ("account", "user", "campaign")

THROUGH_USER = EntityWay(
    "email_sends",
    "account",
    (
        Hop("user", "user", "own_key", "email_sends", ("sender_user_id",), False),
        Hop("account", "account", "many_to_one", "users", ("account_id",), False),
    ),
)
THROUGH_CAMPAIGN = EntityWay(
    "email_sends",
    "account",
    (
        Hop("campaign", "campaign", "own_key", "email_sends", ("campaign_id",), False),
        Hop("account", "account", "many_to_one", "campaigns", ("account_id",), False),
    ),
)

# (model, entity, the column of the plain key it holds): rule 1
OWN_KEYS = [
    ("sms_sends", "account", "account_id"),
    ("campaigns", "account", "account_id"),
    ("users", "account", "account_id"),
    ("credit_balances_daily", "account", "account_id"),
    ("accounts", "account", "account_id"),
    ("users", "user", "user_id"),
    ("campaigns", "campaign", "campaign_id"),
    ("email_sends", "user", "sender_user_id"),
    ("email_sends", "campaign", "campaign_id"),
]

ROLE_AND_ANY_USER = (
    ByName(send="owner", kind="role", overlapping=False),
    ByName(send="billing", kind="role", overlapping=False),
    ByName(send="any(user)", kind="any", overlapping=True),
)


def _own(model: str, entity: str, column: str) -> EntityWay:
    return EntityWay(model, entity, (Hop(entity, entity, "own_key", model, (column,), False),))


# ---------------------------------------------------------------- Row by row
@pytest.mark.parametrize("model,entity,column", OWN_KEYS)
def test_a_model_holding_a_plain_key_reaches_the_entity_by_own_key(pigeon, model, entity, column):
    way = _own(model, entity, column)
    assert default_way(pigeon, model, entity) == WayChoice(
        model, entity, way, "own_key", (way,), (), None
    )


@pytest.mark.parametrize("model,entity,column", OWN_KEYS)
def test_own_key_is_the_only_plain_way_of_a_model_that_holds_the_key(pigeon, model, entity, column):
    assert plain_ways(pigeon, model, entity) == (_own(model, entity, column),)


def test_email_sends_reaches_account_two_ways_and_the_package_route_picks_through_user(pigeon):
    assert default_way(pigeon, "email_sends", "account") == WayChoice(
        "email_sends",
        "account",
        THROUGH_USER,
        "package_route",
        (THROUGH_USER, THROUGH_CAMPAIGN),
        (),
        None,
    )


def test_plain_ways_from_email_sends_to_account_are_through_user_and_through_campaign(pigeon):
    assert set(plain_ways(pigeon, "email_sends", "account")) == {THROUGH_USER, THROUGH_CAMPAIGN}


def test_accounts_reaches_user_by_no_plain_way_and_offers_owner_billing_and_any_user(pigeon):
    assert default_way(pigeon, "accounts", "user") == WayChoice(
        "accounts",
        "user",
        None,
        None,
        (),
        ROLE_AND_ANY_USER,
        "graph.yml, under routes:  accounts -> user: as owner",
    )


@pytest.mark.parametrize("model", ["sms_sends", "credit_balances_daily", "campaigns"])
def test_a_model_reaching_account_by_own_key_offers_owner_billing_and_any_user_for_user(
    pigeon, model
):
    choice = default_way(pigeon, model, "user")
    assert (choice.way, choice.chosen_by, choice.ways, choice.by_name) == (
        None,
        None,
        (),
        ROLE_AND_ANY_USER,
    )


@pytest.mark.parametrize("model", ["sms_sends", "credit_balances_daily", "campaigns"])
def test_the_line_to_set_a_role_default_names_the_way_to_the_role(pigeon, model):
    # "As <role>" after "through" otherwise; the first reading is the example ("to_set_one offers
    # the first way as an example of the line")
    assert (
        default_way(pigeon, model, "user").to_set_one
        == f"graph.yml, under routes:  {model} -> user: through account as owner"
    )


@pytest.mark.parametrize("model", ["accounts", "sms_sends", "credit_balances_daily"])
def test_campaign_is_reached_from_account_side_tables_only_by_any_campaign(pigeon, model):
    assert default_way(pigeon, model, "campaign") == WayChoice(
        model,
        "campaign",
        None,
        None,
        (),
        (ByName(send="any(campaign)", kind="any", overlapping=True),),
        None,
    )


# ---------------------------------------------------------------- never backwards
@pytest.mark.parametrize(
    "model,entity",
    [
        ("accounts", "user"),
        ("sms_sends", "user"),
        ("credit_balances_daily", "user"),
        ("campaigns", "user"),
        ("accounts", "campaign"),
        ("sms_sends", "campaign"),
        ("credit_balances_daily", "campaign"),
        ("users", "campaign"),
    ],
)
def test_no_key_is_read_from_its_one_side_as_a_way(pigeon, model, entity):
    assert plain_ways(pigeon, model, entity) == ()


@pytest.mark.parametrize("model", PIGEON_MODELS)
@pytest.mark.parametrize("entity", PIGEON_ENTITIES)
def test_no_plain_or_default_way_has_an_any_or_role_hop_without_a_role_route(pigeon, model, entity):
    choice = default_way(pigeon, model, entity)
    ways = (
        list(plain_ways(pigeon, model, entity))
        + list(choice.ways)
        + ([choice.way] if choice.way else [])
    )
    assert all(h.kind not in ("any", "role") for w in ways for h in w.hops)


@pytest.mark.parametrize("model", PIGEON_MODELS)
@pytest.mark.parametrize("entity", PIGEON_ENTITIES)
def test_every_model_and_entity_gives_a_way_choice_never_an_exception(pigeon, model, entity):
    ways = plain_ways(pigeon, model, entity)
    choice = default_way(pigeon, model, entity)
    assert isinstance(ways, tuple) and all(isinstance(w, EntityWay) for w in ways)
    assert isinstance(choice, WayChoice)
    assert (choice.model, choice.entity) == (model, entity)
    assert set(choice.ways) == set(ways)


@pytest.mark.parametrize("model", PIGEON_MODELS)
@pytest.mark.parametrize("entity", PIGEON_ENTITIES)
def test_every_way_starts_at_its_model_ends_at_its_entity_and_has_a_hop(pigeon, model, entity):
    for way in plain_ways(pigeon, model, entity):
        assert (way.model, way.entity) == (model, entity)
        assert len(way.hops) >= 1
        assert way.hops[-1].entity == entity
        assert way.hops[0].kind == "own_key" and way.hops[0].model == model


@pytest.mark.parametrize("model", PIGEON_MODELS)
@pytest.mark.parametrize("entity", PIGEON_ENTITIES)
def test_a_way_never_passes_the_same_entity_twice(pigeon, model, entity):
    for way in plain_ways(pigeon, model, entity):
        landed = [h.entity for h in way.hops]
        assert len(landed) == len(set(landed))


@pytest.mark.parametrize("entity,chain", [("region", ["store", "region"]), ("store", ["store"])])
def test_a_way_never_passes_through_an_entity_the_table_holds_a_plain_key_of(
    held_midway, entity, chain
):
    # rule 3: deliveries holds order and store, so order.store.region and order.store are not ways
    assert [[h.name for h in w.hops] for w in plain_ways(held_midway, "deliveries", entity)] == [
        chain
    ]


# ---------------------------------------------------------------- hop count never decides
def test_without_the_routes_line_no_way_is_picked_between_two_ways(pigeon_no_routes):
    choice = default_way(pigeon_no_routes, "email_sends", "account")
    assert choice.way is None and choice.chosen_by is None
    assert set(choice.ways) == {THROUGH_USER, THROUGH_CAMPAIGN}
    assert choice.by_name == ()


def test_without_the_routes_line_the_reply_offers_the_line_that_sets_one(pigeon_no_routes):
    assert (
        default_way(pigeon_no_routes, "email_sends", "account").to_set_one
        == "graph.yml, under routes:  email_sends -> account: through user"
    )


def test_the_routes_line_does_not_add_or_remove_a_plain_way(pigeon, pigeon_no_routes):
    assert set(plain_ways(pigeon, "email_sends", "account")) == set(
        plain_ways(pigeon_no_routes, "email_sends", "account")
    )


# ---------------------------------------------------------------- rule 4: single way; role routes
def test_the_single_plain_way_is_the_default(chain):
    way = EntityWay(
        "order_items",
        "customer",
        (
            Hop("order", "order", "own_key", "order_items", ("order_id",), False),
            Hop("customer", "customer", "many_to_one", "orders", ("customer_id",), False),
        ),
    )
    assert default_way(chain, "order_items", "customer") == WayChoice(
        "order_items", "customer", way, "single_way", (way,), (), None
    )


def test_a_routes_line_ending_on_a_role_is_the_default(pigeon_role_routes):
    choice = default_way(pigeon_role_routes, "accounts", "user")
    assert choice.chosen_by == "package_route"
    assert choice.way == EntityWay(
        "accounts", "user", (Hop("owner", "user", "role", "accounts", ("owner_user_id",), False),)
    )
    assert choice.ways == () and choice.to_set_one is None


def test_a_routes_line_through_an_entity_then_a_role_is_the_default(pigeon_role_routes):
    choice = default_way(pigeon_role_routes, "campaigns", "user")
    assert choice.chosen_by == "package_route" and choice.to_set_one is None
    assert [(h.name, h.kind, h.model, h.columns) for h in choice.way.hops] == [
        ("account", "own_key", "campaigns", ("account_id",)),
        ("owner", "role", "accounts", ("owner_user_id",)),
    ]


def test_a_role_route_adds_no_plain_way(pigeon_role_routes):
    assert plain_ways(pigeon_role_routes, "sms_sends", "user") == ()


def test_a_routes_line_starting_from_a_role_key_wins_over_the_single_plain_way(
    role_route_over_single_way,
):
    plain = EntityWay(
        "gift_cards",
        "customer",
        (
            Hop("order", "order", "own_key", "gift_cards", ("order_id",), False),
            Hop("customer", "customer", "many_to_one", "orders", ("customer_id",), False),
        ),
    )
    routed = EntityWay(
        "gift_cards",
        "customer",
        (
            Hop("gift", "order", "role", "gift_cards", ("gift_order_id",), False),
            Hop("customer", "customer", "many_to_one", "orders", ("customer_id",), False),
        ),
    )
    assert default_way(role_route_over_single_way, "gift_cards", "customer") == WayChoice(
        "gift_cards", "customer", routed, "package_route", (plain,), (), None
    )


# ---------------------------------------------------------------- rule 3: link kinds
def test_a_one_to_one_link_is_crossed_from_its_one_side(one_to_one):
    choice = default_way(one_to_one, "events", "profile")
    assert choice.chosen_by == "single_way"
    assert [(h.name, h.entity, h.kind) for h in choice.way.hops] == [
        ("account", "account", "own_key"),
        ("profile", "profile", "one_to_one"),
    ]


def test_a_one_to_one_link_is_crossed_from_the_member_table_of_its_target(one_to_one):
    ways = plain_ways(one_to_one, "accounts", "profile")
    assert [[h.kind for h in w.hops] for w in ways] == [["own_key", "one_to_one"]]


def test_a_one_to_one_link_read_from_its_holder_is_own_key(one_to_one):
    assert default_way(one_to_one, "profiles", "account").chosen_by == "own_key"


def test_a_bridge_is_never_travelled_on_its_own(bridge):
    assert plain_ways(bridge, "accounts", "tag") == ()


def test_a_bridge_offers_the_far_side_by_any(bridge):
    choice = default_way(bridge, "accounts", "tag")
    assert choice.way is None
    assert choice.by_name == (ByName(send="any(tag)", kind="any", overlapping=True),)
    assert choice.to_set_one is None


def test_the_bridge_table_reaches_both_entities_by_own_key(bridge):
    assert default_way(bridge, "account_tags", "account").chosen_by == "own_key"
    assert default_way(bridge, "account_tags", "tag").chosen_by == "own_key"


def test_no_way_and_nothing_by_name_gives_an_empty_choice(key_shapes):
    # "No way and nothing by name": no plain way, no reading by name, no line
    assert default_way(key_shapes, "payments", "slot") == WayChoice(
        "payments", "slot", None, None, (), (), None
    )


# ---------------------------------------------------------------- key shapes and dated hops
def test_a_key_of_several_columns_is_carried_on_one_hop(key_shapes):
    (way,) = plain_ways(key_shapes, "payments", "daily_rate")
    (hop,) = way.hops
    assert hop.kind == "own_key" and hop.model == "payments"
    assert set(hop.columns) == {"currency", "rate_date"}


def test_a_derived_key_column_stands_on_the_hop_by_its_name(key_shapes):
    assert plain_ways(key_shapes, "matches", "slot") == (
        EntityWay(
            "matches", "slot", (Hop("slot", "slot", "own_key", "matches", ("slot_key",), False),)
        ),
    )


def test_a_link_held_by_a_dated_model_is_a_dated_hop(dated):
    (way,) = plain_ways(dated, "emails", "account")
    assert [(h.entity, h.kind, h.model, h.dated) for h in way.hops] == [
        ("user", "own_key", "emails", False),
        ("account", "many_to_one", "user_accounts", True),
    ]


def test_a_hop_on_a_model_with_no_valid_is_not_dated(pigeon):
    assert not any(h.dated for w in plain_ways(pigeon, "email_sends", "account") for h in w.hops)


# ---------------------------------------------------------------- arguments; the same answer twice
@pytest.mark.parametrize("function", [plain_ways, default_way])
@pytest.mark.parametrize(
    "model,entity", [("no_such_model", "account"), ("email_sends", "no_such_entity")]
)
def test_a_model_or_entity_the_package_does_not_have_is_a_key_error(
    pigeon, function, model, entity
):
    with pytest.raises(KeyError):
        function(pigeon, model, entity)


def test_the_same_arguments_give_equal_answers_in_any_order_of_calls(pigeon):
    pairs = [(m, e) for m in PIGEON_MODELS for e in PIGEON_ENTITIES]
    forward = {p: (plain_ways(pigeon, *p), default_way(pigeon, *p)) for p in pairs}
    backward = {p: (plain_ways(pigeon, *p), default_way(pigeon, *p)) for p in reversed(pairs)}
    assert forward == backward


def test_shadowed_ways_lists_indirect_paths_without_changing_plain_ways(held_midway):
    from semantic_rails._routing.ways import shadowed_ways

    # deliveries holds own keys for order and store, and order -> store exists on orders.
    assert [[h.name for h in w.hops] for w in plain_ways(held_midway, "deliveries", "store")] == [
        ["store"]
    ]
    assert default_way(held_midway, "deliveries", "store").chosen_by == "own_key"
    assert [
        [h.name for h in w.hops] for w in shadowed_ways(held_midway, "deliveries", "store")
    ] == [["order", "store"]]
    # When the model does not hold an own key for the target entity, shadowed_ways is empty.
    assert shadowed_ways(held_midway, "deliveries", "region") == ()


def test_shadowed_ways_stops_at_path_cap_on_dense_diamond_graph():
    from semantic_rails._routing.ways import _MAX_SHADOWED_WAYS, shadowed_ways
    from semantic_rails.loader import load_package_texts

    # 8-layer diamond: start -> (a0, b0) -> (a1, b1) -> ... -> target yields 2^8 = 256 paths.
    layers = 8
    entities = ["fact", "target"] + [f"n{i}_{side}" for i in range(layers) for side in ("a", "b")]
    links = ["  fact -> target: facts"]
    models = {
        "target": "table: target\nkeys: {id: primary target}\n",
    }
    # fact holds own keys for target and both layer-0 nodes
    fact_keys = ["fact_id: primary fact", "target_id: foreign target"]
    for side in ("a", "b"):
        fact_keys.append(f"n0_{side}_id: foreign n0_{side}")
        links.append(f"  fact -> n0_{side}: facts")
    models["facts"] = f"table: facts\nkeys: {{{', '.join(fact_keys)}}}\n"
    for i in range(layers):
        for side in ("a", "b"):
            node = f"n{i}_{side}"
            if i + 1 < layers:
                nxt_a, nxt_b = f"n{i + 1}_a", f"n{i + 1}_b"
                models[node] = (
                    f"table: {node}\n"
                    f"keys: {{id: primary {node}, a_id: foreign {nxt_a}, b_id: foreign {nxt_b}}}\n"
                )
                links.append(f"  {node} -> {nxt_a}: {node}")
                links.append(f"  {node} -> {nxt_b}: {node}")
            else:
                models[node] = (
                    f"table: {node}\nkeys: {{id: primary {node}, target_id: foreign target}}\n"
                )
                links.append(f"  {node} -> target: {node}")

    files = {
        "package.yml": "package: diamond\nwarehouse: duckdb\nschema: main\n",
        "graph.yml": f"entities: [{', '.join(entities)}]\nlinks:\n" + "\n".join(links) + "\n",
        **{f"models/{name}.yml": text for name, text in models.items()},
    }
    loaded = load_package_texts(files, root="diamond")
    assert loaded.package is not None, [f"{f.code}: {f.problem}" for f in loaded.findings]
    package = loaded.package._loaded
    assert len(plain_ways(package, "facts", "target")) == 1
    found = shadowed_ways(package, "facts", "target")
    assert len(found) == _MAX_SHADOWED_WAYS
