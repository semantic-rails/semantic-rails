"""Column summaries read from the page are the ones the statement gives.

When the page holds every row of a grouped answer with no time grain, `column_summaries` is not
sent and the engine reads the same values from the rows. Held here on random tables, on DuckDB
and on each live warehouse: every reply is the reply of the same call with the statement run, but
for the statement in `sql_also`. And the values no engine can be sure of run the statement."""

from __future__ import annotations

import datetime as dt
import json
import random

import pytest

from semantic_rails import _answer, query

GRAPH = "entities:\n  sale: {}\n"
MODELS = {
    "sales": """\
table: sales
keys: {sale_id: primary sale}
clocks: [sold_at]
dimensions: [region, kind, size, price_band, open, shipped_on, sold_at_minute]
derived: {sold_at_minute: sold_at, weight: units / 7}
measures:
  sales: count()
  units: sum(units)
  amount: sum(amount)
  mean_amount: avg(amount)
  weight: sum(weight)
  least_weight: min(weight)
  last_day: max(shipped_on)
  kinds: count_distinct(kind)
"""
}
COLUMNS = [
    ("sale_id", "int"),
    ("region", "text?"),
    ("kind", "text?"),
    ("size", "int?"),
    ("price_band", "money?"),
    ("open", "bool?"),
    ("shipped_on", "date?"),
    ("sold_at", "timestamp"),
    ("units", "int?"),
    ("amount", "money?"),
]
GROUPS = ["region", "kind", "size", "price_band", "open", "shipped_on", "sold_at_minute"]
METRICS = ["sales", "units", "amount", "mean_amount", "weight", "least_weight", "last_day", "kinds"]
METRICS_OF = {"ratio": "amount / units", "gap": "amount - 2 * units"}


def random_rows(seed: int, count: int) -> list[tuple]:
    pick = random.Random(seed)

    def maybe(value, blank):
        return None if pick.random() < blank else value

    rows = []
    for number in range(count):
        blank = pick.choice([0, 0.1, 0.5])
        day = dt.date(2026, 1, 1) + dt.timedelta(days=pick.randrange(12))
        rows.append(
            (
                number,
                maybe(pick.choice(["north", "South", "south", "é", "", "a b", "7"]), blank),
                maybe(pick.choice(["new", "used", "spare"]), blank),
                maybe(pick.randrange(-3, 4), blank),
                maybe(f"{pick.randrange(-500, 500) / 100:.2f}", blank),
                maybe(pick.random() < 0.5, blank),
                maybe(day.isoformat(), blank),
                f"2026-01-{pick.randrange(1, 28):02d} 10:{pick.randrange(60):02d}:00",
                maybe(pick.randrange(-10, 1000), blank),
                maybe(f"{pick.randrange(-10_000, 1_000_000) / 100:.2f}", blank),
            )
        )
    return rows


def random_calls(seed: int, count: int) -> list[dict]:
    pick, calls = random.Random(seed), []
    for _ in range(count):
        metrics: list = pick.sample(METRICS, pick.randrange(4))
        for name in pick.sample(sorted(METRICS_OF), pick.choice([0, 0, 1])):
            metrics.append({name: METRICS_OF[name]})
        calls.append(
            {
                "metrics": metrics,
                "by": pick.sample(GROUPS, pick.choice([1, 1, 2, 3])),
                "limit": pick.choice([5, 1000, 1000, 1000]),
                "where": pick.choice([[], [], ["kind = 'new'"], ["size > 1"], ["size > 90"]]),
            }
        )
    return calls


def held(package, connection, monkeypatch, calls) -> int:
    """Every call answers alike with the statement run and with the page read; how many of them
    read the page."""
    skipped = 0
    for call in calls:
        read = query(package, call, connection=connection)
        assert read.verdict in ("defined", "composed"), (call, read.message)
        with monkeypatch.context() as patch:
            patch.setattr(_answer, "local_summaries", lambda *_: None)
            ran = query(package, call, connection=connection)
        sent = [s.for_ for s in read.sql_also]
        assert [s.for_ for s in ran.sql_also if s.for_ in sent] == sent
        skipped += "column_summaries" not in sent
        a, b = (json.loads(r.model_dump_json(exclude={"sql_also"})) for r in (read, ran))
        for reply in (a, b):  # each run's own moment
            reply["time"].pop("now")
        assert a == b, call
        assert json.dumps(a["column_summaries"]) == json.dumps(b["column_summaries"])
    return skipped


def test_the_page_read_is_the_statement_run_on_duckdb(tmp_path, duckdb_built, monkeypatch):
    for seed, size in enumerate([4, 40, 400]):
        built = duckdb_built(
            tmp_path / str(seed),
            graph=GRAPH,
            models=MODELS,
            tables={"sales": (COLUMNS, random_rows(seed, size))},
        )
        calls = random_calls(seed, 25)
        assert held(built.package, built.connection, monkeypatch, calls) > 5


def test_the_page_read_is_the_statement_run_on_a_live_warehouse(live_warehouse, monkeypatch):
    package = live_warehouse.build(
        graph=GRAPH, models=MODELS, tables={"sales": (COLUMNS, random_rows(7, 40))}
    )
    assert held(package, live_warehouse.connection, monkeypatch, random_calls(7, 60)) > 5


ORDERS = {"metrics": ["orders"], "by": ["status"]}


@pytest.mark.parametrize(
    ("change", "read"),
    [
        ({}, True),
        ({"metrics": []}, True),  # a listing
        ({"by": []}, False),  # a total: the statement asks whether its source has rows
        ({"time": {"from": "2026-01", "to": "2026-03"}}, True),
        ({"time": {"from": "2026-01", "to": "2026-03", "grain": "month"}}, False),
        ({"limit": 1}, False),
        ({"offset": 1}, False),
        ({"show": ["orders"]}, False),
        ({"where": ["status = 'nowhere'"]}, False),  # no row: the types are the warehouse's
    ],
    ids=[
        "grouped",
        "a listing",
        "a total",
        "a window",
        "a grain",
        "a full page",
        "a later page",
        "a column hidden by show",
        "no row",
    ],
)
def test_the_statement_is_skipped_only_when_the_page_says_it_all(shop, change, read):
    result = query(shop.package, {**ORDERS, **change}, connection=shop.connection)
    assert result.verdict == "defined", result.message
    assert result.column_summaries is not None and result.not_measured == []
    assert ("column_summaries" not in [s.for_ for s in result.sql_also]) == read
    dry = query(shop.package, {**ORDERS, **change}, dry_run=True)  # what a run may send
    assert "column_summaries" in [s.for_ for s in dry.sql_also]


def test_an_executor_is_still_sent_the_statement(shop):
    import duckdb

    class Executor:
        db = duckdb.connect(shop.connection["path"], read_only=True)

        def execute(self, sql, params=()):
            cursor = self.db.execute(sql, list(params))
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    asked = query(shop.package, ORDERS, connection=Executor())
    read = query(shop.package, ORDERS, connection=shop.connection)
    assert "column_summaries" in [s.for_ for s in asked.sql_also]
    assert asked.column_summaries == read.column_summaries


def test_the_summaries_are_there_when_the_checks_time_is_over(shop, monkeypatch):
    monkeypatch.setattr(_answer, "_not_sent", lambda *_: "out_of_time")
    result = query(shop.package, ORDERS, connection=shop.connection)
    assert "total" in [entry.check for entry in result.not_measured]
    assert result.column_summaries["orders"].min is not None
