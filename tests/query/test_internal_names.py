"""The name of an `internal: true` definition is no name for a call.

The catalog lists none, and the docs say that such a name is `not_defined` and that a new column
may take any name the catalog does not list. So, on a small package of its own:

- Under a caller's view, of any kind, a call that writes an internal name gets the reply of a
  call that writes an unused one, in every place of a call.
- With no view the caller may be the package's author, who is told that the name is not defined
  for a call wherever it is read as a definition's.
- A new column may take the name. It is the column its formula says, beside a metric that reads
  the internal definition too.
- A metric that reads an internal definition answers as before, and a view that hides the
  internal name refuses it as it refuses any hidden name.
"""

from __future__ import annotations

import difflib
import json
from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, export, query

UNUSED = "zq_unused"
MODELS = {
    "sales": """\
table: sales
keys: {sale_id: primary sale, account_id: foreign account}
clocks: [sold_at, paid_at]
dimensions: [state, medium]
measures:
  sales: count() by sold_at
  taken: sum(amount) by sold_at as usd
  hush: {is: sum(amount) by sold_at, internal: true}
  hush_paid: {is: count(), internal: true}
  amount: {is: max(amount) by sold_at, internal: true}
""",
    "accounts": """\
table: accounts
keys: {account_id: primary account}
dimensions: [region]
measures:
  members: count()
  hush_members: {is: count(), internal: true}
""",
}
METRICS = """\
hush_rate: {is: hush / sales, internal: true}
open_rate: hush / sales
open_top: amount * 1
open_of_hush: hush_rate * 2
open_average: avg(hush per account)
open_when: {is: sales, for: [account with hush > 20 over all time]}
"""
# two measures, a metric, a measure of another table, and one spelled like the column it reads
INTERNAL = ["hush", "hush_paid", "hush_rate", "hush_members", "amount"]

VIEWS = {
    "an_empty_view": CallerView(),
    "a_view": CallerView(hidden_names=frozenset({"medium"})),
    "a_view_of_undefined_names": CallerView(
        hidden_names=frozenset({"medium"}), hidden_as="not_defined"
    ),
    "a_row_condition": CallerView(
        row_conditions={"account": RowCondition(where="region = :r", params={"r": "north"})},
        sees_sql=False,
    ),
}

DAY = {"grain": "day"}
# read as a definition's name, where the author is told
READ: dict[str, dict[str, Any]] = {
    "a_metric": {"metrics": ["NAME"]},
    "a_metric_beside_one_that_reads_it": {"metrics": ["open_of_hush", "NAME"]},
    "a_metric_by_a_date": {"metrics": ["NAME"], "time": {"grain": "month", "clock": "paid_at"}},
    "a_ratio": {"metrics": [{"x": "sales / NAME"}]},
    "a_filtered_measure": {"metrics": [{"x": "NAME where state = 'a'"}]},
    "a_statistic_of_it": {"metrics": [{"x": "avg(NAME per account)"}]},
    "a_statistic_per_it": {"metrics": [{"x": "avg(sales per NAME)"}]},
    "a_distinct_count": {"metrics": ["sales", {"x": "count_distinct(NAME)"}]},
    "a_window": {"metrics": [{"x": "rolling(NAME, 2 days)"}], "time": DAY},
    "a_share_of_it": {"metrics": [{"x": "share(NAME across state)"}], "by": ["state"]},
    "a_conversion_from_it": {
        "metrics": [{"x": "conversion(NAME, sales per account, within 7 days)"}]
    },
    "a_conversion_to_it": {
        "metrics": [{"x": "conversion(sales, NAME per account, within 7 days)"}]
    },
    "a_filter_in_a_formula": {"metrics": [{"x": "sales where NAME = 'a'"}]},
    "a_group": {"metrics": ["sales"], "by": ["NAME"]},
    "a_condition": {"metrics": ["sales"], "where": ["NAME > 1"]},
    "a_listing": {"by": ["NAME"]},
    "an_entity_filter": {"metrics": ["sales"], "for": ["account with NAME > 1"]},
    "an_order": {"metrics": ["sales"], "by": ["state"], "order": ["NAME desc"]},
}
# read as a new column's name, or as one of another kind
FREE: dict[str, dict[str, Any]] = {
    "a_new_name": {"metrics": [{"NAME": "sales * 2"}]},
    "a_new_name_used": {
        "metrics": ["open_rate", {"NAME": "sales * 2"}, {"y": "NAME + open_top"}],
        "by": ["state"],
        "order": ["NAME desc"],
        "having": ["NAME > 1"],
        "show": ["NAME", "y"],
    },
    "a_new_name_that_names_itself": {"metrics": [{"NAME": "NAME * 2"}]},
    "a_new_name_read_before_it_is_given": {"metrics": [{"y": "NAME + 1"}, {"NAME": "sales"}]},
    "a_new_name_given_twice": {"metrics": [{"NAME": "sales * 2"}, {"NAME": "sales"}]},
    "a_result_condition": {"metrics": ["sales"], "having": ["NAME > 1"]},
    "a_step": {"metrics": ["sales"], "by": ["account.NAME"]},
    "a_date": {"metrics": ["sales"], "time": {"grain": "month", "clock": "NAME"}},
    "a_date_of_no_period": {"metrics": ["open_rate"], "time": {"clock": "NAME"}},
    "a_text": {"metrics": ["sales"], "where": ["state = 'NAME'"]},
}


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    return duckdb_built(
        tmp_path_factory.mktemp("internal"),
        graph="entities: [account, sale]\n",
        models=MODELS,
        metrics=METRICS,
        tables={
            "sales": (
                [
                    ("sale_id", "int"),
                    ("account_id", "int"),
                    ("sold_at", "timestamp"),
                    ("paid_at", "timestamp"),
                    ("state", "text"),
                    ("medium", "text"),
                    ("amount", "int"),
                ],
                [
                    (1, 1, "2026-01-01 08:00:00", "2026-01-02 08:00:00", "a", "web", 10),
                    (2, 1, "2026-01-01 09:00:00", "2026-01-02 09:00:00", "b", "web", 14),
                    (3, 2, "2026-01-02 08:00:00", "2026-01-05 08:00:00", "a", "shop", 6),
                ],
            ),
            "accounts": (
                [("account_id", "int"), ("region", "text")],
                [(1, "north"), (2, "south")],
            ),
        },
    )


