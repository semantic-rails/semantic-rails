"""A call with many earlier periods reads its rows once more for each, and never twice as often.

Each `previous` and `rolling` is a join to rows moved forward in time. Read from the layer before
it, every one doubled the reads of the table where a CTE is run anew at each use, and DuckDB's plan
for ten of them did not fit in memory. A value that needs another earlier period still comes after
it: `previous(rolling(x))` reads the layer that holds the rolling total.
"""

import datetime as dt
import random
import re

import pytest

from semantic_rails import query

GRAPH = "entities: [sale]\n"
MODELS = {
    "sales": """table: sales
keys: {sale_id: primary sale}
clocks: [sold_on]
dimensions: [region]
measures:
  amount: sum(amount)
  sales: count()
"""
}
DAY = dt.date(2024, 1, 1)


def _rows(many: int) -> list[tuple]:
    pick = random.Random(50)
    return [
        (
            n,
            (DAY + dt.timedelta(days=pick.randint(0, 720))).isoformat(),
            pick.choice(["east", "west", "north", None]),
            pick.choice([None, *range(-5, 30)]),
        )
        for n in range(many)
    ]


SALES = _rows(60)  # few enough that a region has months without a row
TABLES = {
    "sales": (
        [("sale_id", "int"), ("sold_on", "date"), ("region", "text?"), ("amount", "int?")],
        SALES,
    )
}
TIME = {"grain": "month", "from": "2025-01", "to": "2025-12"}


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    return duckdb_built(tmp_path_factory.mktemp("sales"), graph=GRAPH, models=MODELS, tables=TABLES)


def _call(written: list[str], **more) -> dict:
    metrics = ["amount", *({f"x{n}": text} for n, text in enumerate(written))]
    return {"metrics": metrics, "by": ["region"], "time": TIME, "limit": 1000, **more}


def _columns(built, written: list[str], memory: str | None = None, **more) -> list[dict]:
    """For each text, its value by month and region."""
    connection = {**built.connection, "memory_limit": memory} if memory else built.connection
    out = query(built.package, _call(written, **more), connection=connection)
    assert out.rows is not None and out.not_measured == [], out.message
    return [
        {(str(row[0])[:7], row[1]): row[3 + n] for row in out.rows} for n in range(len(written))
    ]


def _reads(sql: str) -> int:
    """The reads of the table with each CTE run anew at each use."""
    bodies = dict(re.findall(r"^(?:WITH )?(\w+) AS \(\n(.*?)^\),?$", sql, re.M | re.S))
    outer = sql[sql.rindex("\n)\n") :]

    def count(body: str) -> int:
        names = re.findall(r"^(?:FROM|(?:\w+ )*JOIN) ([\w.`\"]+)", body, re.M)
        return sum(count(bodies[name]) if name in bodies else 1 for name in names)

    return count(outer)


@pytest.mark.parametrize("warehouse", ["clickhouse", "bigquery", "athena", "duckdb"])
def test_each_earlier_period_reads_the_table_once_more(package_writer, tmp_path, warehouse):
    package = package_writer(tmp_path / "p", warehouse, "shop", graph=GRAPH, models=MODELS)

    def reads(written: list[str]) -> int:
        return _reads(query(package, _call(written), dry_run=True).sql)

    earlier = [f"previous(amount, {n} months)" for n in range(1, 13)]
    assert [reads(earlier[:n]) for n in range(1, 13)] == list(range(2, 14))
    totals = [f"rolling(amount, {n} months)" for n in range(2, 14)]
    one, two, three, twelve = (reads(totals[:n]) for n in (1, 2, 3, 12))
    assert two - one == three - two and twelve == one + 11 * (two - one)


def test_a_value_that_needs_another_reads_the_layer_that_holds_it(package_writer, tmp_path):
    package = package_writer(tmp_path / "p", "clickhouse", "shop", graph=GRAPH, models=MODELS)

    def reads(many: int) -> int:
        inner = [f"rolling(amount, {n} months)" for n in range(2, 2 + many)]
        written = [text for x in inner for text in (x, f"previous({x}, 1 year)")]
        return _reads(query(package, _call(written), dry_run=True).sql)

    # n outer periods read a layer of n inner ones, so the reads grow with the square of n.
    counts = [reads(many) for many in range(1, 9)]
    steps = [after - before for before, after in zip(counts, counts[1:], strict=False)]
    assert len({after - before for before, after in zip(steps, steps[1:], strict=False)}) == 1


def _back(month: str, many: int) -> str:
    whole = int(month[:4]) * 12 + int(month[5:]) - 1 - many
    return f"{whole // 12}-{whole % 12 + 1:02d}"


@pytest.mark.parametrize("many", [*range(1, 9), 12])
def test_every_earlier_period_has_the_rows_own_total(built, many):
    """Worked out from the rows in plain Python: the sum of the region's amounts that many months
    before, blank where it has none. The call runs in the 1 GB a Query MCP server gives DuckDB:
    the LIMIT that `query` adds makes DuckDB copy each CTE, and nine did not fit."""
    own: dict = {}
    for _, day, region, amount in SALES:
        if amount is not None:
            key = day[:7], region
            own[key] = own.get(key, 0) + amount
    found = _columns(built, [f"previous(amount, {n} months)" for n in range(1, many + 1)], "1GB")
    for n, column in enumerate(found, 1):
        assert column
        assert column == {
            (month, region): own.get((_back(month, n), region)) for month, region in column
        }


NESTED = [
    "previous(rolling(amount, 3 months), 1 year)",
    "previous(ytd(amount), 1 month)",
    "previous(running(amount over all time), 2 months)",
    "previous(share(amount across region), 1 month)",
    "previous(rolling(amount / sales, 2 months), 1 month)",
    "rolling(amount, 3 months) - previous(rolling(amount, 3 months), 1 month)",
]


@pytest.mark.parametrize("fill", [None, "zero"])
def test_a_value_is_the_same_beside_others_as_alone(built, fill):
    """Whatever stands beside it, and in whichever order they are asked for."""
    more = {"time": {**TIME, "fill": fill}} if fill else {}
    written = [*NESTED, "previous(amount, 1 month)", "rolling(amount, 3 months)", "ytd(amount)"]
    beside = _columns(built, written, **more)
    assert _columns(built, written[::-1], **more)[::-1] == beside
    for text, column in zip(written, beside, strict=True):
        (alone,) = _columns(built, [text], **more)
        assert alone and {key: column[key] for key in alone} == pytest.approx(alone), text
