"""Match each base event on all named keys within its own conversion window."""

import pytest

from semantic_rails import CallerView, export_contract, query

TIME = {"from": "2026-01-01", "to": "2026-01-01", "now": "2026-02-01T00:00:00Z"}


def conversion(keys):
    return f"conversion(actions, logins per {keys}, within 7 days)"


@pytest.fixture(scope="module")
def funnel(verifier_warehouse):
    columns = [
        ("user_id", "int"),
        ("account_id", "int?"),
        ("region", "text"),
        ("at_time", "timestamp"),
    ]
    start = "2026-01-01 12:00:00"
    package = verifier_warehouse.build(
        graph="entities: [action, login, user, account]",
        models={
            "actions": """table: actions
keys: {action_id: primary action, user_id: foreign user, account_id: foreign account}
clocks: [at_time]
dimensions: [region]
measures: {actions: count()}""",
            "logins": """table: logins
keys: {login_id: primary login, user_id: foreign user, account_id: foreign account}
clocks: [at_time]
dimensions: [region, kind]
measures: {logins: "count() where kind = 'success'"}""",
        },
        metrics=f"activation: {conversion('user + account')}",
        tables={
            "actions": (
                [("action_id", "int"), *columns],
                [
                    (1, 1, 10, "West", start),
                    (2, 1, 11, "West", start),  # same user, wrong account
                    (3, 2, 10, "West", start),  # same account, wrong user
                    (4, 3, 30, "East", start),
                    (5, 4, 40, "East", start),
                    (6, 5, 50, "East", start),
                    (7, 6, None, "North", start),
                    (8, 7, 70, "North", start),
                    (9, 7, 70, "South", "2026-01-02 00:00:00"),  # outside the call
                ],
            ),
            "logins": (
                [("login_id", "int"), *columns, ("kind", "text")],
                [
                    (1, 1, 10, "East", start, "success"),  # exact start
                    (2, 7, 70, "East", "2026-01-03 12:00:00", "success"),
                    (3, 7, 70, "East", "2026-01-03 12:00:00", "success"),
                    (4, 3, 30, "East", start, "failed"),
                    (5, 4, 40, "East", "2026-01-08 12:00:00", "success"),  # exact end
                    (6, 5, 50, "East", "2026-01-01 11:59:59", "success"),
                    (7, 6, None, "East", start, "success"),
                    (8, 7, 70, "East", "2026-01-08 11:59:59", "success"),
                ],
            ),
        },
    )

    def run(metric="activation", **kwargs):
        return query(
            package,
            {"metrics": [metric], "time": TIME, **kwargs},
            connection=verifier_warehouse.connection,
        )

    return package, run


def test_distinct_base_events_and_base_only_filters(funnel):
    _, run = funnel
    assert run().rows == [[2 / 8]]
    assert run(by=["region"]).rows == [["East", 0], ["North", 1 / 2], ["West", 1 / 3]]
    assert run({"rate": conversion("user + account")}, where=["region = 'West'"]).rows == [[1 / 3]]
    assert run({"rate": conversion("account + user")}).rows == [[2 / 8]]


def test_a_dimension_can_match_alone_or_alongside_entities(funnel):
    _, run = funnel
    metric = {"regional": conversion("region")}
    assert run(metric, by=["region"]).rows == [["East", 1], ["North", 0], ["West", 0]]
    assert run({"local": conversion("user + account + region")}).rows == [[0]]


def test_contract_tracks_each_matching_column_on_both_tables(funnel):
    package, _ = funnel
    contract = export_contract(package, physical_types=False).model_dump(mode="json")
    for model in contract["semantic"]["packages"][0]["resources"]:
        columns = {c["name"] for c in model["columns"] if "metric:activation" in c["required_by"]}
        assert {"user_id", "account_id"} <= columns


@pytest.mark.parametrize("hidden", ["account", "action.region", "login.region"])
def test_hidden_second_key_blocks_named_and_composed_conversions(funnel, hidden):
    package, _ = funnel
    metrics = ["activation"] if hidden == "account" else [{"rate": conversion("user + region")}]
    for metric in metrics:
        result = query(
            package,
            {"metrics": [metric], "time": TIME},
            caller_view=CallerView(hidden_names=frozenset({hidden})),
            dry_run=True,
        )
        assert result.reason == "not_permitted" and result.sql is None