def _reply(built, call: dict[str, Any], name: str, view: CallerView | None, **more: Any) -> Any:
    asked = json.loads(json.dumps(call).replace("NAME", name))
    return query(built.package, asked, caller_view=view, connection=built.connection, **more)


def _dump(reply: Any, unused: str = "", name: str = "") -> Any:
    dumped = reply.model_dump(mode="json", by_alias=True, exclude={"seconds"})
    if dumped["time"] is not None:
        dumped["time"].pop("now", None)
    return json.loads(json.dumps(dumped).replace(unused, name)) if unused else dumped


@pytest.fixture
def one_spelling(monkeypatch):
    """The closest names are those spelled like the name asked for, so an unused name is matched
    as if it were spelled as the internal one it is compared with."""
    real = difflib.get_close_matches

    def spelled(name: str) -> None:
        monkeypatch.setattr(
            difflib,
            "get_close_matches",
            lambda word, *a, **k: real(word.replace(UNUSED, name), *a, **k),
        )

    return spelled


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("name", [n for n in INTERNAL if n != "amount"])
@pytest.mark.parametrize("place", [*READ, *FREE])
def test_under_a_view_an_internal_name_is_answered_as_an_unused_one(
    built, one_spelling, place, name, view
):
    one_spelling(name)
    call = {**READ, **FREE}[place]
    for dry_run in (False, True):
        replies = [_reply(built, call, n, VIEWS[view], dry_run=dry_run) for n in (name, UNUSED)]
        assert _dump(replies[0]) == _dump(replies[1], UNUSED, name)


def test_under_a_view_an_internal_name_spelled_like_a_column_is_that_column(built):
    """With no such measure, a formula that names the column is told so."""
    reply = _reply(built, READ["a_ratio"], "amount", VIEWS["a_view"])
    assert (reply.reason, reply.subject) == ("raw_column", "amount")


@pytest.mark.parametrize("name", INTERNAL)
@pytest.mark.parametrize("place", READ)
def test_with_no_view_the_author_is_told_the_name_is_not_for_a_call(built, place, name):
    reply = _reply(built, READ[place], name, None)
    assert (reply.verdict, reply.reason, reply.subject) == ("not_available", "not_defined", name)
    assert reply.message == f"{name} is not defined for a call."
    assert reply.statement_sent is False


@pytest.mark.parametrize("place", FREE)
def test_with_no_view_a_word_that_names_no_definition_is_any_word(built, one_spelling, place):
    one_spelling("hush")
    replies = [_reply(built, FREE[place], name, None) for name in ("hush", UNUSED)]
    assert _dump(replies[0]) == _dump(replies[1], UNUSED, "hush")


@pytest.mark.parametrize("view", [None, *VIEWS.values()], ids=["no_view", *VIEWS])
def test_a_new_column_under_an_internal_name_is_its_own_formula(built, view, tmp_path):
    call = {
        "metrics": ["open_rate", {"hush": "sales * 100"}, {"y": "hush + open_top"}, "open_average"],
    }
    reply = query(built.package, call, caller_view=view, connection=built.connection)
    north = view is not None and bool(view.row_conditions)
    assert [float(cell) for cell in reply.rows[0]] == (
        [12, 200, 214, 24] if north else [10, 300, 314, 15]
    )
    assert [column.basis for column in reply.columns] == [
        "defined",
        "composed",
        "composed",
        "defined",
    ]
    written = export(
        built.package,
        call,
        tmp_path / "rows.csv",
        connection=built.connection,
        caller_view=view,
    )
    assert written.verdict == "composed"
    assert (tmp_path / "rows.csv").read_text().splitlines()[0] == "open_rate,hush,y,open_average"


def test_what_a_check_says_of_a_new_column_is_apart_from_the_internal_measure(built):
    """`open_rate` reads the measure `hush`, and the new column counts accounts under its name."""
    call = {
        "metrics": ["open_rate", {"hush": "count_distinct(account)"}],
        "where": ["account.region = 'north'"],
    }
    reply = query(built.package, call, connection=built.connection)
    assert [float(cell) for cell in reply.rows[0]] == [12, 1]
    assert {entry.measure for entry in reply.unmatched} == {
        "hush",
        "sales",
        "count_distinct(account)",
    }
    assert {m.measure for m in reply.time.measures} == {"hush", "sales", "count_distinct(account)"}


def test_a_metric_over_an_internal_definition_answers_and_names_it(built):
    reply = _reply(built, {"metrics": ["open_of_hush", "open_when"]}, "", VIEWS["a_view"])
    assert [float(cell) for cell in reply.rows[0]] == [20, 2]
    assert {(d.name, d.internal) for d in reply.definitions_used if d.internal} == {
        ("hush", True),
        ("hush_rate", True),
    }


def test_a_view_that_hides_an_internal_name_refuses_it_as_a_hidden_one(built):
    view = CallerView(hidden_names=frozenset({"hush"}))
    reply = _reply(built, {"metrics": ["NAME"]}, "hush", view)
    assert reply.reason == "not_permitted"
    assert reply.not_permitted.names == ["hush"]
