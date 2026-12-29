"""The converter from MetricFlow by itself (`tools/metricflow_converter`): the same input gives the same
bytes, every construct of the manifest is accounted for, the words and limits it knows are the
engine's, it writes over nobody's files, and the SQL it translates reads the same rows as DuckDB.

`manifests/` holds three semantic manifests of made-up shops as MetricFlow 0.213 writes them.
"""

from __future__ import annotations

import copy
import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
TOOL = HERE.parents[2] / "tools" / "metricflow_converter"
sys.path.insert(0, str(TOOL))

from mfconv import inventory, report  # noqa: E402
from mfconv.build import MOST_ROLLING, whole_periods  # noqa: E402
from mfconv.reading import ManifestError, parse_filter  # noqa: E402
from mfconv.sqlexpr import (  # noqa: E402  # noqa: E402
    GRAINS,
    RESERVED,
    Conditions,
    RowValues,
    Untranslatable,
    cond_text,
    parse_sql,
)

MANIFESTS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((HERE / "manifests").glob("*.json"))
}
EDGE = MANIFESTS["edge"]


def shuffled(value: Any, r: random.Random) -> Any:
    if isinstance(value, dict):
        items = list(value.items())
        r.shuffle(items)
        return {k: shuffled(v, r) for k, v in items}
    if isinstance(value, list):
        items = [shuffled(v, r) for v in value]
        r.shuffle(items)
        return items
    return value


def written(manifest: dict[str, Any], out: Path) -> dict[str, bytes]:
    report.Conversion(manifest).write(out)
    return {
        p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()
    }


@pytest.mark.parametrize("name", MANIFESTS)
def test_shuffled_input_gives_the_same_bytes(name: str, tmp_path: Path) -> None:
    manifest = MANIFESTS[name]
    # The order of a query's metrics, groupings and sort keys is part of what it says.
    first = written(manifest, tmp_path / "a")
    for seed in range(3):
        mixed = shuffled(
            {k: v for k, v in manifest.items() if k != "saved_queries"}, random.Random(seed)
        )
        mixed["saved_queries"] = random.Random(seed).sample(
            manifest["saved_queries"], len(manifest["saved_queries"])
        )
        assert written(mixed, tmp_path / str(seed)) == first


def test_two_processes_give_the_same_bytes(tmp_path: Path) -> None:
    seen = []
    for seed in ("1", "2"):
        out = tmp_path / seed
        command = [
            sys.executable,
            str(TOOL / "convert.py"),
            "--manifest",
            str(HERE / "manifests" / "edge.json"),
            "--out",
            str(out),
        ]
        subprocess.run(command, check=True, env={"PYTHONHASHSEED": seed}, capture_output=True)
        seen.append(
            {
                p.relative_to(out).as_posix(): p.read_bytes()
                for p in sorted(out.rglob("*"))
                if p.is_file()
            }
        )
    assert seen[0] == seen[1]


@pytest.mark.parametrize("name", MANIFESTS)
def test_every_construct_has_one_status(name: str) -> None:
    conversion = report.Conversion(MANIFESTS[name])
    counted = inventory.Inventory(MANIFESTS[name]).found
    assert set(counted.values()) == {1}
    entries = conversion.manifest.ledger.entries
    assert set(entries) == set(counted)
    assert all(e.status in report.STATUSES for e in entries.values())
    assert all(e.notes for e in entries.values() if e.status != "exact"), [
        p for p, e in entries.items() if e.status != "exact" and not e.notes
    ]


def test_a_construct_the_translation_misses_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    from mfconv import reading

    kept = reading.Manifest._texts

    def forgetful(self: Any, at: str, item: dict[str, Any], *rest: Any) -> None:
        kept(self, at, {k: v for k, v in item.items() if k != "label"}, *rest)

    monkeypatch.setattr(reading.Manifest, "_texts", forgetful)
    with pytest.raises(ManifestError, match="does not account for the input"):
        report.Conversion(EDGE)


