"""What an application that embeds the engine relies on: one test for each promise.

The tests use the public names of `semantic_rails` and the documented fields of a reply, on a small
shop of their own (`shop/`, and its data in `shop.sql`). They need nothing else of this repository.
An application sees a change of one of these promises as a break, so a pull request that has to
change a test here says so in its changelog fragment.

`questions.yml` holds questions about the shop and the facts of the reply that each got. A fact that
changes fails the test; a new field, or other words, do not. No test run writes the file. To change
a reply on purpose, run this file as a program and read the diff:

    uv run python tests/smoke/embedding/test_embedding.py
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import pytest
import yaml

import semantic_rails as engine

HERE = Path(__file__).parent
QUESTIONS = HERE / "questions.yml"
RECORDED = yaml.safe_load(QUESTIONS.read_text(encoding="utf-8"))
BY_COUNTRY = RECORDED["revenue and orders by country"]["call"]

# The fields an application reads: of an answer, of a refusal, and of a list of names or values.
FIELDS = (
    "verdict", "reason", "message", "columns", "rows", "rows_total", "next_offset", "time",
    "unmatched", "definitions_used", "tables_read", "options", "closest", "instead", "errors",
    "not_permitted", "refusal", "entries", "values", "total",
)  # fmt: skip
# Help in words, and the suggestions, which the engine may make better: said, and no fact.
WORDING = {"message", "problem", "fix", "means", "closest", "instead"}


def build_warehouse(path: Path) -> dict[str, str]:
    with duckdb.connect(str(path)) as connection:
        connection.execute((HERE / "shop.sql").read_text(encoding="utf-8"))
    return {"path": str(path)}


@pytest.fixture(scope="module")
def shop() -> engine.Package:
    return engine.load_package(HERE / "shop")


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory) -> dict[str, str]:
    return build_warehouse(tmp_path_factory.mktemp("embedding") / "shop.duckdb")


@pytest.fixture
def empty_warehouse(tmp_path) -> dict[str, str]:
    """One that fails every statement, with an error that names the missing table."""
    duckdb.connect(str(tmp_path / "empty.duckdb")).close()
    return {"path": str(tmp_path / "empty.duckdb")}


def edited(folder: Path, file: str, old: str, new: str) -> Path:
    """A copy of the shop with one line changed."""
    shutil.copytree(HERE / "shop", folder)
    text = (folder / file).read_text(encoding="utf-8")
    assert old in text
    (folder / file).write_text(text.replace(old, new), encoding="utf-8")
    return folder


def said(reply) -> dict:
    """The fields of a reply that an application reads, but for the moment it was made."""
    data = reply.model_dump(mode="json")
    if data.get("time"):
        data["time"].pop("now")
    return {field: data[field] for field in FIELDS if field in data}


# ---------------------------------------------------------------- a package and its next version
def test_a_package_that_does_not_load_names_the_file_the_line_and_the_fix(tmp_path):
    with pytest.raises(engine.PackageInvalid) as refused:
        engine.load_package(edited(tmp_path / "shop", "models/orders.yml", "clocks:", "clock:"))
    fault = refused.value.report.static.findings[0]
    assert (fault.severity, fault.file, fault.line) == ("error", "models/orders.yml", 4)
    assert fault.code and fault.problem and fault.fix


def test_the_revision_changes_with_a_meaning_and_not_with_a_comment(tmp_path, shop):
    orders = "models/orders.yml"
    comment = engine.load_package(edited(tmp_path / "a", orders, "table:", "# Sales.\ntable:"))
    meaning = engine.load_package(edited(tmp_path / "b", orders, "= 'paid'", "!= 'paid'"))
    assert comment.revision == shop.revision != meaning.revision
    assert engine.query(shop, BY_COUNTRY, dry_run=True).revision == shop.revision


def test_a_check_finds_a_column_the_warehouse_lacks(tmp_path, warehouse):
    folder = edited(tmp_path / "shop", "models/orders.yml", "sum(parcel_count)", "sum(boxes)")
    assert not engine.check_package(HERE / "shop", connection=warehouse).summary.fail
    report = engine.check_package(folder, connection=warehouse)
    assert report.summary.fail
    assert any("boxes" in item.message for item in report.live.items if item.status == "fail")


def test_a_check_names_the_saved_question_that_a_new_version_breaks(tmp_path):
    renamed = edited(tmp_path / "shop", "models/orders.yml", "parcels:", "boxes:")
    saved = [{"metrics": ["revenue"]}, {"metrics": ["parcels"], "time": {"clock": "shipped_on"}}]
    report = engine.check_package(renamed, against=HERE / "shop", calls=saved, live=False)
    assert [change.selector for change in report.compare.changes] == ["call[1]"]


@pytest.fixture
def other_meaning(tmp_path) -> Path:
    """The shop with another meaning of `revenue`, under the same name."""
    return edited(tmp_path / "shop", "models/orders.yml", "= 'paid'", "!= 'paid'")


def test_a_changed_meaning_shows_in_a_dry_run(other_meaning, shop):
    changed = engine.load_package(other_meaning)
    old, new = (engine.query(p, {"metrics": ["revenue"]}, dry_run=True) for p in (shop, changed))
    assert old.definitions_used[0].expr != new.definitions_used[0].expr
    assert old.sql != new.sql


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="a check compares routes, and not what a name means"
)
def test_a_check_names_a_definition_whose_meaning_changed(other_meaning):
    report = engine.check_package(other_meaning, against=HERE / "shop", live=False)
    assert "revenue" in report.compare.model_dump_json()


def test_the_contract_names_every_column_the_package_reads(shop):
    contract = engine.export_contract(shop, physical_types=False).model_dump(mode="json")
    (package,) = contract["semantic"]["packages"]
    assert {
        table["relation"]: [column["name"] for column in table["columns"]]
        for table in package["resources"]
    } == {
        "main.src_customers": ["country", "customer_id", "segment"],
        "main.src_orders": [
            "amount", "cost", "customer_id", "ordered_on", "parcel_count", "shipped_on", "status",
        ],
        "main.src_stock": ["counted_on", "product_id", "units"],
    }  # fmt: skip


# ---------------------------------------------------------------- what a person may see
MISSPELLED = {"margin": "margni", "segment": "segmnet", "shipped_on": "shipped_no"}


def misspelled(value) -> dict:
    """The same with each hidden name misspelled."""
    text = json.dumps(value)
    for name, other in MISSPELLED.items():
        text = text.replace(name, other)
    return json.loads(text)


@pytest.mark.parametrize(
    ("function", "asked"),
    [
        (engine.query, {"metrics": ["margin"]}),
        (engine.query, {"metrics": [{"x": "margin * 2"}]}),
        (engine.query, {"metrics": ["orders"], "by": ["customer.segment"]}),
        (engine.query, {"metrics": ["orders"], "where": ["customer.segment = 'x'"]}),
        (engine.query, {"metrics": ["orders"], "by": ["status"], "having": ["margin > 1"]}),
        (engine.query, {"metrics": ["orders"], "by": ["status"], "order": ["margin desc"]}),
        (engine.query, {"metrics": ["parcels"], "time": {"clock": "shipped_on", "grain": "month"}}),
        (engine.values, "customer.segment"),
        (engine.catalog, "margin"),
    ],
    ids=["metric", "formula", "by", "where", "having", "order", "clock", "values", "catalog"],
)
def test_a_hidden_name_reads_as_one_the_package_never_had(shop, function, asked):
    hidden = {"margin", "customer.segment", "shipped_on"}
    person = engine.CallerView(hidden_names=hidden, hidden_as="not_defined")
    key = "call" if function is engine.query else "name"
    replies = [
        said(function(shop, **{key: name}, caller_view=person))
        for name in (asked, misspelled(asked))
    ]
    for reply in replies:  # which names are closest turns on the spelling, but none is hidden
        close = str(reply.get("closest")), str((reply.get("refusal") or {}).pop("fix", None))
        assert not [name for name in hidden if any(name in text for text in close)]
        reply["closest"] = bool(reply.get("closest"))
    assert misspelled(replies[0]) == replies[1]


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
def test_a_hidden_name_and_a_metric_built_on_it_are_never_listed_or_suggested(shop, hidden_as):
    person = engine.CallerView(hidden_names={"revenue"}, hidden_as=hidden_as)
    asks = {
        "revenue": {"metrics": ["revenu"]},
        "average_order": {"metrics": ["averge_order"]},
    }
    for name, close in asks.items():
        for ask in (engine.catalog, lambda *a, call=close, **more: engine.query(*a, call, **more)):
            assert name in ask(shop).model_dump_json()
            assert name not in ask(shop, caller_view=person).model_dump_json()
    refused = engine.query(shop, {"metrics": ["average_order"]}, caller_view=person)
    assert refused.verdict == "not_available" and not refused.sql
    assert "revenue" not in refused.model_dump_json()


def test_a_hidden_name_that_the_package_lacks_is_refused(shop):
    """A misspelled name would hide nothing, and nobody would know."""
    person = engine.CallerView(hidden_names={"revenu"})
    reply = engine.query(shop, {"metrics": ["orders"]}, caller_view=person)
    assert (reply.verdict, reply.sql) == ("invalid_request", None)
    assert [fault.at for fault in reply.errors] == ["caller_view.hidden_names"]
    with pytest.raises(engine.ArgumentInvalid):
        engine.catalog(shop, caller_view=person)
    with pytest.raises(engine.ArgumentInvalid):
        engine.values(shop, "customer.country", caller_view=person)


def test_a_person_without_sql_access_gets_no_sql_and_no_table_name(
    shop, warehouse, empty_warehouse
):
    person = engine.CallerView(sees_sql=False)

    def ask(call, **more):
        return engine.query(shop, call, caller_view=person, **more)

    def values(connection):
        return engine.values(shop, "customer.country", caller_view=person, connection=connection)

    replies = {
        "answer": ask(BY_COUNTRY, connection=warehouse),
        "dry run": ask(BY_COUNTRY, dry_run=True),
        "refusal": ask({"metrics": [{"x": "avg(amount)"}]}),
        "failure": ask(BY_COUNTRY, connection=empty_warehouse),
        "catalog": engine.catalog(shop, tables_read=True, caller_view=person),
        "values": values(warehouse),
        "failed values": values(empty_warehouse),
    }
    assert replies["answer"].rows and replies["values"].values
    assert replies["failure"].warehouse_error and replies["failed values"].warehouse_error
    for name, reply in replies.items():
        for text in (reply.model_dump_json(), engine.render_text(reply)):
            assert "src_" not in text and "SELECT" not in text, name
    assert "src_" in engine.query(shop, BY_COUNTRY, connection=empty_warehouse).model_dump_json()


# ---------------------------------------------------------------- answers and refusals
def facts(value):
    """What `said` gives without the wording, and without what is blank."""
    if isinstance(value, dict):
        kept = {key: facts(item) for key, item in value.items() if key not in WORDING}
        return {key: item for key, item in kept.items() if item not in (None, [], {})}
    return [facts(item) for item in value] if isinstance(value, list) else value


def answer(package: engine.Package, call, connection: dict[str, str]) -> dict:
    """The facts of the reply, as `questions.yml` holds them."""
    reply = said(engine.query(package, call, connection=connection))
    tables = reply["tables_read"] or {}
    reply["tables_read"] = [f"{name}: {', '.join(tables[name])}" for name in sorted(tables)]
    return facts(reply)


def place(at: str) -> str:
    return re.sub(r"\[\d+\]", "", at)


def places(value, at: str = "reply") -> set[str]:
    """Where in a reply each fact stands, whichever row or column it is of."""
    if isinstance(value, dict):
        return {at}.union(*(places(item, f"{at}.{key}") for key, item in value.items()))
    return {at}.union(*(places(item, at) for item in value)) if isinstance(value, list) else {at}


# Each fact that some recorded reply has. A reply recorded without it was blank there, and has to
# stay so. What no recorded reply has is a new field of the engine, and no difference.
KNOWN = set().union(*(places(entry.get("reply")) for entry in RECORDED.values()))


def differences(recorded, reply, at: str = "reply") -> list[str]:
    if isinstance(recorded, dict) and isinstance(reply, dict):
        known = {key for key in reply if place(f"{at}.{key}") in KNOWN}
        return [
            line
            for key in sorted(recorded.keys() | known)
            for line in differences(recorded.get(key), reply.get(key), f"{at}.{key}")
        ]
    if isinstance(recorded, list) and isinstance(reply, list) and len(recorded) == len(reply):
        pairs = enumerate(zip(recorded, reply, strict=True))
        return [line for n, (a, b) in pairs for line in differences(a, b, f"{at}[{n}]")]
    return [] if recorded == reply else [f"{at}: was {recorded!r}, is {reply!r}"]


@pytest.mark.parametrize("question", RECORDED)
def test_a_recorded_question_gets_its_recorded_facts(question, shop, warehouse):
    entry = RECORDED[question]
    if changed := differences(entry.get("reply"), answer(shop, entry["call"], warehouse)):
        pytest.fail("\n".join([*changed, f"on DuckDB {duckdb.__version__}"]), pytrace=False)


def test_a_refusal_says_why_and_each_fault_of_a_call_has_a_fix(shop):
    refusals = [engine.query(shop, entry["call"]) for entry in RECORDED.values()]
    refusals = [
        reply for reply in refusals if reply.verdict not in ("defined", "composed", "failed")
    ]
    assert len(refusals) > 5 and all(reply.message for reply in refusals)
    faults = [fault for reply in refusals for fault in reply.errors]
    assert faults and all(fault.at and fault.problem and fault.fix for fault in faults)


def test_every_suggested_call_can_be_sent(shop):
    tried = {"options": 0, "instead": 0}
    for entry in RECORDED.values():
        call = entry["call"]
        reply = engine.query(shop, call, dry_run=True)
        for kind in tried:
            for send in [offer.send for offer in getattr(reply, kind) if offer.send]:
                again = {**call, **send}
                if "time" in send:
                    again["time"] = {**call.get("time", {}), **send["time"]}
                verdict = engine.query(shop, again, dry_run=True).verdict
                assert verdict in ("defined", "composed"), again
                tried[kind] += 1
    assert all(tried.values())


# ---------------------------------------------------------------- the warehouse
class Executor:
    """An application's own way to run SQL. This one remembers what it was sent."""

    supports_parameters = True

    def __init__(self, path: str) -> None:
        self.connection = duckdb.connect(path, read_only=True)
        self.connection.execute("SET TimeZone = 'UTC'")
        self.sent: list[str] = []

    def execute(self, sql, params=()):
        self.sent.append(sql)
        cursor = self.connection.execute(sql, list(params))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def test_an_applications_executor_gets_the_same_facts_and_only_single_selects(shop, warehouse):
    executor = Executor(**warehouse)
    for question, entry in RECORDED.items():
        reply = answer(shop, entry["call"], executor)
        assert not differences(entry.get("reply"), reply), question
    engine.values(shop, "customer.country", connection=executor)
    assert len(executor.sent) > 6
    for sql in executor.sent:
        (statement,) = duckdb.extract_statements(sql)
        assert statement.type == duckdb.StatementType.SELECT


