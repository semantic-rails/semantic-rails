"""Databricks reads `${name}` anywhere in a statement as a variable, in quotes too.

So no statement sent to Databricks holds the two characters `${` side by side:

- a text is written in parts, split between them, and `CONCAT` joins it back to what it was: a text
  of the call, of the package, and of a search;
- a table, a schema or a column named so is refused where the package loads, with the reason, on
  Databricks alone;
- a statement that holds the pair all the same is not sent, and the reply says why.

Databricks is not asked: an executor, or a stand-in for its driver, keeps what it is sent.
"""

from __future__ import annotations

import re
import sys
import types
from typing import Any

import pytest

from semantic_rails import export, package_files, profile, query, values
from semantic_rails._dialects import databricks
from semantic_rails._grammar import parser
from semantic_rails.loader import load_package_texts

TEXTS = {
    "package.yml": "package: post\nwarehouse: databricks\nschema: mail\n",
    "graph.yml": "entities: [send]\n",
    "models/sends.yml": """\
table: sends
keys: {send_id: primary send}
derived:
  kind: "if(subject = 'derived ${name}', 'then ${name}', 'else ${name}')"
dimensions: [subject, kind]
measures:
  sends: count()
  hellos: count() where subject = 'measure ${name}'
""",
    "metrics/shares.yml": "greeted: sends where send.subject = 'metric ${name}'\n",
}
# The pair alone, open, doubled, beside quotes and backslashes; and texts that only come near it.
GIVEN = [
    "Hi ${first_name}!",
    "${env:HOME}",
    "$${x}",
    "${",
    "${a}${b}",
    "${${a}}",
    "'${x}'",
    "${'}",
    "\\${x}",
    "x}${",
    "$",
    "a$",
    "{x}",
    "$ {x}",
]
OPTIONS = {"host": "fake.invalid", "http_path": "/sql/1.0/warehouses/1", "token": "not-a-token"}
_TEXT = r"'(?:[^'\\]|\\.)*'"


class Executor:
    supports_parameters = True

    def __init__(self) -> None:
        self.sent: list[str] = []

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.sent.append(sql)
        return []


class Driver(types.ModuleType):
    """In place of `databricks.sql`: a connection and a cursor that keep each text. A count
    is 1, the catalog holds the table `sends` with the columns `columns`, and nothing else is found."""

    def __init__(self, *columns: str) -> None:
        super().__init__("databricks.sql")
        self.columns = columns
        self.sent: list[str] = []
        self.description: list[tuple[str]] = [("found",)]
        self.rows: list[tuple[Any, ...]] = []

    def connect(self, **_: Any) -> Driver:
        return self

    cursor = connect

    def execute(self, sql: str) -> None:
        self.sent.append(sql)
        self.rows = []
        if "information_schema.tables" in sql:
            self.rows = [("main", "mail", "sends", "MANAGED")]
        elif "information_schema.columns" in sql:
            self.rows = [("main", "mail", "sends", name, "STRING") for name in self.columns]
        names = re.findall(r"\bAS `?(\w+)`?(?=,|\n|$)", sql.split("\nFROM")[0])
        self.description = [(name,) for name in names] or [("found",)]
        if "COUNT(" in sql and "GROUP BY" not in sql:
            self.rows = [(1,) * len(self.description)]

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        rows, self.rows = self.rows[:size], self.rows[size:]
        return rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.fetchmany(len(self.rows))

    def close(self) -> None:
        pass


@pytest.fixture
def driver(monkeypatch):
    def stand(*columns: str) -> Driver:
        module, parent = Driver(*columns), types.ModuleType("databricks")
        parent.sql = module  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "databricks", parent)
        monkeypatch.setitem(sys.modules, "databricks.sql", module)
        return module

    return stand


def loaded(**changed: str) -> Any:
    found = load_package_texts({**TEXTS, **changed})
    assert found.package is not None, found.findings
    return found.package


def quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def texts_read(sql: str) -> set[str]:
    """The texts of a statement as Databricks reads them, a `CONCAT` of texts joined."""

    def read(literal: str) -> str:
        return re.sub(r"\\(.)", r"\1", literal[1:-1])

    joined = re.compile(rf"CONCAT\(({_TEXT}(?:, {_TEXT})+)\)")
    found = {"".join(map(read, re.findall(_TEXT, m[1]))) for m in joined.finditer(sql)}
    return found | {read(literal) for literal in re.findall(_TEXT, joined.sub("", sql))}


# ---------------------------------------------------------------- a text
CALLS = {
    "a_filter": lambda t: {"metrics": ["sends"], "where": [f"subject = {t}"]},
    "a_list": lambda t: {"metrics": ["sends"], "where": [f"subject in ('b', {t})"]},
    "a_composition": lambda t: {"metrics": [{"mine": f"(sends where send.subject = {t}) / sends"}]},
    "having": lambda t: {
        "metrics": ["sends"],
        "by": ["subject"],
        "having": [f"subject = {t}"],
    },
}


@pytest.mark.parametrize("form", CALLS)
@pytest.mark.parametrize("text", GIVEN)
def test_a_text_of_a_call_is_written_in_parts_and_reads_as_it_is(form, text):
    connection = Executor()
    reply = query(loaded(), CALLS[form](quoted(text)), connection=connection)
    assert reply.verdict in ("defined", "composed"), reply.message
    assert connection.sent and not [sql for sql in connection.sent if "${" in sql]
    assert any(text in texts_read(sql) for sql in connection.sent), connection.sent


