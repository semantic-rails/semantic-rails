"""Measures of two tables, by a key and a period, for a caller with a row condition.

What the reply says of its groups is joined on every column they are grouped by, blank meeting
blank. PostgreSQL and BigQuery compare the two columns as texts first, for the planner's sake, and
a call with a row condition was declined there. The expected rows are worked out in plain Python
from the rows the caller may see. Brand `b` has other rows at the same shops, and they count
nowhere.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = "entities: [brand, shop, refund, credit]\n"
MODELS = {
    "brands": "table: brands\nkeys: {brand_id: primary brand}\n",
    "refunds": """\
table: refunds
keys: {refund_id: primary refund, brand_id: foreign brand, shop_id: foreign shop}
clocks: [paid_on]
measures:
  refunds: count()
  refunded: sum(amount)
""",
    "credits": """\
table: credits
keys: {credit_id: primary credit, brand_id: foreign brand, shop_id: foreign shop}
clocks: [issued_on]
measures:
  credits: count()
  credited: sum(amount)
""",
}
REFUNDS = [
    (1, "a", 1, "2025-12-31", 10),
    (2, "a", 1, "2026-01-02", 20),
    (3, "a", 2, "2026-01-02", 30),
    (4, "a", None, "2026-02-14", 40),  # of no shop: a group of its own
    (5, "b", 1, "2026-01-02", 500),
    (6, "b", 3, "2026-03-05", 600),
    (7, "a", 1, "2026-04-01", 70),
]
CREDITS = [
    (1, "a", 1, "2026-01-02", 1),
    (2, "a", 2, "2026-01-31", 2),
    (3, "a", None, "2026-02-14", 3),
    (4, "a", 4, "2026-05-20", 4),  # a shop with no refund
    (5, "b", 2, "2026-01-02", 50),
    (6, "b", None, "2026-02-14", 60),
]


def _columns(name: str, day: str) -> list[tuple[str, str]]:
    of_each = [(name, "int"), ("brand_id", "text"), ("shop_id", "int?"), (day, "date")]
    return [*of_each, ("amount", "int")]


TABLES = {
    "brands": ([("brand_id", "text")], [("a",), ("b",)]),
    "refunds": (_columns("refund_id", "paid_on"), REFUNDS),
    "credits": (_columns("credit_id", "issued_on"), CREDITS),
}
BRAND_A = CallerView(row_conditions={"brand": RowCondition(where="brand = :t", params={"t": "a"})})
METRICS = ["refunds", "refunded", "credits", "credited"]


@pytest.fixture(scope="module")
def ask(verifier_warehouse):
    package = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)

    def run(call):
        out = query(package, call, connection=verifier_warehouse.connection, caller_view=BRAND_A)
        assert out.rows is not None and out.not_measured == [], out.message
        return out.rows

    return run


def _period(grain: str, day: str) -> str:
    """The first day of the period ``day`` lies in."""
    when = dt.date.fromisoformat(day)
    month = {"quarter": (when.month - 1) // 3 * 3 + 1, "year": 1}.get(grain, when.month)
    return when.replace(month=month, day=when.day if grain == "day" else 1).isoformat()


def _expected(grain: str | None, by: list[str]) -> dict[tuple[Any, ...], list[int]]:
    """For each group: how many refunds and what they come to, then the same of its credits."""
    found: dict[tuple[Any, ...], list[int]] = {}
    for table, at in ((REFUNDS, 0), (CREDITS, 2)):
        for _, brand, shop, day, amount in table:
            if brand != "a":
                continue
            group = (*([_period(grain, day)] if grain else []), *([shop] if by else []))
            row = found.setdefault(group, [0, 0, 0, 0])
            row[at] += 1
            row[at + 1] += amount
    return found


@pytest.mark.parametrize("by", [["shop"], []], ids=["by_shop", "no_key"])
@pytest.mark.parametrize("grain", ["day", "month", "quarter", "year", None])
def test_the_two_tables_meet_in_every_group(ask, grain, by):
    call: dict[str, Any] = {"metrics": METRICS, "by": by, "limit": 100}
    if grain:
        call["time"] = {"grain": grain, "from": "2025-12-31", "to": "2026-12-31"}
    found = {}
    for row in ask(call):
        *group, refunds, refunded, credits, credited = row
        if grain:
            group[0] = str(group[0])[:10]
        # A reply holds a sum that came back as a decimal as a text.
        found[tuple(group)] = [refunds, int(refunded), credits, int(credited)]
    assert found == _expected(grain, by)


@pytest.mark.parametrize(
    "warehouse, text",
    [("postgres", "TRIM(CAST({} AS TEXT), '-0.')"), ("bigquery", "CAST({} AS STRING)")],
    ids=["postgres", "bigquery"],
)
def test_the_texts_are_compared_and_the_types_read_first(package_writer, tmp_path, warehouse, text):
    package = package_writer(tmp_path / "p", warehouse, "shop", graph=GRAPH, models=MODELS)
    time = {"grain": "month", "from": "2026-01", "to": "2026-06"}
    call = {"metrics": ["refunds", "credits"], "by": ["shop"], "time": time}
    out = query(package, call, dry_run=True, caller_view=BRAND_A)
    assert out.verdict == "defined", out.message
    also = {each.for_: each.sql for each in out.sql_also}
    a, b = "answer.shop", "unfilled.shop"
    texts = " = ".join(f"COALESCE({text.format(side)}, '__sr_null__')" for side in (a, b))
    assert f"{texts} AND {a} IS NOT DISTINCT FROM {b}" in also["column_summaries"]
    assert "comparison_types" in also
