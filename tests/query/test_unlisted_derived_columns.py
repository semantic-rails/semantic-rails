"""A `derived:` column that `dimensions` does not list is a raw column to a call.

The docs say of `dimensions`: "the columns a call may split or filter by; one not listed is a raw
column to a caller and refused". So `who`, a column of the visits' table or one their model
derives, listed or not:

- In every place of a call that can name a column, the derived one gets the reply the raw one
  gets, word for word, and no row. Listed, the same call answers.
- The package's own text reads it either way: a measure, a metric's `where`, `per` and `for`, and
  the contract. A call that adds the name to such a metric is refused.
- A derived column that is a clock or a key is one as before, listed or not.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import CallerView, export, export_contract, query, values

TABLES = {
    "visits": (
        [
            ("visit_id", "int"),
            ("patient_id", "int"),
            ("clinic", "text"),
            ("full_name", "text?"),
            ("who", "text?"),
            ("seen_at", "timestamp"),
        ],
        [
            (1, 1, "Hill", "Ada", "ADA", "2026-01-05 09:00:00"),
            (2, 2, "Hill", "Ben", "BEN", "2026-01-20 10:00:00"),
            (3, 1, "Quay", "Ada", "ADA", "2026-02-02 14:00:00"),
            (4, 3, "Quay", None, None, "2026-02-11 08:00:00"),
        ],
    ),
    "bills": (
        [("bill_id", "int"), ("visit_id", "int"), ("origin_id", "int")],
        [(1, 1, 1), (2, 3, 1), (3, 2, 2)],
    ),
    "patients": (
        [("patient_id", "int"), ("area", "text")],
        [(1, "North"), (2, "South"), (3, "North")],
    ),
}
VISITS = """\
table: visits
{derived}keys: {{visit_id: primary visit, patient_id: foreign patient}}
clocks: [seen_at]
dimensions: [{dimensions}]
measures:
  visits: count()
  named: sum(if(who is null, 0, 1)) as count
"""
OTHERS = {
    "bills": """\
table: bills
keys:
  bill_id: primary bill
  visit_id: foreign visit
  origin_id: foreign visit as origin
measures: {bills: count()}
""",
    "patients": """\