def test_an_unknown_key_is_reported_and_not_dropped() -> None:
    manifest = copy.deepcopy(EDGE)
    manifest["semantic_models"][0]["entities"][0]["fan_out"] = "never"
    manifest["metrics"][0]["type_params"]["smoothing"] = 3
    manifest["new_section"] = [{"a": 1}]
    entries = report.Conversion(manifest).manifest.ledger.entries
    unknown = [p for p, e in entries.items() if e.kind == "unknown"]
    assert len(unknown) == 3
    assert all(entries[p].status == "unsupported" for p in unknown)


@pytest.mark.parametrize(
    ("tests", "dimension", "kept"),
    [
        ({}, "country", False),
        ({"not_null": None}, "country", False),
        ({"relationships": "customers"}, "country", False),
        ({"not_null": None, "relationships": "customers"}, "country", True),
        (
            {"not_null": None, "relationships": "regions"},
            "country",
            False,
        ),  # the test points at another table
        (
            {"not_null": None, "relationships": "customers"},
            "tier",
            False,
        ),  # the customer exists, a version on that day may not
    ],
)
def test_a_filter_a_missing_lookup_can_pass_needs_the_right_dbt_tests(
    tests: dict[str, Any], dimension: str, kept: bool
) -> None:
    manifest = copy.deepcopy(MANIFESTS["joins"])
    metric = next(m for m in manifest["metrics"] if m["name"] == "orders")
    metric["filter"] = {
        "where_filters": [
            {"where_sql_template": f"{{{{ Dimension('customer__{dimension}') }}}} is null"}
        ]
    }
    nodes: dict[str, Any] = {
        f"model.{n}": {"resource_type": "model", "name": n, "schema": "main"}
        for n in ("orders", "customers", "regions")
    }
    for name, to in tests.items():
        nodes[f"test.{name}"] = {
            "resource_type": "test",
            "attached_node": "model.orders",
            "column_name": "customer_id",
            "test_metadata": {"name": name},
            "depends_on": {"nodes": ["model.orders", *([f"model.{to}"] if to else [])]},
        }
    entry = report.Conversion(manifest, {"nodes": nodes}).manifest.ledger.entries["metric:orders"]
    assert entry.status == ("assumed" if kept else "unsupported"), entry.notes


def test_the_reserved_words_and_limits_are_the_engines() -> None:
    from semantic_rails._grammar.words import RESERVED as ENGINE
    from semantic_rails._statements import _answer

    assert frozenset(ENGINE) == RESERVED
    assert MOST_ROLLING == _answer._MOST_ROLLING_PERIODS
    for unit in GRAINS:
        for grain in GRAINS:
            for count in (1, 2, 3, 7, 12):
                assert whole_periods(unit, count, grain) == _answer.whole_periods(
                    unit, count, grain
                ), (unit, count, grain)


# ---------------------------------------------------------------------------- what it writes, and where
@pytest.mark.parametrize(
    "name", ["../../escaped", "/tmp/escaped", "a/b", "a\\b", "..", "", "a\nb: 1", "naïve", None, 7]
)
@pytest.mark.parametrize(
    "place", ["model", "entity", "dimension", "measure", "metric", "primary_entity"]
)
def test_a_name_that_is_no_plain_name_writes_nothing(name: Any, place: str, tmp_path: Path) -> None:
    from convert import main

    manifest = copy.deepcopy(EDGE)
    model = next(m for m in manifest["semantic_models"] if m["measures"])
    if place == "primary_entity":
        model["primary_entity"] = name or "a/b"  # an empty one is no name at all
    else:
        item = {
            "model": model,
            "entity": model["entities"][0],
            "dimension": model["dimensions"][0],
            "measure": model["measures"][0],
            "metric": manifest["metrics"][0],
        }[place]
        item["name"] = name
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "m.json").write_text(json.dumps(manifest))
    out = tmp_path / "x" / "y" / "out"
    assert main(["--manifest", str(tmp_path / "in" / "m.json"), "--out", str(out)]) == 2
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [tmp_path / "in" / "m.json"]