@pytest.mark.parametrize("text", GIVEN)
def test_a_search_is_written_in_parts(text):
    connection = Executor()
    page = values(loaded(), "send.subject", search=text, connection=connection)
    assert page.refusal is None and connection.sent
    assert not [sql for sql in connection.sent if "${" in sql]


OF_THE_PACKAGE = {
    "a_measure": ({"metrics": ["hellos"]}, {"measure ${name}"}),
    "a_metric": ({"metrics": ["greeted"]}, {"metric ${name}"}),
    "a_derived_column": (
        {"metrics": ["sends"], "by": ["kind"]},
        {"derived ${name}", "then ${name}", "else ${name}"},
    ),
}


@pytest.mark.parametrize("name", OF_THE_PACKAGE)
def test_a_text_of_the_package_is_written_in_parts(name):
    call, wanted = OF_THE_PACKAGE[name]
    connection = Executor()
    query(loaded(), call, connection=connection)
    assert connection.sent and not [sql for sql in connection.sent if "${" in sql]
    assert wanted <= set().union(*map(texts_read, connection.sent))


# ---------------------------------------------------------------- a name
MODEL = "models/sends.yml"
NAMES = {
    "a_table": (MODEL, "table: sends", "table: 'sends${x}'", "bad_value"),
    "a_schema": ("package.yml", "schema: mail", "schema: 'mail${x}'", "bad_value"),
    "a_column_of_a_derived_one": (MODEL, "if(subject =", 'if(\\"Sub ${x}\\" =', "bad_name"),
    "a_column_of_a_measure": (MODEL, "where subject =", 'where "Sub ${x}" =', "bad_name"),
}


def renamed(name: str) -> dict[str, str]:
    file, old, new, _ = NAMES[name]
    assert old in TEXTS[file]
    return {file: TEXTS[file].replace(old, new)}


@pytest.mark.parametrize("name", NAMES)
def test_a_name_is_refused_where_the_package_loads(name):
    file, _, _, code = NAMES[name]
    found = load_package_texts({**TEXTS, **renamed(name)})
    assert found.package is None
    (told,) = [finding for finding in found.findings if finding.severity == "error"]
    assert (told.code, told.file) == (code, file) and told.line
    assert "${" in told.problem and "variable" in told.problem and told.fix


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("warehouse", ["duckdb", "snowflake", "bigquery"])
def test_another_warehouse_takes_the_name(name, warehouse):
    texts = {**TEXTS, **renamed(name)}
    texts["package.yml"] = texts["package.yml"].replace("databricks", warehouse)
    found = load_package_texts(texts)
    assert found.package is not None, found.findings


# ---------------------------------------------------------------- the last check
@pytest.fixture
def written_as_it_is(monkeypatch):
    """A dialect that writes a text whole, and a load that takes any name."""

    def whole(_: Any, text: str) -> str:
        return databricks.backslash_quoted_string_literal(text)

    monkeypatch.setattr(databricks.DatabricksDialect, "quote_string_literal", whole)
    monkeypatch.setattr(package_files, "holds_a_variable", lambda *_: False)
    monkeypatch.setattr(parser, "holds_a_variable", lambda *_: False)


FILTER = {"metrics": ["sends"], "where": ["subject = '${x}'"]}
STOPPED = {
    "a_text_of_a_call": (FILTER, None),
    "a_text_of_the_package": ({"metrics": ["hellos"]}, None),
    "a_table": ({"metrics": ["sends"]}, "a_table"),
    "a_schema": ({"metrics": ["sends"]}, "a_schema"),
    "a_column": ({"metrics": ["hellos"]}, "a_column_of_a_measure"),
}


def _not_sent(error: Any, sent: list[str]) -> None:
    assert not [sql for sql in sent if "${" in sql]
    assert error is not None and "was not sent" in error.message and "${" in error.message


@pytest.mark.parametrize("name", STOPPED)
@pytest.mark.parametrize("own", [True, False], ids=["driver", "executor"])
def test_a_statement_that_holds_one_is_not_sent(written_as_it_is, driver, name, own):
    call, changed = STOPPED[name]
    package = loaded(**(renamed(changed) if changed else {}))
    fake, executor = driver(), Executor()
    reply = query(package, call, connection=OPTIONS if own else executor)
    assert (reply.verdict, reply.rows) == ("failed", None)
    _not_sent(reply.warehouse_error, fake.sent + executor.sent)


def test_nor_is_a_search_or_an_export(written_as_it_is, driver, tmp_path):
    fake = driver()
    page = values(loaded(), "send.subject", search="${x}", connection=OPTIONS)
    _not_sent(page.warehouse_error, fake.sent)
    report = export(loaded(), FILTER, tmp_path / "out.csv", connection=OPTIONS)
    assert (report.verdict, report.path) == ("failed", None)
    assert not list(tmp_path.iterdir())
    _not_sent(report, fake.sent)


def test_nor_is_a_profile_of_a_column_named_so(driver):
    """The profiler reads the names of the warehouse's catalog, which no package has checked."""
    fake = driver("send_id", "price ${x}")
    report = profile(loaded(), "sends", connection=OPTIONS)
    assert report.status == "failed" and fake.sent
    _not_sent(report.warehouse_error, fake.sent)


def test_what_is_written_in_parts_is_sent(driver):
    fake = driver()
    page = values(loaded(), "send.subject", search="${x}", connection=OPTIONS)
    assert page.warehouse_error is None, page.warehouse_error
    assert any("CONCAT(" in sql for sql in fake.sent)
    assert not [sql for sql in fake.sent if "${" in sql]