table: patients
keys: {patient_id: primary patient}
dimensions: [area]
""",
}
RAW, DERIVED = "", "derived: {who: upper(full_name)}\n"

ADA = "who = 'ADA'"
BY_VISIT = {"metrics": ["visits"], "by": ["visit"]}
# each place of a call that can name the column, and the answer when it is listed
CALLS: dict[str, tuple[dict[str, Any], list[list[Any]]]] = {
    "by": ({"metrics": ["visits"], "by": ["who"]}, [["ADA", 2], ["BEN", 1], [None, 1]]),
    "by_after_another": (
        {"metrics": ["visits"], "by": ["clinic", "who"]},
        [["Hill", "ADA", 1], ["Hill", "BEN", 1], ["Quay", "ADA", 1], ["Quay", None, 1]],
    ),
    "where": ({"metrics": ["visits"], "where": [ADA]}, [[2]]),
    "where_blank": ({"metrics": ["visits"], "where": ["who is null"]}, [[1]]),
    "where_inside_or": (
        {"metrics": ["visits"], "where": ["not (clinic = 'Quay' or who = 'BEN')"]},
        [[1]],
    ),
    "where_beside_a_column": ({"metrics": ["visits"], "where": ["clinic != who"]}, [[4]]),
    "having": ({"metrics": ["visits"], "by": ["who"], "having": [ADA]}, [["ADA", 2]]),
    "order": ({**BY_VISIT, "order": ["who desc", "visit"]}, [[2, 1], [1, 1], [3, 1], [4, 1]]),
    "for": (
        {"metrics": ["visits"], "for": [f"patient with (visits where {ADA}) > 0"]},
        [[2]],
    ),
    "for_members": ({"metrics": ["visits"], "for": ["who with visits > 1"]}, [[2]]),
    "a_listing": ({"by": ["who"]}, [["ADA"], ["BEN"], [None]]),
    "a_listing_of_rows": (
        {"by": ["who"], "distinct": False},
        [["ADA"], ["ADA"], ["BEN"], [None]],
    ),
    "a_listing_where": ({"by": ["clinic"], "where": ["who = 'BEN'"]}, [["Hill"]]),
    "a_listing_order": ({"by": ["visit"], "order": ["who desc", "visit"]}, [[2], [1], [3], [4]]),
    "a_formula_where": ({"metrics": [{"x": f"visits where {ADA}"}]}, [[2]]),
    "a_formula_where_of_a_part": ({"metrics": [{"x": f"(visits where {ADA}) / visits"}]}, [[0.5]]),
    "a_formula_per": ({"metrics": [{"x": "avg(visits per who)"}]}, [[1.5]]),
    "a_formula_count_distinct": (
        {"metrics": ["visits", {"x": "count_distinct(who)"}]},
        [[4, 2]],
    ),
    "a_formula_share": (
        {"metrics": [{"x": "share(visits across who)"}], "by": ["who"]},
        [["ADA", 0.5], ["BEN", 0.25], [None, 0.25]],
    ),
    "its_entity": (
        {"metrics": ["bills"], "by": ["visit.who"]},
        [["ADA", 2], ["BEN", 1]],
    ),
    "its_entity_in_where": ({"metrics": ["bills"], "where": [f"visit.{ADA}"]}, [[2]]),
    "its_entity_in_order": (
        {"by": ["bill"], "order": ["visit.who desc", "bill"]},
        [[3], [1], [2]],
    ),
    "a_role": ({"metrics": ["bills"], "by": ["origin.who"]}, [["ADA", 2], ["BEN", 1]]),
    "a_role_in_where": ({"metrics": ["bills"], "where": ["origin.who = 'BEN'"]}, [[1]]),
}
# what differs between two packages with nothing to do with the column
PACKAGE_OWN = {"revision", "time"}


@pytest.fixture(scope="module")
def practices(duckdb_built, tmp_path_factory):
    """The four packages: (raw or derived, listed or not)."""
    built = {}
    for derived in (RAW, DERIVED):
        for listed in (False, True):
            models = {
                "visits": VISITS.format(
                    derived=derived, dimensions="clinic, who" if listed else "clinic"
                ),
                **OTHERS,
            }
            built[derived, listed] = duckdb_built(
                tmp_path_factory.mktemp("practice"),
                graph="entities: [visit, bill, patient]\n",
                models=models,
                tables=TABLES,
                name="practice",
            )
    return built


def _reply(reply: Any) -> dict[str, Any]:
    return reply.model_dump(mode="json", exclude=PACKAGE_OWN)


@pytest.mark.parametrize("call", [call for call, _ in CALLS.values()], ids=list(CALLS))
def test_unlisted_it_gets_the_reply_of_a_raw_column(practices, call):
    raw, derived = practices[RAW, False], practices[DERIVED, False]
    got = query(derived.package, call, connection=derived.connection)
    assert got.verdict in ("not_available", "invalid_request"), got.rows
    assert (got.rows, got.sql) == (None, None)
    assert _reply(got) == _reply(query(raw.package, call, connection=raw.connection))


@pytest.mark.parametrize(("call", "rows"), list(CALLS.values()), ids=list(CALLS))
@pytest.mark.parametrize("derived", [RAW, DERIVED], ids=["raw", "derived"])
def test_listed_it_answers(practices, plain, derived, call, rows):
    built = practices[derived, True]
    got = query(built.package, call, connection=built.connection)
    assert plain(got.rows) == rows, got.message


@pytest.mark.parametrize(
    ("call", "reason", "message"),
    [
        ("by", "raw_column", "who is a column of these rows that is not listed."),
        ("where", "raw_column", "who is a column of these rows that is not listed."),
        ("a_formula_count_distinct", "raw_column", "who is not a declared dimension."),
        ("its_entity", "not_defined", "visit has no attribute who."),
        ("a_role", "not_defined", "visit has no attribute who."),
    ],
)
def test_the_refusal_says_that_the_column_is_not_listed(practices, call, reason, message):
    built = practices[DERIVED, False]
    got = query(built.package, CALLS[call][0], connection=built.connection)
    assert (got.verdict, got.reason, got.message) == ("not_available", reason, message)


def test_a_name_no_measure_reads_is_not_defined(practices, duckdb_built, tmp_path):
    """What the measures read is all the package knows of a table's columns."""
    text = VISITS.format(derived=DERIVED, dimensions="clinic").replace("who is", "full_name is")
    built = duckdb_built(
        tmp_path,
        graph="entities: [visit, bill, patient]\n",
        models={"visits": text, **OTHERS},
        tables=TABLES,
    )
    got = query(built.package, {"metrics": ["visits"], "by": ["who"]}, connection=built.connection)
    assert (got.reason, got.message) == ("not_defined", "who is not defined for these rows.")


