"""The dates a caller may use are the only dates its calls are answered by.

A package whose tables have several clocks is also written with some of them left out. Under a view
that hides those, with either value of `hidden_as`:

- A measure with one date left is answered by it, without asking, and the reply is the one the
  package with only that date gives: the rows, `clock_set_by`, the text, the file of an export.
- With two or more left, the reply asks, and offers those.
- It is the same rule wherever a date is chosen: a grain, a window, a `for` entry, a comparison,
  several measures, a composed metric, a listing, a snapshot, a date borrowed from another table
  and a lookup past `any()`.
- A date the package itself names, in a measure's `by` or a snapshot's `every`, is not replaced.
- With no view, or one that hides no date, nothing changes.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

import pytest

from semantic_rails import (
    CallerView,
    RowCondition,
    _answer,
    catalog,
    export,
    query,
    render_text,
    values,
)

pytestmark = pytest.mark.usefixtures("files_kept_open")

NOW = "2026-05-01T00:00:00Z"
GRAPH = """\
entities: [account, member, parcel, port]
links:
  member -> account: members
  parcel -> member: parcels
  parcel -> port: parcels
"""
MODELS = {
    "accounts": """\
table: accounts
keys:
  account_id: primary account
clocks: [opened_at]
dimensions: [plan]
measures:
  accounts: count()
""",
    "members": """\
table: members
keys:
  member_id: primary member
  account_id: foreign account
clocks: [joined_at, seen_at]
dimensions: [country]
measures:
  members: count()
""",
    "parcels": """\
table: parcels
keys:
  parcel_id: primary parcel
  member_id: foreign member
  port_id: foreign port
clocks: [sent_at, landed_at, paid_at, member.seen_at]
dimensions: [lane]
measures:
  parcels: count()
  weight: sum(kilos)
  paid: count() by paid_at
  landed: count() where landed_at is not null
""",
    "ports": """\
table: ports
keys:
  port_id: primary port
dimensions: [harbor]
""",
    "port_rates": """\
table: port_rates
keys:
  port_id: unique port
valid: [valid_from, valid_to]
dimensions: [tariff]
""",
    "levels": """\
table: levels
keys:
  member_id: foreign member
clocks: [as_of, loaded_at]
snapshot: {of: member, every: as_of}
measures:
  points: last(amount)
""",
}
METRICS = "weight_per_member: weight / members\nparcels_each: parcels / accounts\n"
TABLES = {
    "accounts": (
        [("account_id", "int"), ("opened_at", "timestamp"), ("plan", "text")],
        [[1, "2026-01-01 00:00:00", "free"], [2, "2026-02-02 00:00:00", "pro"]],
    ),
    "members": (
        [
            ("member_id", "int"),
            ("account_id", "int"),
            ("joined_at", "timestamp"),
            ("seen_at", "timestamp?"),
            ("country", "text"),
        ],
        [
            [10, 1, "2026-01-05 00:00:00", "2026-03-05 00:00:00", "no"],
            [11, 1, "2026-02-05 00:00:00", None, "pe"],
            [12, 2, "2026-01-20 00:00:00", "2026-02-20 00:00:00", "no"],
        ],
    ),
    "parcels": (
        [
            ("parcel_id", "int"),
            ("member_id", "int"),
            ("port_id", "int"),
            ("sent_at", "timestamp"),
            ("landed_at", "timestamp?"),
            ("paid_at", "timestamp?"),
            ("lane", "text"),
            ("kilos", "int"),
        ],
        [
            [100, 10, 1, "2026-01-06 00:00:00", "2026-02-06 00:00:00", "2026-04-01 00:00:00"]
            + ["air", 5],
            [101, 12, 1, "2026-01-07 00:00:00", "2026-03-08 00:00:00", None, "sea", 7],
            [102, 10, 2, "2026-02-07 00:00:00", None, "2026-02-09 00:00:00", "air", 1],
        ],
    ),
    "ports": ([("port_id", "int"), ("harbor", "text")], [[1, "north"], [2, "south"]]),
    "port_rates": (
        [
            ("port_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("tariff", "text"),
        ],
        [
            [1, "2025-01-01 00:00:00", "2026-02-01 00:00:00", "low"],
            [1, "2026-02-01 00:00:00", "2026-03-01 00:00:00", "mid"],
            [1, "2026-03-01 00:00:00", None, "high"],
            [2, "2025-01-01 00:00:00", None, "flat"],
        ],
    ),
    "levels": (
        [("member_id", "int"), ("as_of", "date"), ("loaded_at", "date"), ("amount", "int")],
        [
            [10, "2026-01-31", "2026-02-02", 3],
            [10, "2026-02-28", "2026-03-02", 4],
            [12, "2026-02-28", "2026-03-03", 9],
        ],
    ),
}
CLOCKS = {
    "members": ["joined_at", "seen_at"],
    "parcels": ["sent_at", "landed_at", "paid_at", "member.seen_at"],
    "levels": ["as_of", "loaded_at"],
}


@pytest.fixture(autouse=True)
def one_moment(monkeypatch):
    """The engine's clock stands still, so two replies are compared to the letter."""
    monkeypatch.setattr(_answer, "now_of", lambda call: dt.datetime.fromisoformat(NOW))


