"""Caller row conditions on MotherDuck and DuckLake: DuckDB's own library is given each value beside
the statement. Only the connection is replaced: a database in memory stands in for the workspace of
one and the catalog of the other."""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, export, query
from semantic_rails import _connection_adapters as adapters
from semantic_rails.db_parts.duckdb_setup import NamespacedConnection
from semantic_rails.db_parts.motherduck import MotherDuckAdapter
from semantic_rails.errors import SemanticLayerError
from semantic_rails.sql_preparation import ParameterSlot, PreparedQuery

MOTHERDUCK = {"database": "shop", "token_env": "UNUSED_TOKEN"}
OPTIONS: dict[str, dict[str, str]] = {"motherduck": MOTHERDUCK, "ducklake": {}}
REGIONS = ["north", "O'Brien", "x' OR '1'='1", "back\\slash", "a ? b $1", "-- line\nbreak"]
MODELS = {
    "depots": "table: depots\nkeys:\n  depot_id: primary depot\n"
    "dimensions: [region]\nmeasures:\n  depots: count()\n"
}
DEPOTS = {"depots": ([("depot_id", "int"), ("region", "text")], list(enumerate(REGIONS, start=1)))}
CALL = {"metrics": ["depots"], "by": ["depot"]}


class Cursor:
    """A cursor of DuckDB's that notes each statement with the values it is given."""

    def __init__(self, connection: Any, sent: list[tuple[str, Any]]) -> None:
        self._cursor, self._sent = connection.cursor(), sent

    def cursor(self) -> Cursor:
        return Cursor(self._cursor, self._sent)

    def execute(self, sql: str, parameters: Any = None) -> Any:
        self._sent.append((sql, parameters))
        return self._cursor.execute(sql, parameters)

    def sql(self, sql: str, *, params: Any = None) -> Any:
        self._sent.append((sql, params))
        return self._cursor.sql(sql, params=params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


@pytest.fixture(params=OPTIONS)
def lake(request, tmp_path, monkeypatch, package_writer, table_sql):
    """The package, its connection, and the statements DuckDB is given."""
    package = package_writer(
        tmp_path, request.param, "yard", graph="entities: [depot]\n", models=MODELS, name="depots"
    )
    sent: list[tuple[str, Any]] = []
    with duckdb.connect(":memory:") as database:
        for statement in ("ATTACH ':memory:' AS shop", "USE shop", "CREATE SCHEMA yard"):
            database.execute(statement)
        for statement in table_sql("duckdb", "yard", DEPOTS):
            database.execute(statement)

        def connect(adapter: Any) -> None:
            assert adapter.engine == request.param
            adapter._conn = NamespacedConnection(Cursor(database, sent), "USE shop")

        monkeypatch.setattr(adapters, "_connect_now", connect)
        yield package, OPTIONS[request.param], sent


def view(where: str, value: Any) -> CallerView:
    return CallerView(row_conditions={"depot": RowCondition(where=where, params={"region": value})})


@pytest.mark.parametrize("number", range(1, len(REGIONS) + 1))
def test_a_value_picks_its_rows_and_is_in_no_statement(lake, number):
    package, connection, sent = lake
    region = REGIONS[number - 1]
    out = query(package, CALL, caller_view=view("region = :region", region), connection=connection)
    assert out.verdict == "defined", out.message
    assert out.rows == [[number, 1]]
    answers = [values for sql, values in sent if "/* semantic-rails: answer */" in sql]
    assert answers and all(list(values) == [region] for values in answers)
    assert not any(region in sql for sql, _ in sent)


def test_every_value_of_a_list_is_bound(lake):
    package, connection, _ = lake
    seen = view("region not in (:region)", REGIONS[1:])
    out = query(package, CALL, caller_view=seen, connection=connection)
    assert (out.verdict, out.rows) == ("defined", [[1, 1]]), out.message


def test_an_export_holds_the_rows_of_the_view(lake, tmp_path):
    package, connection, sent = lake
    target = tmp_path / "depots.csv"
    seen = view("region in (:region)", REGIONS[1:3])
    report = export(package, CALL, target, caller_view=seen, connection=connection)
    assert (report.verdict, report.rows) == ("defined", 2), report.message
    assert target.read_text().split() == ["depot,depots", "2,1", "3,1"]
    assert not any(region in sql for region in REGIONS[1:3] for sql, _ in sent)


@pytest.mark.parametrize(
    ("slots", "values"),
    [
        ((), ("x",)),
        ((ParameterSlot("a", "string"),), ()),
        ((ParameterSlot("a", "integer"),), ("7",)),
    ],
)
def test_values_that_do_not_fit_the_slots_are_refused_before_the_driver(monkeypatch, slots, values):
    monkeypatch.setattr(
        MotherDuckAdapter, "_create_connection", lambda _: pytest.fail("a connection was opened")
    )
    with pytest.raises(SemanticLayerError) as denied:
        MotherDuckAdapter(MOTHERDUCK).query_prepared(
            PreparedQuery("SELECT ?", parameters=slots), parameters=values
        )
    assert denied.value.code == "POLICY_DENIED"