def everything(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


@pytest.mark.parametrize(
    "change",
    [
        "added",
        "edited",
        "report edited",
        "no record",
        "link to a file",
        "link to a folder",
        "package is a link",
        "bad record",
        "another tool's record",
        "a record of other files",
    ],
)
def test_a_folder_with_other_work_in_it_is_left_alone(change: str, tmp_path: Path) -> None:
    from mfconv.files import NotOurs

    out, other = tmp_path / "out", tmp_path / "other"
    other.mkdir()
    (other / "orders.yml").write_text("mine: 1")
    conversion = report.Conversion(EDGE)
    conversion.write(out)
    models = out / "package" / "models"
    if change == "added":
        (models / "handmade.yml").write_text("mine: 1")
    elif change == "edited":
        (models / "orders.yml").write_text((models / "orders.yml").read_text() + "# a note\n")
    elif change == "report edited":
        (out / "report.md").write_text("my notes")
    elif change == "no record":
        (out / "converted.json").unlink()
    elif change == "link to a file":
        (models / "orders.yml").unlink()
        (models / "orders.yml").symlink_to(other / "orders.yml")
    elif change == "link to a folder":
        for path in models.iterdir():
            path.unlink()
        models.rmdir()
        models.symlink_to(other, target_is_directory=True)
    elif change == "package is a link":
        (out / "package").rename(tmp_path / "moved")
        (out / "package").symlink_to(tmp_path / "moved", target_is_directory=True)
    else:
        record = json.loads((out / "converted.json").read_text())
        if change == "bad record":
            record["files"]["../other/orders.yml"] = hashlib.sha256(b"mine: 1").hexdigest()
        else:  # every hash is right
            (out / "notes.txt").write_text("my notes")
            record["files"]["notes.txt"] = hashlib.sha256(b"my notes").hexdigest()
            if change == "another tool's record":
                record["written_by"] = "another tool"
        (out / "converted.json").write_text(json.dumps(record))
    before = everything(tmp_path)
    with pytest.raises(NotOurs):
        conversion.write(out)
    assert everything(tmp_path) == before


@pytest.mark.parametrize("writer", [None, "another tool", "tools/metricflow_converter/convert.py"])
def test_a_folder_of_another_tool_is_left_alone(writer: str | None, tmp_path: Path) -> None:
    """Its `converted.json` has our form and lists `notes.txt` with the right hash."""
    from mfconv.files import NotOurs

    record: dict[str, Any] = {"files": {"notes.txt": hashlib.sha256(b"my notes").hexdigest()}}
    if writer:
        record["written_by"] = writer
    (tmp_path / "notes.txt").write_text("my notes")
    (tmp_path / "converted.json").write_text(json.dumps(record))
    before = everything(tmp_path)
    with pytest.raises(NotOurs, match="converted.json"):
        report.Conversion(EDGE).write(tmp_path)
    assert everything(tmp_path) == before


def with_metric(name: str, base: str, where: str, **parts: Any) -> report.Conversion:
    """The edge project with one more metric: a copy of `base` with a filter of its own."""
    manifest = copy.deepcopy(EDGE)
    metric = copy.deepcopy(next(m for m in manifest["metrics"] if m["name"] == base))
    metric |= {"name": name, "filter": {"where_filters": [{"where_sql_template": where}]}}
    metric["type_params"] |= parts
    manifest["metrics"].append(metric)
    return report.Conversion(manifest)


PAID = "{{ Dimension('order_id__status') }} = 'paid'"
REVENUE = {"name": "revenue", "filter": None, "alias": None}


def test_or_zero_over_a_filtered_metric_is_declined_with_its_filter() -> None:
    """The engine's formulas have no coalesce, and the measure that reads 0 has no filter."""
    conversion = with_metric(
        "paid_or_zero", "net_revenue", PAID, expr="coalesce(revenue, 0)", metrics=[REVENUE]
    )
    assert "coalesce" in conversion.builder.failed["paid_or_zero"]
    assert "paid_or_zero" not in conversion.builder.metric_lines
    parts = conversion.manifest.ledger.under("metric:paid_or_zero")
    assert "metric:paid_or_zero/filter[0]" in [p.path for p in parts]
    assert {p.status for p in parts} == {"unsupported"}


def test_a_share_keeps_the_brackets_of_its_filter() -> None:
    share = {"expr": "revenue / sum(revenue) over ()"}
    where = f"{PAID} and ({PAID} or {{{{ Dimension('order_id__is_test') }}}})"
    lines = with_metric(
        "paid_share", "net_revenue", where, **share, metrics=[REVENUE]
    ).builder.metric_lines
    assert lines["paid_share"]["is"] == (
        "share(revenue where status = 'paid' and (status = 'paid' or is_test = true))"
    )
    earlier = REVENUE | {"offset_window": {"count": 1, "granularity": "month"}}
    failed = with_metric(
        "earlier_share", "net_revenue", PAID, **share, metrics=[earlier]
    ).builder.failed
    assert "earlier_share" in failed


def test_a_filter_on_a_balance_points_to_the_check_beside_a_call() -> None:
    """The closing day depends on the periods asked for, so the report offers no query of its own."""
    where = "{{ Entity('account') }} = 3"
    entry = with_metric("balance_of_3", "balance", where).manifest.ledger.entries[
        "metric:balance_of_3"
    ]
    notes = " ".join(entry.notes)
    assert entry.status == "assumed" and "`check` beside each call" in notes
    assert "select " not in notes
    where = "{{ Metric('balance', group_by=['account']) }} > 3"
    assert "large_balance" in with_metric("large_balance", "balance", where).builder.failed


def test_a_second_run_replaces_its_own_files_and_removes_its_stale_ones(tmp_path: Path) -> None:
    first = report.Conversion(EDGE)
    first.write(tmp_path / "a", {"calls.yml": "{}\n"})
    assert (tmp_path / "a" / "package/models/visit_outcomes.yml").exists()
    smaller = copy.deepcopy(EDGE)
    smaller["semantic_models"] = [
        m for m in smaller["semantic_models"] if m["name"] != "visit_outcomes"
    ]
    report.Conversion(smaller).write(tmp_path / "a")
    report.Conversion(smaller).write(tmp_path / "b")
    assert everything(tmp_path / "a") == everything(tmp_path / "b")


def test_one_model_that_names_two_tables_stops_the_run() -> None:
    manifest = copy.deepcopy(EDGE)
    relation = manifest["semantic_models"][0]["node_relation"]
    for same in (
        relation["relation_name"].upper(),
        relation["relation_name"].replace('"', "`"),
        relation["relation_name"].replace('"', ""),
        None,
    ):
        relation["relation_name"] = same
        report.Conversion(manifest)
    for other in (
        '"edge"."main"."another"',
        '"edge"."other"."dim_customer"',
        '"edge"."main.dim_customer"',
    ):
        relation["relation_name"] = other
        with pytest.raises(ManifestError):
            report.Conversion(manifest)


def test_two_measures_of_one_name_stop_the_run() -> None:
    manifest = copy.deepcopy(EDGE)
    first, second = [m for m in manifest["semantic_models"] if m["measures"]][:2]
    second["measures"].append({**second["measures"][0], "name": first["measures"][0]["name"]})
    with pytest.raises(ManifestError, match="defined twice"):
        report.Conversion(manifest)


def test_a_label_over_the_limit_is_not_called_exact() -> None:
    manifest = copy.deepcopy(EDGE)
    metric = manifest["metrics"][0]
    metric["label"] = "x" * 201
    entries = report.Conversion(manifest).manifest.ledger.entries
    assert entries[f"metric:{metric['name']}/label"].status == "assumed"


# ---------------------------------------------------------------------------- SQL, against DuckDB
VALUES = """a + b * 2 | (a + b) * 2 | a - (b - 1) | -a + 1 | a / nullif(b, 0) | a * -1 | coalesce(a, b, 0)
case when a > b then 1 when a is null then 2 else 3 end | case when a = 1 and not b = 1 then a end
case s when 'x' then 1 when 'Yy' then 2 end | s || '-' || t | s || a::varchar | upper(s) || 'z' | cast(a as double) / 3
round(a / 3.0, 2) | abs(a - 5) | length(trim(s)) | substr(s, 1, 1) | left(s, 2) | replace(s, 'y', 'z') | a > b | not a > b
a in (1, 2) | a not in (1, 2) | f and a > 1 | not f | f or a > 1 | a between 1 and 3 | nullif(s, 'x')
date_trunc('month', d) | d + interval 3 day | d - interval '2 months' | date_diff('day', d, date '2024-03-01') | cast(d as date)"""
TESTS = """a = b | a <> b | not a = b | a != 1 | not (a = 1 or b = 2) | not (a = 1 and b = 2) | a is null | not a is null | a in (1, 3)
a not in (1, 3) | s like 'x%' | s like 'Y%' | s not like 'Y%' | s ilike 'y%' | s like '%y%' | s not like '%Y%' | s ilike '%Y' | s = 'x' or f
not f | f is not true | not (f is true) | f is false | coalesce(f, true) | not coalesce(f, true) | not coalesce(f, false) | 2 < a | not 2 < a
a between 1 and 2 | not a between 1 and 2 | f = true | not (f and a > 1) | (a > 1 or b > 1) and not (s = 'x' and f) | s like 'x' | s ilike 'YY'
a is distinct from 1 | a is not distinct from 1 | a is distinct from b | a is not distinct from b | not (a is distinct from b) | a is distinct from null
d >= '2024-02-01' | not d < '2024-02-01'"""


def split(text: str) -> list[str]:
    return [part.strip() for line in text.splitlines() for part in line.split(" | ")]


@pytest.fixture(scope="module")
def table(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    """The folder, and a function that asks DuckDB and lets go of the file again."""
    import duckdb

    folder = tmp_path_factory.mktemp("sql")
    con = duckdb.connect(str(folder / "t.duckdb"), config={"threads": 1})
    con.execute("create table t (id int, a int, b int, s varchar, t varchar, f boolean, d date)")
    r = random.Random(3)
    rows = [
        (
            i,
            r.choice([None, 0, 1, 2, 3, -4]),
            r.choice([None, 0, 1, 2]),
            r.choice([None, "", "x", "X", "Yy", "yY", " xy "]),
            r.choice([None, "x", "q"]),
            r.choice([None, True, False]),
            r.choice([None, "2024-01-31", "2024-02-01", "2024-02-29"]),
        )
        for i in range(300)
    ]
    con.executemany("insert into t values (?, ?, ?, ?, ?, ?, ?)", rows)
    con.close()

    def ask(sql: str) -> list[tuple[Any, ...]]:
        with duckdb.connect(str(folder / "t.duckdb"), read_only=True) as own:
            return own.execute(sql).fetchall()

    return folder, ask


def engine_rows(
    folder: Path, derived: dict[str, str], where: str | None, column: str = "id"
) -> list[list[Any]]:
    """Reads the text the converter wrote through the engine itself, not through our idea of it."""
    from semantic_rails import PackageInvalid, load_package, query

    package = folder / "package"
    (package / "models").mkdir(parents=True, exist_ok=True)
    (package / "package.yml").write_text(
        "package: probe\nwarehouse: duckdb\nschema: main\ntimezone: UTC\nweek_start: monday\n"
    )
    (package / "graph.yml").write_text("entities: [row_id]\n")
    dimensions = sorted({*"abstfd", *derived})
    model = {
        "table": "t",
        "derived": derived,
        "keys": {"id": "primary row_id"},
        "dimensions": dimensions,
        "measures": {"n": "count()"},
    }
    (package / "models" / "t.yml").write_text(report.dump({k: v for k, v in model.items() if v}))
    try:
        loaded = load_package(package)
    except PackageInvalid as invalid:
        raise AssertionError(
            [f"{f.code}: {f.problem}" for f in invalid.report.static.findings]
        ) from invalid
    call: dict[str, Any] = {"by": ["row_id", *([] if column == "id" else [column])], "limit": 1000}
    if where:
        call["where"] = [where]
    reply = query(loaded, call, connection={"path": str(folder / "t.duckdb")})
    assert reply.rows is not None, reply.model_dump_json()
    return [list(row) for row in reply.rows]


def names(node: Any) -> str:
    if node.kind == "col":
        return str(node[0])
    raise Untranslatable("an expression")


def helped(derived: dict[str, str]) -> Conditions:
    def name(node: Any) -> str:
        if node.kind == "col":
            return str(node[0])
        text = RowValues(Conditions(names)).text(node)
        return (
            next((k for k, v in derived.items() if v == text), None)
            or derived.setdefault(f"h{len(derived)}", text)
            and f"h{len(derived) - 1}"
        )

    return Conditions(name)


@pytest.mark.parametrize("sql", split(TESTS))
def test_a_condition_keeps_the_rows_sql_keeps(sql: str, table: tuple[Path, Any]) -> None:
    folder, ask = table
    expected = sorted(r[0] for r in ask(f"select id from t where {sql}"))
    derived: dict[str, str] = {}
    text = cond_text(helped(derived).true(parse_sql(sql)))
    assert sorted(int(r[0]) for r in engine_rows(folder, derived, text)) == expected, text


@pytest.mark.parametrize("sql", split(VALUES))
def test_a_value_is_the_one_sql_computes(sql: str, table: tuple[Path, Any]) -> None:
    folder, ask = table
    expected = {r[0]: r[1] for r in ask(f"select id, {sql} from t")}
    text = RowValues(Conditions(names)).text(parse_sql(sql))
    ours = {int(r[0]): r[1] for r in engine_rows(folder, {"v": text}, None, "v")}
    for key, value in expected.items():
        got = ours[key]
        if value is None or isinstance(value, (bool, str)):
            assert got == value, (text, key)
        elif hasattr(value, "year"):
            assert str(got)[:10] == str(value)[:10], (text, key)
        else:
            assert float(got) == pytest.approx(float(value), rel=1e-9), (text, key)


@pytest.mark.parametrize(
    "sql",
    [
        "extract(year from d)",
        "sum(a) over (order by d)",
        "(select 1)",
        "a like b",
        "s like 'a_c'",
        "s like '%Bc'",
        "a = null",
        "t.a = 1",
        "regexp_matches(s, 'x')",
        "a not in (1, null)",
        "current_date - d",
        "s ~ 'x'",
        "a;",
        "",
        "a +",
        "array[1]",
        "true",
        "1 = 1",
        "count(distinct a)",
    ],
)
def test_sql_outside_the_grammar_is_declined(sql: str) -> None:
    with pytest.raises(Untranslatable):
        Conditions(names).true(parse_sql(sql))
        RowValues(Conditions(names)).text(parse_sql(sql))


@pytest.mark.parametrize(
    "text",
    [
        "{% if x %}a{% endif %} = 1",
        "{{ Dimension('a__b').date_part('year') }} = 1",
        "{{ var('x') }} = 1",
        "raw_column = 1",
        "{{ Dimension(name) }} = 1",
        "{{ __import__('os').system('true') }} = 1",
    ],
)
def test_a_template_the_converter_does_not_know_is_declined(text: str) -> None:
    with pytest.raises(Untranslatable):
        parse_filter(text, set())