@pytest.fixture(scope="module")
def written(tmp_path_factory, duckdb_built):
    """The package, and the package with some of its clocks left out: `written("seen_at")`."""
    made: dict[tuple[str, ...], Any] = {}

    def package(*dates: str) -> Any:
        if dates not in made:
            models = dict(MODELS)
            for model, clocks in CLOCKS.items():
                left = [c for c in clocks if c not in dates and c.split(".")[-1] not in dates]
                before = f"clocks: [{', '.join(clocks)}]\n"
                assert before in models[model]
                models[model] = models[model].replace(before, f"clocks: [{', '.join(left)}]\n")
            if "paid_at" in dates:
                models["parcels"] = models["parcels"].replace("  paid: count() by paid_at\n", "")
            made[dates] = duckdb_built(
                tmp_path_factory.mktemp("dates"),
                graph=GRAPH,
                models=models,
                tables=TABLES,
                metrics=METRICS,
                name="harbor",
            )
        return made[dates]

    return package


def _view(*dates: str, hidden_as: Any = "not_permitted", **more: Any) -> CallerView:
    return CallerView(hidden_names=frozenset(dates), hidden_as=hidden_as, **more)


def _dump(reply: Any, *apart: str) -> dict[str, Any]:
    """The reply but for what differs between any two: its moment, and the files' revision."""
    dumped = reply.model_dump(
        mode="json", exclude={"seconds", "revision", "package_revision", "caller_view", *apart}
    )
    if dumped.get("timestamp"):
        dumped["time"].pop("now", None)
    return dumped


def _text(reply: Any) -> str:
    return re.sub(r"\b[0-9a-f]{12}\b|\d+\.\d+ ?s\b", "", render_text(reply))


BOTH = pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])

# hidden dates -> a measure of the table, and the one date left to it
ONE_LEFT = {
    ("seen_at",): ("members", "joined_at"),
    ("joined_at",): ("members", "seen_at"),
    ("landed_at", "paid_at", "seen_at"): ("weight", "sent_at"),
    ("sent_at", "landed_at", "paid_at"): ("weight", "member.seen_at"),
    ("loaded_at",): ("points", "as_of"),
}
CALLS: list[dict[str, Any]] = [
    {"metrics": ["NAME"]},
    {"metrics": ["NAME"], "time": {"grain": "month"}},
    {"metrics": ["NAME"], "time": {"from": "2026-02", "to": "2026-03"}},
    {"metrics": ["NAME"], "time": {"grain": "month", "from": "2026-01", "to": "2026-03"}},
    {"metrics": ["NAME"], "time": {"grain": "month", "clock": "LEFT"}},
    {"metrics": ["NAME"], "by": ["member.country"], "time": {"grain": "month"}},
    {"metrics": ["NAME", "accounts"], "time": {"grain": "month"}},
    {"metrics": [{"x": "previous(NAME, 1 month)"}], "time": {"grain": "month"}},
    {"metrics": [{"x": "rolling(NAME, 2 months)"}], "time": {"grain": "month"}},
    {"metrics": [{"x": "running(NAME)"}], "time": {"grain": "month"}},
    {"metrics": [{"x": "NAME / accounts"}]},
    {"metrics": ["accounts"], "for": ["account with NAME >= 1"]},
    {"metrics": ["accounts"], "for": ["account with NAME >= 1 in 2026-02"]},
    {"metrics": ["members"], "for": ["member with NAME >= 1 over all time"]},
    {"metrics": ["accounts"], "order": ["NAME desc"], "by": ["account.plan"]},
    {"metrics": ["weight_per_member"], "time": {"grain": "month"}},
    {"metrics": ["parcels_each"], "by": ["account.plan"]},
    {"metrics": ["accounts"], "by": ["any(member).country"]},
    {"metrics": ["accounts"], "by": ["any(member).any(parcel).port.tariff"]},
    {"metrics": ["members"], "by": ["any(parcel).port.tariff"], "time": {"grain": "month"}},
    {"metrics": ["accounts", "weight"], "by": ["account.any(member).any(parcel).port.tariff"]},
    {"metrics": ["NAME"], "by": ["any(parcel).port.tariff"]},  # the longer form is offered
    {"by": ["parcel.lane", "port.tariff"]},
    {"by": ["member.country"]},
]