def test_a_view_that_hides_another_name_refuses_it_too(practices):
    built = practices[DERIVED, False]
    view = CallerView(hidden_names=frozenset({"clinic"}))
    for call in ({"metrics": ["visits"], "by": ["who"]}, {"by": ["who"]}):
        got = query(built.package, call, connection=built.connection, caller_view=view)
        assert (got.verdict, got.rows) == ("not_available", None)


@pytest.mark.parametrize("name", ["who", "visit.who", "origin.who"])
def test_values_reads_a_listed_column_only(practices, name):
    raw, derived = (
        values(practices[kind, False].package, name, connection=practices[kind, False].connection)
        for kind in (RAW, DERIVED)
    )
    assert derived.refusal is not None and derived.values == []
    assert _reply(derived) == _reply(raw)
    built = practices[DERIVED, True]
    listed = values(built.package, name, connection=built.connection)
    assert listed.refusal is None and [v.value for v in listed.values][:2] == ["ADA", "BEN"]


@pytest.mark.parametrize("place", ["by", "where", "a_listing", "a_formula_where", "its_entity"])
def test_export_writes_a_listed_column_only(practices, tmp_path, place):
    call, rows = CALLS[place]
    refused, answered = tmp_path / "refused.csv", tmp_path / "answered.csv"
    built = practices[DERIVED, False]
    report = export(built.package, call, refused, connection=built.connection)
    assert report.verdict == "not_available" and not refused.exists()
    built = practices[DERIVED, True]
    report = export(built.package, call, answered, connection=built.connection)
    assert report.rows == len(rows) and answered.exists(), report.message


# ------------------------------------------------------------------ what the package's text reads
MEASURES = """\
  people: count_distinct(who)
  ada: count() where who = 'ADA'
  first_name: min(who)
"""
METRICS = """\
ada_visits: visits where who = 'ADA'
ada_share: (visits where who = 'ADA') / visits
visits_a_person: avg(visits per who)
ada_twice: ada_visits * 2
visits_of_ada:
  is: visits
  for: ["patient with (visits where who = 'ADA') > 0 over all time"]
"""
# each definition's answer, alone and for the clinics Hill and Quay
WRITTEN: dict[str, tuple[Any, Any, Any]] = {
    "named": (3, 2, 1),
    "people": (2, 2, 1),
    "ada": (2, 1, 1),
    "first_name": ("ADA", "ADA", "ADA"),
    "ada_visits": (2, 1, 1),
    "ada_share": (0.5, 0.5, 0.5),
    "visits_a_person": (1.5, 1, 1),
    "ada_twice": (4, 2, 2),
    "visits_of_ada": (2, 1, 1),
}


@pytest.fixture(scope="module", params=["clinic", "clinic, who"], ids=["unlisted", "listed"])
def written(request, duckdb_built, tmp_path_factory):
    """The practice with definitions that read the derived column, unlisted and listed."""
    text = VISITS.format(derived=DERIVED, dimensions=request.param) + MEASURES
    return duckdb_built(
        tmp_path_factory.mktemp("written"),
        graph="entities: [visit, bill, patient]\n",
        models={"visits": text, **OTHERS},
        metrics=METRICS,
        tables=TABLES,
    )


@pytest.mark.parametrize("name", list(WRITTEN))
def test_the_package_reads_it_listed_or_not(written, plain, name):
    alone, hill, quay = WRITTEN[name]
    got = query(written.package, {"metrics": [name]}, connection=written.connection)
    assert plain(got.rows) == [[alone]], got.message
    call = {"metrics": [name], "by": ["clinic"]}
    got = query(written.package, call, connection=written.connection)
    assert plain(got.rows) == [["Hill", hill], ["Quay", quay]], got.message


def test_a_call_builds_on_a_metric_that_reads_it(written, plain):
    call = {
        "metrics": [{"x": "ada_visits / visits"}, {"y": "ada_visits where clinic = 'Hill'"}],
        "for": ["patient with ada_visits > 0"],
    }
    got = query(written.package, call, connection=written.connection)
    assert plain(got.rows) == [[1, 1]], got.message


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["ada_visits"], "by": ["who"]},
        {"metrics": ["ada_visits"], "where": ["who = 'BEN'"]},
        {"metrics": [{"x": "ada_visits where who = 'BEN'"}]},
        {"metrics": ["visits_a_person"], "by": ["who"]},
    ],
    ids=["by", "where", "a_formula_where", "by_its_per"],
)
def test_the_call_does_not_name_what_the_metric_reads(written, call):
    got = query(written.package, call, connection=written.connection)
    if "clinic, who" in (written.folder / "models" / "visits.yml").read_text(encoding="utf-8"):
        assert got.rows is not None, got.message
    else:
        assert (got.verdict, got.reason, got.rows) == ("not_available", "raw_column", None)


