"""check_view: the checks on a caller's view that need the package.

- A `row_conditions` key that is not an entity in graph.yml: `at` `caller_view.row_conditions.<entity>`; `fix`
  "Use an entity the package lists: <the package's entities, in graph.yml order, joined by ", ">." On Pigeon:
  "Use an entity the package lists: account, user, campaign."
- A condition that reads something other than the entity's key or a declared attribute of that entity:
  `at` `caller_view.row_conditions.<entity>.where`.
- A condition not in the filter grammar, or holding a literal value: `at` `....where`.
- A parameter used and not passed, passed and not used, an empty list: `at` `....params.<name>`. (A null is
  refused by Pydantic when the RowCondition is built: test_caller_view_models.py.)
- An attribute read by a condition that comes from a table with `valid:`: `at` `....where`.
- Every fault found is listed, one entry each.
- A row condition reads the entity's key and its declared attributes; a list value is matched with
  "in" ("two regions become a list").
- A name in `hidden_names` that the package does not define is ignored."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import pytest

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.refusal import CallError
from semantic_rails.seam import check_view

AT = "caller_view.row_conditions"
TENANT, OTHER_TENANT = (
    uuid.UUID("3f2b8c1e-7a4d-4e9b-9c0a-5d6e7f8a9b0c"),
    uuid.UUID("a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"),
)


def view(**conditions: tuple[str, dict]) -> CallerView:
    return CallerView(
        row_conditions={
            entity: RowCondition(where=where, params=params)
            for entity, (where, params) in conditions.items()
        }
    )


def ats(errors) -> list[str]:
    return sorted(e.at for e in errors)


# ------------------------------------------------------------------ sound views


@pytest.mark.parametrize(
    "sound",
    [
        CallerView(),
        view(account=("region = :region", {"region": "EU"})),
        view(user=("country = :country", {"country": "US"})),
        view(account=("region = :region", {"region": ["EU", "NA"]})),
        view(account=("account_id = :id", {"id": 7})),
        view(user=("user_id = :id", {"id": 3})),
        view(campaign=("channel = :channel", {"channel": "newsletter"})),
        view(account=("plan = :plan and region = :region", {"plan": "pro", "region": "EU"})),
        view(
            account=("region = :region", {"region": "EU"}),
            user=("country = :country", {"country": "US"}),
        ),
        CallerView(
            hidden_names=frozenset({"sms_cost", "delivery_rate", "account.region", "user", "owner"})
        ),
        CallerView(shared="none", sees_sql=False),
    ],
    ids=[
        "empty",
        "account_region",
        "user_country",
        "list_value",
        "account_key",
        "user_key",
        "campaign_channel",
        "two_parameters",
        "two_entities",
        "hidden_names",
        "shared_none_no_sql",
    ],
)
def test_a_sound_view_gives_no_fault(pigeon, sound):
    assert check_view(pigeon, sound) == ()


@pytest.mark.parametrize(
    "value",
    [
        "EU",
        7,
        True,
        False,
        TENANT,
        str(TENANT),
        ["EU", "NA"],
        [7, 11, 13],
        [TENANT, OTHER_TENANT],
        [TENANT],
    ],
    ids=[
        "str",
        "int",
        "bool_true",
        "bool_false",
        "uuid",
        "str_that_looks_like_a_uuid",
        "list_of_str",
        "list_of_int",
        "list_of_uuid",
        "list_of_one_uuid",
    ],
)
def test_a_value_of_a_type_that_binds_is_sound(pigeon, value):
    """String, integer, boolean and uuid, and a list of one of them (never of bool)."""
    assert check_view(pigeon, view(account=("account_id = :id", {"id": value}))) == ()


def test_check_view_returns_a_tuple_of_call_errors(pigeon):
    errors = check_view(pigeon, view(customer=("region = :region", {"region": "EU"})))
    assert isinstance(errors, tuple)
    assert errors and all(isinstance(e, CallError) for e in errors)


# ------------------------------------------------------------------ a key that is not an entity


@pytest.mark.parametrize(
    "key",
    ["customer", "accounts", "email_sends", "region"],
    ids=["unknown", "model_name", "model_name_2", "attribute_name"],
)
def test_a_condition_on_a_name_that_is_not_an_entity_is_at_its_key(pigeon, key):
    errors = check_view(pigeon, view(**{key: ("region = :region", {"region": "EU"})}))
    assert f"{AT}.{key}" in [e.at for e in errors]
    assert all(e.at == f"{AT}.{key}" or e.at.startswith(f"{AT}.{key}.") for e in errors)


def test_the_fix_for_an_unknown_entity_lists_the_package_entities_in_graph_order(pigeon):
    errors = check_view(pigeon, view(customer=("region = :region", {"region": "EU"})))
    assert [e.fix for e in errors if e.at == f"{AT}.customer"] == [
        "Use an entity the package lists: account, user, campaign."
    ]


# ------------------------------------------------------------------ the condition's words


@pytest.mark.parametrize(
    "entity, where, params",
    [
        ("account", "country = :country", {"country": "US"}),  # user's attribute
        ("account", "campaign_name = :name", {"name": "Spring"}),  # campaign's attribute
        (
            "account",
            "status = :status",
            {"status": "delivered"},
        ),  # a dimension of email_sends, no attribute
        ("account", "cost_usd = :cost", {"cost": 1}),  # a column no file lists as an attribute
        ("user", "region = :region", {"region": "EU"}),  # account's attribute
        ("user", "account_id = :id", {"id": 7}),  # another entity's key
        ("campaign", "plan = :plan", {"plan": "pro"}),  # account's attribute
        ("account", "owner_user_id = :owner", {"owner": 3}),  # A role key: never a condition
    ],
    ids=[
        "account_reads_country",
        "account_reads_campaign_name",
        "account_reads_status",
        "account_reads_cost_usd",
        "user_reads_region",
        "user_reads_account_key",
        "campaign_reads_plan",
        "account_reads_its_role_key",
    ],
)
def test_a_condition_that_reads_beyond_its_entity_is_at_its_where(pigeon, entity, where, params):
    errors = check_view(pigeon, view(**{entity: (where, params)}))
    assert [e.at for e in errors] == [f"{AT}.{entity}.where"]


def test_the_fix_for_a_word_beyond_the_entity_lists_its_key_then_its_attributes_sorted(pigeon):
    errors = check_view(pigeon, view(account=("country = :country", {"country": "US"})))
    assert [e.fix for e in errors] == [
        "A row condition on account reads only its key and its attributes: account_id, account_name, plan, region."
    ]


@pytest.mark.parametrize(
    "where",
    [
        "region = 'EU'",
        "region in ('EU', 'NA')",
        "account_id = 7",
        "region = :region and plan = 'pro'",
    ],
    ids=["text_literal", "in_list_literal", "number_literal", "literal_beside_parameter"],
)
def test_a_literal_in_a_condition_is_at_its_where(pigeon, where):
    params = {"region": "EU"} if ":region" in where else {}
    errors = check_view(pigeon, view(account=(where, params)))
    assert [e.at for e in errors] == [f"{AT}.account.where"]


@pytest.mark.parametrize(
    "where",
    [
        "region == :region",
        "region = :region and",
        "select * from accounts",
        "count() > :region",
        "",
    ],
    ids=["double_equals", "dangling_and", "sql", "aggregate", "empty"],
)
def test_a_condition_outside_the_filter_grammar_is_at_its_where(pigeon, where):
    errors = check_view(pigeon, view(account=(where, {"region": "EU"})))
    assert f"{AT}.account.where" in [e.at for e in errors]


def test_a_condition_reading_an_attribute_of_a_dated_table_is_at_its_where(pigeon_users_dated):
    errors = check_view(pigeon_users_dated, view(user=("country = :country", {"country": "US"})))
    assert [e.at for e in errors] == [f"{AT}.user.where"]


def test_a_condition_reading_the_key_of_an_entity_whose_table_is_dated_is_sound(pigeon_users_dated):
    assert check_view(pigeon_users_dated, view(user=("user_id = :id", {"id": 3}))) == ()


def test_a_condition_on_an_attribute_of_a_table_without_valid_is_sound_beside_a_dated_table(
    pigeon_users_dated,
):
    assert (
        check_view(pigeon_users_dated, view(account=("region = :region", {"region": "EU"}))) == ()
    )


# ------------------------------------------------------------------ parameters


def test_a_parameter_used_and_not_passed_is_at_its_name(pigeon):
    errors = check_view(pigeon, view(account=("region = :region", {})))
    assert [e.at for e in errors] == [f"{AT}.account.params.region"]


def test_a_parameter_passed_and_not_used_is_at_its_name(pigeon):
    errors = check_view(pigeon, view(account=("region = :region", {"region": "EU", "plan": "pro"})))
    assert [e.at for e in errors] == [f"{AT}.account.params.plan"]


def test_a_parameter_given_an_empty_list_is_at_its_name(pigeon):
    errors = check_view(pigeon, view(account=("region = :region", {"region": []})))
    assert [e.at for e in errors] == [f"{AT}.account.params.region"]


@pytest.mark.parametrize(
    "value",
    [
        1.5,
        Decimal("2.50"),
        dt.date(2026, 1, 1),
        dt.datetime(2026, 1, 1, 9, 30),
        [True, False],
        [True],
        ["EU", 7],
        [7, "7"],
        [True, 1],
        [TENANT, str(TENANT)],
        "E\ud800U",
        ["EU", "\udfff"],
    ],
    ids=[
        "float",
        "decimal",
        "date",
        "datetime",
        "list_of_bool",
        "list_of_one_bool",
        "list_of_str_and_int",
        "list_of_int_and_str",
        "list_of_bool_and_int",
        "list_of_uuid_and_str",
        "half_a_surrogate_pair",
        "list_with_half_a_surrogate_pair",
    ],
)
def test_a_value_that_cannot_bind_is_at_its_name(pigeon, value):
    """A float, Decimal, date or datetime; a list of bool; a list whose items are not all of one type
    (True beside 1 is two types: bool is told from int); a str that is not UTF-8."""
    errors = check_view(pigeon, view(account=("region = :region", {"region": value})))
    assert [e.at for e in errors] == [f"{AT}.account.params.region"]
    assert errors[0].problem.strip() and errors[0].fix.strip()


def test_a_value_that_cannot_bind_is_one_fault_beside_the_faults_of_the_other_parameters(pigeon):
    faulty = view(
        account=("plan = :plan and region = :region", {"plan": 1.5, "region": "EU"}),
        user=("country = :country", {"country": [True, False]}),
    )
    assert ats(check_view(pigeon, faulty)) == [
        f"{AT}.account.params.plan",
        f"{AT}.user.params.country",
    ]


def test_two_parameters_used_and_not_passed_are_two_faults(pigeon):
    errors = check_view(pigeon, view(account=("plan = :plan and region = :region", {})))
    assert ats(errors) == [f"{AT}.account.params.plan", f"{AT}.account.params.region"]


# ------------------------------------------------------------------ every fault, one entry each


def test_every_fault_in_the_view_is_listed_once(pigeon):
    faulty = view(
        account=("region = 'EU'", {}),
        user=("country = :country", {}),
        campaign=("channel = :channel", {"channel": "email", "plan": "pro"}),
    )
    assert ats(check_view(pigeon, faulty)) == sorted(
        [f"{AT}.account.where", f"{AT}.user.params.country", f"{AT}.campaign.params.plan"]
    )


def test_an_unknown_entity_is_listed_beside_the_faults_of_the_other_conditions(pigeon):
    faulty = view(customer=("region = :region", {"region": "EU"}), account=("region = 'EU'", {}))
    found = [e.at for e in check_view(pigeon, faulty)]
    assert found.count(f"{AT}.customer") == 1
    assert found.count(f"{AT}.account.where") == 1


def test_a_sound_condition_beside_a_faulty_one_adds_no_fault(pigeon):
    mixed = view(account=("region = :region", {"region": "EU"}), user=("country = :country", {}))
    assert [e.at for e in check_view(pigeon, mixed)] == [f"{AT}.user.params.country"]


@pytest.mark.parametrize(
    "faulty",
    [
        view(customer=("x = :x", {"x": 1})),
        view(account=("region = 'EU'", {})),
        view(account=("region = :region", {})),
        view(account=("((( :region", {"region": "EU"})),
        view(account=("country = :country", {"country": "US"})),
        view(account=("region = :region", {"region": []})),
    ],
    ids=[
        "unknown_entity",
        "literal",
        "missing_parameter",
        "garbage",
        "beyond_entity",
        "empty_list",
    ],
)
def test_every_call_error_has_an_at_a_problem_and_a_fix(pigeon, faulty):
    errors = check_view(pigeon, faulty)
    assert errors
    for e in errors:
        assert e.at.startswith(f"{AT}.")
        assert e.problem.strip()
        assert e.fix.strip()


def test_the_same_view_gives_the_same_faults_twice(pigeon):
    faulty = view(customer=("region = :region", {"region": "EU"}), account=("region = 'EU'", {}))
    assert check_view(pigeon, faulty) == check_view(pigeon, faulty)


# ------------------------------------------------------------------ the same on every warehouse
# "The order of the seam's checks is fixed, and it is the same on every warehouse: the view is
# checked (`check_view`), then ...". The view is checked before anything about binding, so its
# faults are the same on a warehouse that binds parameters and on one that binds none.
@pytest.mark.parametrize(
    "warehouse", ["pigeon_postgres", "pigeon_bigquery"], ids=["postgres", "bigquery"]
)
def test_a_view_has_the_same_faults_on_every_warehouse(request, pigeon, warehouse):
    faulty = view(
        customer=("region = :region", {"region": "EU"}),
        account=("region = 'EU'", {}),
        user=("country = :country", {}),
    )
    here = check_view(request.getfixturevalue(warehouse), faulty)
    assert here and here == check_view(pigeon, faulty)


@pytest.mark.parametrize(
    "warehouse", ["pigeon_postgres", "pigeon_bigquery"], ids=["postgres", "bigquery"]
)
def test_a_sound_row_condition_is_no_fault_of_the_view_on_a_warehouse_that_binds_nothing(
    request, warehouse
):
    # that BigQuery cannot bind it is `bind_view`'s refusal (`unsupported`), never a fault of the view
    sound = view(account=("region = :region", {"region": "EU"}))
    assert check_view(request.getfixturevalue(warehouse), sound) == ()