# only the date `parcels` borrows is left, and it lists clocks of its own: see
# test_no_date_is_chosen_past_any_when_each_of_the_table_is_hidden
BORROWED = ("sent_at", "landed_at", "paid_at")
COMPARED = [
    pytest.param(dates, call, id=f"{' '.join(dates)}-{json.dumps(call)}")
    for dates in ONE_LEFT
    for call in CALLS
    if not (dates == BORROWED and "any(parcel).port.tariff" in json.dumps(call))
]


@BOTH
@pytest.mark.parametrize(("dates", "call"), COMPARED)
def test_a_reply_is_the_one_of_a_package_with_the_dates_left(written, dates, call, hidden_as):
    name, left = ONE_LEFT[dates]
    call = json.loads(json.dumps(call).replace("NAME", name).replace("LEFT", left))
    whole, only = written(), written(*dates)
    view = _view(*dates, hidden_as=hidden_as)
    for dry_run in (True, False):
        under = query(
            whole.package, call, caller_view=view, dry_run=dry_run, connection=whole.connection
        )
        reply = query(
            only.package, call, caller_view=_view(), dry_run=dry_run, connection=only.connection
        )
        assert _dump(under) == _dump(reply)
        assert _text(under) == _text(reply)
        assert not {*dates} & {*re.findall(r"\w+", under.model_dump_json() + render_text(under))}


@BOTH
@pytest.mark.parametrize("dates", ONE_LEFT, ids=" ".join)
def test_the_one_date_left_answers_without_asking(written, dates, hidden_as):
    name, left = ONE_LEFT[dates]
    built = written()
    for time in ({}, {"grain": "month"}, {"from": "2026-01", "to": "2026-03"}, {"clock": left}):
        reply = query(
            built.package,
            {"metrics": [name], "time": {**time, "now": NOW}},
            caller_view=_view(*dates, hidden_as=hidden_as),
            connection=built.connection,
        )
        assert reply.verdict == "defined"
        assert [(m.clock, m.clock_set_by) for m in reply.time.measures] == [(left, "only_clock")]


@BOTH
def test_the_listings_are_those_of_a_package_with_the_dates_left(written, tmp_path, hidden_as):
    for dates in ONE_LEFT:
        whole, only, view = written(), written(*dates), _view(*dates, hidden_as=hidden_as)
        entries = catalog(only.package).entries
        # a measure the package dates by a hidden clock is listed: it answers with no time
        pinned = {"paid"} if "paid_at" in dates else set()
        listed = {e.name for e in catalog(whole.package, caller_view=view).entries}
        assert listed == {e.name for e in entries} | pinned
        for entry in entries:
            if entry.kind not in ("dimension", "attribute", "entity"):
                continue
            under = values(whole.package, entry.name, caller_view=view, connection=whole.connection)
            reply = values(only.package, entry.name, connection=only.connection)
            assert _dump(under) == _dump(reply)
        for call in ({"metrics": [ONE_LEFT[dates][0]], "time": {"grain": "month"}},):
            files = tmp_path / f"{hidden_as}_a.csv", tmp_path / f"{hidden_as}_b.csv"
            under = export(
                whole.package, call, files[0], caller_view=view, connection=whole.connection
            )
            reply = export(only.package, call, files[1], connection=only.connection)
            assert _dump(under, "path") == _dump(reply, "path")
            assert files[0].read_bytes() == files[1].read_bytes()
            for file in files:
                file.unlink()


# ---------------------------------------------------------------- two or more left
@BOTH
@pytest.mark.parametrize(
    ("dates", "offered"),
    [
        (("seen_at",), ["sent_at", "landed_at", "paid_at"]),
        (("seen_at", "paid_at"), ["sent_at", "landed_at"]),
        (("sent_at", "landed_at"), ["paid_at", "member.seen_at"]),
    ],
)
def test_with_more_left_the_reply_offers_those(written, dates, offered, hidden_as):
    call = {"metrics": ["weight"], "time": {"grain": "month"}}
    under = query(
        written().package, call, caller_view=_view(*dates, hidden_as=hidden_as), dry_run=True
    )
    assert under.verdict == "more_than_one_meaning"
    assert under.message == (
        f"weight can be dated by {' or '.join(offered)}; name one in time.clock."
    )
    assert [option.send["time"]["clock"] for option in under.options] == offered
    reply = query(written(*dates).package, call, caller_view=_view(), dry_run=True)
    assert _dump(under) == _dump(reply)
    assert _text(under) == _text(reply)