@pytest.mark.alone
def test_a_query_really_stops_at_its_time_limit(shop, tmp_path):
    path = tmp_path / "slow.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute(
            "CREATE VIEW src_orders AS SELECT 'paid' AS status, DATE '2026-01-01' AS ordered_on, "
            "a.range * b.range AS amount "
            "FROM range(100000) a, range(50000) b"  # half a minute of work, but not hours
        )
    began = time.monotonic()
    reply = engine.query(
        shop, {"metrics": ["revenue"]}, connection={"path": str(path)}, timeout_s=0.5
    )
    assert (reply.verdict, reply.warehouse_error.kind) == ("failed", "timeout")
    assert time.monotonic() - began < 10
    duckdb.connect(str(path)).close()  # DuckDB refuses this while the engine still reads the file


def test_a_value_in_a_connection_is_never_repeated(shop, warehouse):
    connection = {**warehouse, "pasword": "hunter2"}
    reply = engine.query(shop, {"metrics": ["revenue"]}, connection=connection)
    assert reply.verdict == "invalid_request"
    assert "pasword" in reply.errors[0].at
    assert "hunter2" not in reply.model_dump_json() + engine.render_text(reply)


def test_calls_at_once_do_not_share_state(shop, warehouse, tmp_path):
    """Two versions of a package, and three people with other rights, in one process."""
    folder = edited(tmp_path / "shop", "models/orders.yml", "= 'paid'", "!= 'paid'")
    no_sql = engine.CallerView(sees_sql=False)
    no_revenue = engine.CallerView(hidden_names={"revenue"})
    asks = [
        (package, call, person)
        for package in (shop, engine.load_package(folder))
        for person in (None, no_sql, no_revenue)
        for call in (BY_COUNTRY, {"metrics": ["orders"]}, {"metrics": ["revenu"]})
    ]

    def ask(package, call, person):
        reply = engine.query(package, call, caller_view=person, connection=warehouse)
        return reply.sql, said(reply)

    alone = [ask(*one) for one in asks]
    assert len({json.dumps(reply) for reply in alone}) > 8  # else a mix-up would not show
    with ThreadPoolExecutor(8) as pool:
        together = list(pool.map(lambda one: ask(*one), asks * 3))
    assert together == alone * 3


# ---------------------------------------------------------------- recording the replies again
def record() -> None:
    """Writes questions.yml with the replies of this engine, and prints each fact that changed."""
    package = engine.load_package(HERE / "shop")
    with tempfile.TemporaryDirectory() as folder:
        connection = build_warehouse(Path(folder) / "shop.duckdb")
        for question, entry in RECORDED.items():
            reply = answer(package, entry["call"], connection)
            for line in differences(entry.get("reply"), reply):
                print(f"{question}: {line}")
            entry["reply"] = reply
    text = QUESTIONS.read_text(encoding="utf-8")
    head = "".join(line for line in text.splitlines(keepends=True) if line.startswith("#"))
    text = yaml.safe_dump(RECORDED, sort_keys=False, default_flow_style=None, width=100)
    QUESTIONS.write_text(head + text, encoding="utf-8")


if __name__ == "__main__":
    record()
