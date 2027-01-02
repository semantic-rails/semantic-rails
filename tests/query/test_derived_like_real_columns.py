"""A `derived:` column gets the verdict that a real column of the table gets in the same place.

One table: three columns with the same values (a real one, a renamed one, a computed one), listed in
`dimensions:` or not, under each kind of caller's view, in each place a call can name a column.
A measure reads each column, so the package names the real one also where it is not listed.
"""

import pytest

from semantic_rails import ArgumentInvalid, CallerView, catalog, query, values

MODEL = """table: customers
keys: {{customer_id: primary customer}}
derived:
  place: place_cd
  spot: if(spot_cd = 'Rome', 'Rome', spot_cd)
dimensions: [{listed}]
measures:
  customers_n: count()
  town_n: count() where town = 'Rome'
  place_n: count() where place = 'Rome'
  spot_n: count() where spot = 'Rome'
"""
SALES = """table: sales
keys: {sale_id: primary sale, customer_id: foreign customer}
measures: {sales_n: count()}
"""
TABLES = {
    "customers": (
        [("customer_id", "int"), *((c, "text") for c in ("plan", "town", "place_cd", "spot_cd"))],
        [(1, "a", "Rome", "Rome", "Rome"), (2, "b", "Oslo", "Oslo", "Oslo")],
    ),
    "sales": ([("sale_id", "int"), ("customer_id", "int")], [(1, 1), (2, 1), (3, 2)]),
}
# each column, and the real one behind it
COLUMNS = {"town": "town", "place": "place_cd", "spot": "spot_cd"}
LISTED = {
    True: "plan, town, place, spot, place_cd, spot_cd",
    False: "plan, place_cd, spot_cd",
}
VIEWS = {
    "no view": lambda name: None,
    "name hidden": lambda name: _hides(name),
    "name hidden through the entity": lambda name: _hides(f"customer.{name}"),
    "source hidden": lambda name: _hides(COLUMNS[name]),
    "no sql": lambda name: CallerView(sees_sql=False),
}
CALLS = {
    "by": lambda c: {"metrics": ["customers_n"], "by": [c]},
    "by, through the entity": lambda c: {"metrics": ["sales_n"], "by": [f"customer.{c}"]},
    "where": lambda c: {"metrics": ["customers_n"], "where": [f"{c} = 'Rome'"]},
    "where, through the entity": lambda c: {
        "metrics": ["sales_n"],
        "where": [f"customer.{c} = 'Rome'"],
    },
    "for": lambda c: {
        "metrics": ["sales_n"],
        "for": [f"customer with (customers_n where {c} = 'Rome') > 0"],
    },
    "order": lambda c: {"by": ["plan"], "order": [c]},
    "order, through the entity": lambda c: {"by": ["customer.plan"], "order": [f"customer.{c}"]},
    "listing": lambda c: {"by": [f"customer.{c}"]},
    "formula, sum": lambda c: {"metrics": [{"x": f"sum({c})"}]},
    "formula, count_distinct": lambda c: {
        "metrics": [{"x": f"count_distinct({c})"}, "customers_n"]
    },
    "formula, where": lambda c: {"metrics": [{"x": f"customers_n where {c} = 'Rome'"}]},
    "as a metric": lambda c: {"metrics": [c]},
}
PLACES = [*CALLS, "values", "catalog"]


def _hides(name):
    return CallerView(hidden_names=frozenset({name}))


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    graph = "entities: [sale, customer]\n"
    return {
        listed: duckdb_built(
            tmp_path_factory.mktemp("listed" if listed else "unlisted"),
            graph=graph,
            models={"sales": SALES, "customers": MODEL.format(listed=names)},
            tables=TABLES,
        )
        for listed, names in LISTED.items()
    }


def _verdict(built, place, name, view):
    """What the caller gets, with the column's own name taken out."""
    package, connection = built.package, built.connection
    try:
        if place == "values":
            found = values(package, f"customer.{name}", connection=connection, caller_view=view)
            refused = found.refusal.code if found.refusal is not None else None
            return refused, sorted(v.value for v in found.values or [])
        if place == "catalog":
            names = {e.name for e in catalog(package, caller_view=view).entries}
            return bool(names & {name, f"customer.{name}"})
        reply = query(package, CALLS[place](name), connection=connection, caller_view=view)
    except ArgumentInvalid:
        return "the view is invalid"
    if any(error.at == "caller_view.hidden_names" for error in reply.errors):
        return "the view is invalid"
    return reply.verdict, reply.reason, reply.rows, [e.at for e in reply.errors]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("name", ["place", "spot"])
def test_a_listed_column(built, name, view, place):
    real = _verdict(built[True], place, "town", VIEWS[view]("town"))
    assert _verdict(built[True], place, name, VIEWS[view](name)) == real


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("view", ["no view", "no sql"])
@pytest.mark.parametrize("name", ["place", "spot"])
def test_a_column_that_is_not_listed(built, name, view, place):
    real = _verdict(built[False], place, "town", VIEWS[view]("town"))
    assert _verdict(built[False], place, name, VIEWS[view](name)) == real


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("view", ["name hidden", "source hidden"])
@pytest.mark.parametrize("name", ["place", "spot"])
def test_a_hidden_column_that_is_not_listed_shows_nothing(built, name, view, place):
    """A view cannot name an unlisted real column, so there is no verdict to compare with."""
    assert _verdict(built[False], place, "town", _hides("town")) == "the view is invalid"
    found = _verdict(built[False], place, name, VIEWS[view](name))
    if place == "catalog":
        assert found is False
    elif place == "values":
        assert found == ("not_an_attribute", [])
    elif place == "order":
        # as for an unlisted real column: the word is no column of the result
        assert found == ("invalid_request", None, None, ["order[0]"])
    else:
        assert found[0] == "not_available" and found[2] is None