# ---------------------------------------------------------------- a date the package names
def test_a_hidden_date_a_call_names_is_not_permitted(written):
    for clock in ("seen_at", "joined_at"):
        reply = query(
            written().package,
            {"metrics": ["members"], "time": {"clock": clock}},
            caller_view=_view(clock),
            dry_run=True,
        )
        assert (reply.verdict, reply.reason) == ("not_available", "not_permitted")
        assert reply.message == f"{clock} is not available to you."


@BOTH
def test_the_date_a_measure_names_is_not_replaced(written, hidden_as):
    for time in ({"grain": "month"}, {"from": "2026-01", "to": "2026-03"}):
        reply = query(
            written().package,
            {"metrics": ["paid"], "time": time},
            caller_view=_view("paid_at", "landed_at", "seen_at", hidden_as=hidden_as),
            dry_run=True,
        )
        assert (reply.verdict, reply.reason) == ("not_available", "not_permitted")
        assert "sent_at" not in reply.model_dump_json()


SNAPSHOT = {
    "members": """\
table: members
keys:
  member_id: primary member
clocks: [joined_at]
measures:
  members: count()
""",
    "scores": """\
table: scores
keys:
  member_id: foreign member
clocks: [as_of, loaded_at, checked_at]
snapshot: {of: member, every: as_of}
dimensions: [grade]
measures:
  points: last(amount)
  late_points: last(amount) by loaded_at
""",
}
SCORES = (
    [("member_id", "int"), ("as_of", "date"), ("loaded_at", "date"), ("checked_at", "date")]
    + [("grade", "text"), ("amount", "int")],
    [
        [10, "2026-01-31", "2026-02-02", "2026-02-03", "a", 3],
        [10, "2026-02-28", "2026-03-02", "2026-03-02", "b", 4],
        [12, "2026-02-28", "2026-03-03", "2026-01-04", "a", 9],
    ],
)


@pytest.fixture(scope="module")
def scores(tmp_path_factory, duckdb_built):
    """A snapshot kept by one date of three, with a measure its own line dates by another."""
    return duckdb_built(
        tmp_path_factory.mktemp("scores"),
        graph="entities: [member]\n",
        models=SNAPSHOT,
        tables={"members": TABLES["members"], "scores": SCORES},
        name="harbor",
    )


SNAPSHOT_CALLS: dict[str, dict[str, Any]] = {
    "the_measure": {"metrics": ["points"]},
    "beside_another_table": {"metrics": ["members", "points"]},
    "a_formula": {"metrics": [{"x": "points * 2"}]},
    "a_statistic": {"metrics": [{"x": "avg(points per member)"}]},
    "an_entity_filter": {"metrics": ["members"], "for": ["member with points > 1"]},
    "an_entity_filter_over_a_period": {
        "metrics": ["members"],
        "for": ["member with points > 1 over 2026-01"],
    },
}


@BOTH
@pytest.mark.parametrize("clock", [None, "loaded_at", "checked_at"])
@pytest.mark.parametrize("time", [{}, {"grain": "month"}, {"from": "2026-01", "to": "2026-03"}])
@pytest.mark.parametrize("call", SNAPSHOT_CALLS.values(), ids=SNAPSHOT_CALLS)
def test_the_date_a_snapshot_is_kept_by_is_not_replaced(scores, call, time, clock, hidden_as):
    """With a window or without, and whichever other date of the table the call names."""
    reply = query(
        scores.package,
        {**call, "time": time if clock is None else {**time, "clock": clock}},
        caller_view=_view("as_of", hidden_as=hidden_as),
        dry_run=True,
    )
    assert (reply.verdict, reply.reason) == ("not_available", "not_permitted")
    assert reply.message == "points is not available to you."
    assert reply.not_permitted is not None
    assert reply.not_permitted.fix == "Ask without points."
    assert reply.options == []
    assert "as_of" not in reply.model_dump_json()


@BOTH
def test_the_catalog_lists_no_date_for_it(scores, hidden_as):
    listed = catalog(scores.package, caller_view=_view("as_of", hidden_as=hidden_as))
    clocks = {e.name: e.clocks for e in listed.entries if e.kind == "measure"}
    assert clocks["points"] == []
    assert clocks["late_points"] == ["loaded_at"]