def test_the_contract_lists_what_the_metrics_read_through_it(written):
    contract = export_contract(written.package, physical_types=False).model_dump(mode="json")
    resources = contract["semantic"]["packages"][0]["resources"]
    columns = {c["name"]: c["required_by"] for r in resources for c in r["columns"]}
    assert {f"metric:{name}" for name in ("ada_visits", "visits_a_person", "visits_of_ada")} <= set(
        columns["full_name"]
    )


# ------------------------------------------------------------------ clocks and keys
TICKETS = {
    "tickets": """\
table: tickets
derived: {opened: opened_at, person_key: "substr(person_ref, 3)"}
keys: {ticket_no: primary ticket, person_key: foreign person}
clocks: [opened]
dimensions: [kind]
measures: {tickets: count()}
""",
    "people": """\
table: people
keys: {person_no: primary person}
dimensions: [area]
""",
}


@pytest.fixture(scope="module")
def tickets(duckdb_built, tmp_path_factory):
    """Tickets whose clock and whose person's key are derived columns that nothing lists."""
    return duckdb_built(
        tmp_path_factory.mktemp("tickets"),
        graph="entities: [ticket, person]\n",
        models=TICKETS,
        metrics="march_tickets: tickets where opened >= '2026-03-01'\n",
        tables={
            "tickets": (
                [
                    ("ticket_no", "int"),
                    ("person_ref", "text"),
                    ("kind", "text"),
                    ("opened_at", "timestamp"),
                ],
                [
                    (1, "P-1", "bug", "2026-01-31 12:00:00"),
                    (2, "P-2", "ask", "2026-03-01 00:00:00"),
                    (3, "P-2", "bug", "2026-03-31 23:00:00"),
                ],
            ),
            "people": (
                [("person_no", "text"), ("area", "text")],
                [("1", "North"), ("2", "South")],
            ),
        },
    )


@pytest.mark.parametrize(
    ("call", "rows"),
    [
        (
            {"metrics": ["tickets"], "time": {"grain": "month"}},
            [["2026-01-01", 1], ["2026-03-01", 2]],
        ),
        (
            {"metrics": ["tickets"], "time": {"grain": "year", "clock": "opened"}},
            [["2026-01-01", 3]],
        ),
        ({"metrics": ["tickets"], "time": {"from": "2026-03", "to": "2026-03"}}, [[2]]),
        ({"metrics": ["tickets"], "where": ["opened >= '2026-03-01'"]}, [[2]]),
        ({"metrics": [{"x": "tickets where opened < '2026-03-01'"}]}, [[1]]),
        ({"by": ["kind"], "where": ["opened < '2026-03-01'"]}, [["bug"]]),
        ({"by": ["person"], "where": ["opened >= '2026-03-01'"]}, [["2"]]),
        ({"metrics": ["march_tickets"]}, [[2]]),
        ({"metrics": ["tickets"], "by": ["person"]}, [["1", 1], ["2", 2]]),
        ({"metrics": ["tickets"], "by": ["person.area"]}, [["North", 1], ["South", 2]]),
        ({"metrics": ["tickets"], "where": ["person = '2'"]}, [[2]]),
        ({"metrics": ["tickets", {"x": "count_distinct(person)"}]}, [[3, 2]]),
    ],
    ids=[
        "a_grain",
        "a_clock_named",
        "a_window",
        "where_on_the_clock",
        "a_formula_on_the_clock",
        "a_listing_on_the_clock",
        "a_listing_of_the_key_on_the_clock",
        "a_metric_on_the_clock",
        "by_the_key",
        "through_the_key",
        "where_on_the_key",
        "a_count_of_the_key",
    ],
)
def test_a_derived_clock_or_key_is_one_unlisted(tickets, plain, call, rows):
    got = query(tickets.package, call, connection=tickets.connection)
    assert plain(got.rows) == rows, got.message


def test_a_derived_key_is_named_by_its_entity(tickets):
    message = "person_key is a key column; a call names the entity person."
    for call in ({"metrics": ["tickets"], "by": ["person_key"]}, {"by": ["person_key"]}):
        got = query(tickets.package, call, connection=tickets.connection)
        assert (got.verdict, got.message, got.rows) == ("not_available", message, None)