# ---------------------------------------------------------------- a clock
TICKETS = """table: tickets
keys: {{ticket_no: primary ticket}}
derived: {{opened: opened_at}}
clocks: [closed_at, opened]
dimensions: [{listed}]
measures: {{tickets: count()}}
"""
CLOCK_CALLS = {
    "by, in a listing": lambda c: {"by": [c]},
    "by, beside its entity": lambda c: {"by": ["ticket", c]},
    "by, with a metric": lambda c: {"metrics": ["tickets"], "by": [c]},
    "by, through the entity": lambda c: {"metrics": ["tickets"], "by": [f"ticket.{c}"]},
    "order": lambda c: {"by": ["ticket"], "order": [f"{c} desc"]},
    "order, with a metric": lambda c: {"metrics": ["tickets"], "by": ["kind"], "order": [c]},
    "formula, count_distinct": lambda c: {"metrics": [{"x": f"count_distinct({c})"}, "tickets"]},
    "formula, count_distinct alone": lambda c: {"metrics": [{"x": f"count_distinct({c})"}]},
    "formula, max": lambda c: {"metrics": [{"x": f"max({c})"}]},
    "formula, max beside a count": lambda c: {"metrics": [{"x": f"max({c})"}, "tickets"]},
    "where, through the entity": lambda c: {
        "by": ["kind"],
        "where": [f"ticket.{c} < '2026-03-01'"],
    },
}
CLOCK_FILTERS = {
    "where": lambda c: {
        "metrics": ["tickets"],
        "where": [f"{c} >= '2026-03-01'"],
        "time": {"grain": "year", "clock": c},
    },
    "where, in a listing": lambda c: {"by": ["ticket"], "where": [f"{c} >= '2026-03-01'"]},
    "a grain": lambda c: {"metrics": ["tickets"], "time": {"grain": "month", "clock": c}},
}


@pytest.fixture(scope="module")
def tickets(duckdb_built, tmp_path_factory):
    """A real clock and a derived one that hold the same moments, listed as dimensions or not."""
    moments = ["2026-01-31 12:00:00", "2026-03-01 00:00:00", "2026-03-31 23:00:00"]
    columns = [("ticket_no", "int"), ("kind", "text")]
    columns += [("closed_at", "timestamp"), ("opened_at", "timestamp")]
    rows = [(n, kind, at, at) for n, kind, at in zip((1, 2, 3), "aba", moments, strict=True)]
    return {
        listed: duckdb_built(
            tmp_path_factory.mktemp("tickets"),
            graph="entities: [ticket]\n",
            models={"tickets": TICKETS.format(listed=names)},
            tables={"tickets": (columns, rows)},
        )
        for listed, names in {True: "kind, closed_at, opened", False: "kind"}.items()
    }


def _clock_replies(tickets, call):
    """The reply for the derived clock and for the real one, the clock's name taken out."""
    for name in ("opened", "closed_at"):
        reply = query(tickets.package, call(name), connection=tickets.connection)
        errors = [(e.at, e.problem) for e in reply.errors]
        told = str((reply.message, errors, reply.instead)).replace(name, "CLOCK")
        yield reply.verdict, reply.reason, reply.rows, told


@pytest.mark.parametrize("place", CLOCK_CALLS)
def test_a_clock_is_no_column_to_split_or_sort_by(tickets, place):
    derived, real = _clock_replies(tickets[False], CLOCK_CALLS[place])
    assert derived == real
    assert derived[0] in ("not_available", "invalid_request") and derived[2] is None


@pytest.mark.parametrize("place", CLOCK_FILTERS)
def test_a_filter_or_a_period_on_a_clock(tickets, place):
    derived, real = _clock_replies(tickets[False], CLOCK_FILTERS[place])
    assert derived == real
    assert derived[2]


@pytest.mark.parametrize("place", ["by, in a listing", "by, beside its entity", "order"])
def test_a_clock_that_is_listed_is_a_column_too(tickets, place):
    derived, real = _clock_replies(tickets[True], CLOCK_CALLS[place])
    assert derived == real
    assert len(derived[2]) == 3


def test_a_day_is_the_same_in_a_metric_and_in_a_call(duckdb_built, tmp_path):
    """One condition on a derived clock counts one number, whoever writes it."""
    columns = [("ticket_no", "int"), ("kind", "text")]
    columns += [("closed_at", "timestamp"), ("opened_at", "timestamp")]
    moments = ["2026-03-31 00:00:00", "2026-03-31 23:00:00", "2026-04-01 00:00:00"]
    rows = [(n, "a", at, at) for n, at in enumerate(moments)]
    built = duckdb_built(
        tmp_path,
        graph="entities: [ticket]\n",
        models={"tickets": TICKETS.format(listed="kind").replace("closed_at, ", "")},
        metrics="that_day: tickets where opened = '2026-03-31'\n",
        tables={"tickets": (columns, rows)},
    )
    composed = {"x": "tickets where opened = '2026-03-31'"}
    counts = [
        query(built.package, {"metrics": metrics}, connection=built.connection).rows
        for metrics in (["that_day"], [composed], ["that_day", composed])
    ]
    assert counts[0] is not None and counts[0] == counts[1]
    assert counts[2] == [counts[0][0] * 2]