@BOTH
@pytest.mark.parametrize("time", [{}, {"grain": "month"}, {"from": "2026-01", "to": "2026-03"}])
def test_a_snapshot_answers_what_does_not_read_the_hidden_date(scores, time, hidden_as):
    """A measure its own line dates by another."""
    call = {"metrics": ["late_points"], "time": time}
    replies = [
        query(scores.package, call, caller_view=view, connection=scores.connection)
        for view in (_view("as_of", hidden_as=hidden_as), None)
    ]
    assert replies[0].verdict == "defined"
    assert replies[0].rows == replies[1].rows != []


@BOTH
def test_a_listing_of_a_snapshot_is_refused_with_its_hidden_date(scores, hidden_as):
    view = _view("as_of", hidden_as=hidden_as)
    call = {"by": ["grade"]}
    reply = query(scores.package, call, caller_view=view, connection=scores.connection)
    assert (reply.verdict, reply.reason) == ("not_available", "not_permitted")
    assert reply.message == "A listing by grade is not available to you."
    assert "as_of" not in reply.model_dump_json()


@BOTH
@pytest.mark.parametrize("time", [{}, {"grain": "month"}, {"from": "2026-01", "to": "2026-03"}])
def test_a_snapshot_is_dated_by_its_own_date_when_the_others_are_hidden(scores, time, hidden_as):
    under = query(
        scores.package,
        {"metrics": ["points"], "time": time},
        caller_view=_view("loaded_at", "checked_at", hidden_as=hidden_as),
        connection=scores.connection,
    )
    named = query(
        scores.package,
        {"metrics": ["points"], "time": {**time, "clock": "as_of"}},
        connection=scores.connection,
    )
    assert under.verdict == "defined"
    assert under.rows == named.rows != []


# ---------------------------------------------------------------- what stays as it was
@BOTH
def test_a_measure_defined_by_a_hidden_date_keeps_its_rows(written, hidden_as):
    """Its definition is built from every clock of its table, whichever the caller may use."""
    built = written()
    dates = ("landed_at", "paid_at", "seen_at")
    call = {"metrics": ["landed"], "time": {"grain": "month"}}
    under = query(
        built.package,
        call,
        caller_view=_view(*dates, hidden_as=hidden_as),
        connection=built.connection,
    )
    named = query(
        built.package,
        {**call, "time": {"grain": "month", "clock": "sent_at"}},
        connection=built.connection,
    )
    assert under.rows == named.rows == [["2026-01-01", 2]]
    assert under.sql is None
    # with a lookup past any() of the same table, no date is chosen for it
    past = query(
        built.package,
        {"metrics": ["landed"], "by": ["member.any(parcel).port.tariff"]},
        caller_view=_view(*dates, hidden_as=hidden_as),
        dry_run=True,
    )
    assert (past.verdict, past.reason) == ("not_available", "unsupported")
    assert not {*dates} & {*re.findall(r"\w+", past.model_dump_json())}


@BOTH
def test_no_date_is_chosen_past_any_when_each_of_the_table_is_hidden(written, hidden_as):
    call = {"metrics": ["accounts"], "by": ["any(member).any(parcel).port.tariff"]}
    reply = query(
        written().package, call, caller_view=_view(*BORROWED, hidden_as=hidden_as), dry_run=True
    )
    assert (reply.verdict, reply.reason) == ("not_available", "unsupported")
    assert reply.message.startswith("the call cannot be answered as written")
    assert not {*BORROWED} & {*re.findall(r"\w+", reply.model_dump_json())}


@BOTH
def test_a_row_condition_holds_on_the_date_left(written, hidden_as):
    more = {"row_conditions": {"port": RowCondition(where="harbor = :h", params={"h": "north"})}}
    whole, only = written(), written("seen_at", "paid_at", "landed_at")
    call = {"metrics": ["weight"]}
    under = query(
        whole.package,
        call,
        caller_view=_view("seen_at", "paid_at", "landed_at", hidden_as=hidden_as, **more),
        connection=whole.connection,
    )
    reply = query(only.package, call, caller_view=_view(**more), connection=only.connection)
    assert under.rows == reply.rows == [[12]]
    assert _dump(under) == _dump(reply)


@BOTH
@pytest.mark.parametrize("call", CALLS, ids=json.dumps)
def test_a_view_that_hides_no_date_changes_nothing(written, call, hidden_as):
    call = json.loads(json.dumps(call).replace("NAME", "weight").replace("LEFT", "sent_at"))
    built = written()
    under = query(
        built.package,
        call,
        caller_view=_view("harbor", hidden_as=hidden_as),
        connection=built.connection,
    )
    assert _dump(under) == _dump(query(built.package, call, connection=built.connection))
