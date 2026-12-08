"""The loader: the translator from a Pydantic error to a finding."""

from __future__ import annotations

import datetime as dt

import pytest
from pydantic import ValidationError
from pydantic_core import PydanticCustomError

from semantic_rails.findings import Finding, LineMap, UntranslatedError, translate_validation_error
from semantic_rails.package_files import (
    Connection,
    EntityOptions,
    Fill,
    GraphFile,
    LinkLong,
    MeasureLong,
    MetricLong,
    MetricsFile,
    ModelFile,
    PackageFile,
    Rollup,
    Snapshot,
    TestCase,
    TestExpect,
    TestsFile,
)

OPERATIONS = [
    "sum",
    "avg",
    "min",
    "max",
    "median",
    "percentile",
    "previous",
    "ytd",
    "qtd",
    "mtd",
    "running",
    "rolling",
    "share",
    "conversion",
]


def error_of(model, value) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        model.model_validate(value)
    return caught.value


def translate(model, value, file, lines) -> list[Finding]:
    return translate_validation_error(error_of(model, value), file=file, lines=LineMap(lines))


def triples(findings) -> list[tuple]:
    return [(f.code, f.file, f.line) for f in findings]


# ---------------------------------------------------------------- package.yml
# 1 package: pigeon
# 2 warehose: duckdb
# 3 fill:
# 4   empty_periods: false
PACKAGE_DOC = {"package": "pigeon", "warehose": "duckdb", "fill": {"empty_periods": False}}
PACKAGE_LINES = {
    (): 1,
    ("package",): 1,
    ("warehose",): 2,
    ("fill",): 3,
    ("fill", "empty_periods"): 4,
}


def test_a_misspelt_key_in_package_yml_is_unknown_key_at_its_line():
    found = translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES)
    assert ("unknown_key", "package.yml", 2) in triples(found)


def test_unknown_key_fix_lists_the_keys_accepted_at_that_place():
    found = translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES)
    (unknown,) = [f for f in found if f.code == "unknown_key"]
    for key in ("warehouse", "schema", "timezone", "week_start", "connection", "fill"):
        assert key in unknown.fix, key


def test_a_value_outside_its_list_is_bad_value_at_its_line():
    found = translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES)
    assert ("bad_value", "package.yml", 4) in triples(found)


def test_bad_value_from_a_literal_error_names_the_accepted_values():
    found = translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES)
    (bad,) = [f for f in found if f.code == "bad_value"]
    assert "none" in bad.fix and "zero" in bad.fix


def test_a_missing_top_level_key_is_missing_key_at_line_1():
    found = translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES)
    missing = [f for f in found if f.code == "missing_key"]
    assert sorted((f.file, f.line) for f in missing) == [("package.yml", 1), ("package.yml", 1)]


@pytest.mark.parametrize("key", ["warehouse", "schema"])
def test_missing_key_fix_names_the_key(key):
    found = translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES)
    assert any(f.code == "missing_key" and key in f.fix for f in found), key


def test_every_fault_of_one_document_is_translated():
    found = translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES)
    assert sorted(f.code for f in found) == [
        "bad_value",
        "missing_key",
        "missing_key",
        "unknown_key",
    ]


def test_a_translated_finding_is_an_error_named_by_the_file_given():
    for finding in translate(PackageFile, PACKAGE_DOC, "package.yml", PACKAGE_LINES):
        assert (finding.severity, finding.file) == ("error", "package.yml")


@pytest.mark.parametrize(
    "field, value, accepted",
    [
        (
            "warehouse",
            "oracle",
            [
                "duckdb",
                "snowflake",
                "postgres",
                "bigquery",
                "databricks",
                "motherduck",
                "ducklake",
                "athena",
                "clickhouse",
            ],
        ),
        ("week_start", "tuesday", ["monday", "sunday"]),
    ],
)
def test_a_literal_error_in_package_yml_is_bad_value_naming_the_accepted_values(
    field, value, accepted
):
    doc = {"warehouse": "duckdb", "schema": "s", field: value}
    lines = {(): 1, ("warehouse",): 1, ("schema",): 2, (field,): 3}
    (finding,) = translate(PackageFile, doc, "package.yml", lines)
    assert (finding.code, finding.line) == ("bad_value", 3)
    for word in accepted:
        assert word in finding.fix, word


def test_a_package_name_that_breaks_the_name_rule_is_bad_name():
    doc = {"package": "Pigeon", "warehouse": "duckdb", "schema": "s"}
    lines = {(): 1, ("package",): 1, ("warehouse",): 2, ("schema",): 3}
    assert triples(translate(PackageFile, doc, "package.yml", lines)) == [
        ("bad_name", "package.yml", 1)
    ]


def test_a_fill_snapshot_gaps_outside_its_list_is_bad_value():
    doc = {"warehouse": "duckdb", "schema": "s", "fill": {"snapshot_gaps": "zero"}}
    lines = {(): 1, ("fill",): 3, ("fill", "snapshot_gaps"): 4}
    assert triples(translate(PackageFile, doc, "package.yml", lines)) == [
        ("bad_value", "package.yml", 4)
    ]


def test_a_connection_value_of_no_accepted_type_is_bad_value_at_its_line():
    # 3 connection:
    # 4   path: [a, b]
    doc = {"warehouse": "duckdb", "schema": "s", "connection": {"path": ["a", "b"]}}
    lines = {(): 1, ("connection",): 3, ("connection", "path"): 4}
    found = translate(PackageFile, doc, "package.yml", lines)
    assert found and {(f.code, f.line) for f in found} == {("bad_value", 4)}


# ---------------------------------------------------------------- graph.yml
def test_links_written_as_a_list_is_bad_value():
    # 1 entities: [account, user]
    # 2 links:
    # 3   - user -> account: users
    doc = {"entities": ["account", "user"], "links": [{"user -> account": "users"}]}
    lines = {
        (): 1,
        ("entities",): 1,
        ("entities", 0): 1,
        ("entities", 1): 1,
        ("links",): 2,
        ("links", 0): 3,
        ("links", 0, "user -> account"): 3,
    }
    assert triples(translate(GraphFile, doc, "graph.yml", lines)) == [("bad_value", "graph.yml", 2)]


def test_entities_as_a_string_is_one_bad_value_naming_both_shapes():
    # rule 2: the union's two errors sit at the field's own place and become one finding
    doc = {"entities": "account"}
    found = translate(GraphFile, doc, "graph.yml", {(): 1, ("entities",): 1})
    assert triples(found) == [("bad_value", "graph.yml", 1)]


def test_an_entity_name_in_capitals_inside_the_list_is_bad_name_only():
    # rule 2: the list shape's inner error is kept; the map shape's error at the field's place is dropped
    doc = {"entities": ["account", "User"]}
    lines = {(): 1, ("entities",): 1, ("entities", 0): 1, ("entities", 1): 1}
    assert triples(translate(GraphFile, doc, "graph.yml", lines)) == [("bad_name", "graph.yml", 1)]


def test_an_unknown_entity_option_inside_the_map_is_unknown_key_only():
    # 1 entities:
    # 2   account:
    # 3     hidden: true
    doc = {"entities": {"account": {"hidden": True}}}
    lines = {
        (): 1,
        ("entities",): 1,
        ("entities", "account"): 2,
        ("entities", "account", "hidden"): 3,
    }
    assert triples(translate(GraphFile, doc, "graph.yml", lines)) == [
        ("unknown_key", "graph.yml", 3)
    ]


def test_a_link_value_that_is_a_number_is_one_bad_value():
    doc = {"links": {"user -> account": 3}}
    lines = {(): 1, ("links",): 1, ("links", "user -> account"): 2}
    assert triples(translate(GraphFile, doc, "graph.yml", lines)) == [("bad_value", "graph.yml", 2)]


def test_a_link_long_form_without_model_is_missing_key_at_the_long_form_line():
    # 1 links:
    # 2   user -> account:
    # 3     description: Each user belongs to one account.
    doc = {"links": {"user -> account": {"description": "Each user belongs to one account."}}}
    lines = {
        (): 1,
        ("links",): 1,
        ("links", "user -> account"): 2,
        ("links", "user -> account", "description"): 3,
    }
    found = translate(GraphFile, doc, "graph.yml", lines)
    assert triples(found) == [("missing_key", "graph.yml", 2)]
    assert "model" in found[0].fix


def test_a_link_long_form_with_an_extra_key_is_unknown_key_only():
    doc = {"links": {"user -> account": {"model": "users", "via": "account_id"}}}
    lines = {
        (): 1,
        ("links",): 1,
        ("links", "user -> account"): 2,
        ("links", "user -> account", "model"): 3,
        ("links", "user -> account", "via"): 4,
    }
    assert triples(translate(GraphFile, doc, "graph.yml", lines)) == [
        ("unknown_key", "graph.yml", 4)
    ]


# ---------------------------------------------------------------- a model file
# 1 table: accounts
# 2 dimensions: plan
# 3 valid: [valid_from]
# 4 snapshot: [account]
# 5 measures:
# 6   accounts: 3
# 7 times: [created_at]
MODEL_DOC = {
    "table": "accounts",
    "dimensions": "plan",
    "valid": ["valid_from"],
    "snapshot": ["account"],
    "measures": {"accounts": 3},
    "times": ["created_at"],
}
MODEL_LINES = {
    (): 1,
    ("table",): 1,
    ("dimensions",): 2,
    ("valid",): 3,
    ("valid", 0): 3,
    ("snapshot",): 4,
    ("snapshot", 0): 4,
    ("measures",): 5,
    ("measures", "accounts"): 6,
    ("times",): 7,
    ("times", 0): 7,
}


def test_the_model_file_of_the_reference_gives_four_bad_values_and_one_unknown_key():
    found = translate(ModelFile, MODEL_DOC, "models/accounts.yml", MODEL_LINES)
    assert sorted(triples(found), key=lambda t: t[2]) == [
        ("bad_value", "models/accounts.yml", 2),
        ("bad_value", "models/accounts.yml", 3),
        ("bad_value", "models/accounts.yml", 4),
        ("bad_value", "models/accounts.yml", 6),
        ("unknown_key", "models/accounts.yml", 7),
    ]


def test_times_is_unknown_key_whose_fix_names_clocks():
    found = translate(ModelFile, MODEL_DOC, "models/accounts.yml", MODEL_LINES)
    (unknown,) = [f for f in found if f.code == "unknown_key"]
    assert "clocks" in unknown.fix


def test_valid_of_one_column_fix_names_both_columns():
    found = translate(ModelFile, MODEL_DOC, "models/accounts.yml", MODEL_LINES)
    (valid,) = [f for f in found if f.line == 3]
    assert "valid_from" in valid.fix and "valid_to" in valid.fix


def test_valid_of_three_columns_is_bad_value_at_its_line():
    # too_long on valid is bad_value, "exactly two columns"
    doc = {"table": "t", "valid": ["valid_from", "valid_to", "valid_at"]}
    lines = {(): 1, ("table",): 1, ("valid",): 2, ("valid", 0): 2, ("valid", 1): 2, ("valid", 2): 2}
    found = translate(ModelFile, doc, "models/t.yml", lines)
    assert triples(found) == [("bad_value", "models/t.yml", 2)]
    assert "valid_from" in found[0].fix and "valid_to" in found[0].fix


@pytest.mark.parametrize(
    "key",
    ["id", "model", "relation", "prefer_over", "distinct_from", "display", "meta", "examples"],
)
def test_a_retired_model_key_is_unknown_key(key):
    found = translate(
        ModelFile, {"table": "t", key: "x"}, "models/t.yml", {(): 1, ("table",): 1, (key,): 2}
    )
    assert triples(found) == [("unknown_key", "models/t.yml", 2)]


@pytest.mark.parametrize(
    "key",
    [
        "schema_version",
        "default_db",
        "seed",
        "defaults",
        "environments",
        "meta",
        "observation_scope",
    ],
)
def test_a_retired_package_key_is_unknown_key(key):
    doc = {"warehouse": "duckdb", "schema": "s", key: "x"}
    lines = {(): 1, ("warehouse",): 1, ("schema",): 2, (key,): 3}
    assert triples(translate(PackageFile, doc, "package.yml", lines)) == [
        ("unknown_key", "package.yml", 3)
    ]


def test_a_missing_table_is_missing_key_at_line_1_naming_table():
    found = translate(ModelFile, {"keys": {}}, "models/t.yml", {(): 1, ("keys",): 1})
    assert triples(found) == [("missing_key", "models/t.yml", 1)]
    assert "table" in found[0].fix


def test_a_measure_that_is_a_number_is_one_bad_value():
    found = translate(
        ModelFile,
        {"table": "t", "measures": {"m": 3}},
        "models/t.yml",
        {(): 1, ("table",): 1, ("measures",): 2, ("measures", "m"): 3},
    )
    assert triples(found) == [("bad_value", "models/t.yml", 3)]


def test_an_unknown_allow_entry_is_allow_unknown_naming_the_fourteen_operations():
    doc = {"table": "t", "measures": {"m": {"is": "count()", "allow": ["avg", "avgg"]}}}
    lines = {
        (): 1,
        ("measures",): 2,
        ("measures", "m"): 3,
        ("measures", "m", "allow"): 4,
        ("measures", "m", "allow", 0): 4,
        ("measures", "m", "allow", 1): 4,
    }
    found = translate(ModelFile, doc, "models/t.yml", lines)
    assert triples(found) == [("allow_unknown", "models/t.yml", 4)]
    for operation in OPERATIONS:
        assert operation in found[0].fix, operation


def test_allow_written_as_a_string_is_bad_value():
    doc = {"table": "t", "measures": {"m": {"is": "count()", "allow": "avg"}}}
    lines = {(): 1, ("measures",): 2, ("measures", "m"): 3, ("measures", "m", "allow"): 4}
    assert triples(translate(ModelFile, doc, "models/t.yml", lines)) == [
        ("bad_value", "models/t.yml", 4)
    ]


@pytest.mark.parametrize(
    "where, doc, lines",
    [
        (
            "measure gaps",
            {"table": "t", "measures": {"m": {"is": "last(x)", "gaps": "always"}}},
            {(): 1, ("measures", "m"): 3, ("measures", "m", "gaps"): 4},
        ),
        (
            "snapshot gaps",
            {"table": "t", "snapshot": {"of": "a", "every": "d", "gaps": "always"}},
            {(): 1, ("snapshot",): 4, ("snapshot", "gaps"): 4},
        ),
        (
            "rollup grain",
            {
                "table": "t",
                "rollups": {
                    "r": {"grain": "hour", "clock": "c", "date": "d", "measures": {"m": "m"}}
                },
            },
            {(): 1, ("rollups", "r"): 3, ("rollups", "r", "grain"): 4},
        ),
    ],
)
def test_a_literal_error_outside_allow_is_bad_value(where, doc, lines):
    assert triples(translate(ModelFile, doc, "models/t.yml", lines)) == [
        ("bad_value", "models/t.yml", 4)
    ]


def test_shared_yes_is_bad_value():
    found = translate(
        ModelFile,
        {"table": "t", "shared": "yes"},
        "models/t.yml",
        {(): 1, ("table",): 1, ("shared",): 2},
    )
    assert triples(found) == [("bad_value", "models/t.yml", 2)]


def test_a_model_file_that_is_not_a_map_is_bad_value_at_line_1():
    found = translate(ModelFile, ["table", "t"], "models/t.yml", {(): 1, (0,): 1, (1,): 1})
    assert triples(found) == [("bad_value", "models/t.yml", 1)]


def test_a_rollup_with_no_measure_is_bad_value_naming_at_least_one():
    doc = {
        "table": "t",
        "rollups": {"r": {"grain": "month", "clock": "c", "date": "d", "measures": {}}},
    }
    lines = {(): 1, ("rollups",): 2, ("rollups", "r"): 3, ("rollups", "r", "measures"): 7}
    assert triples(translate(ModelFile, doc, "models/t.yml", lines)) == [
        ("bad_value", "models/t.yml", 7)
    ]


@pytest.mark.parametrize("key", ["grain", "clock", "date", "measures"])
def test_a_rollup_missing_a_required_key_is_missing_key_at_the_rollup_line(key):
    rollup = {"grain": "month", "clock": "c", "date": "d", "measures": {"m": "m"}}
    del rollup[key]
    lines = {(): 1, ("rollups",): 2, ("rollups", "r"): 3}
    found = translate(ModelFile, {"table": "t", "rollups": {"r": rollup}}, "models/t.yml", lines)
    assert triples(found) == [("missing_key", "models/t.yml", 3)]
    assert key in found[0].fix


@pytest.mark.parametrize(
    "value", [["a", "b"], 7, True, {"a": 1}], ids=["list", "int", "bool", "map"]
)
def test_a_description_that_is_not_a_string_is_text_too_long(value):
    found = translate(
        ModelFile,
        {"table": "t", "description": value},
        "models/t.yml",
        {(): 1, ("description",): 2},
    )
    assert triples(found) == [("text_too_long", "models/t.yml", 2)]


def test_a_description_over_500_characters_is_text_too_long():
    found = translate(
        ModelFile,
        {"table": "t", "description": "x" * 501},
        "models/t.yml",
        {(): 1, ("description",): 2},
    )
    assert triples(found) == [("text_too_long", "models/t.yml", 2)]


# Each document is written out with its lines, as the others of this file are.
CAVEATS = [
    # 1 table: t
    # 2 caveat: x
    (
        "a model file",
        ModelFile,
        {"table": "t", "caveat": "x"},
        "models/t.yml",
        {(): 1, ("table",): 1, ("caveat",): 2},
        2,
    ),
    # 1 table: t
    # 2 measures:
    # 3   m:
    # 4     is: count()
    # 5     caveat: x
    (
        "a measure's long form",
        ModelFile,
        {"table": "t", "measures": {"m": {"is": "count()", "caveat": "x"}}},
        "models/t.yml",
        {
            (): 1,
            ("table",): 1,
            ("measures",): 2,
            ("measures", "m"): 3,
            ("measures", "m", "is"): 4,
            ("measures", "m", "caveat"): 5,
        },
        5,
    ),
    # 1 m:
    # 2   is: emails_sent
    # 3   caveat: x
    (
        "a metric's long form",
        MetricsFile,
        {"m": {"is": "emails_sent", "caveat": "x"}},
        "metrics/m.yml",
        {(): 1, ("m",): 1, ("m", "is"): 2, ("m", "caveat"): 3},
        3,
    ),
    # 1 links:
    # 2   user -> account:
    # 3     model: users
    # 4     caveat: x
    (
        "a link's long form",
        GraphFile,
        {"links": {"user -> account": {"model": "users", "caveat": "x"}}},
        "graph.yml",
        {
            (): 1,
            ("links",): 1,
            ("links", "user -> account"): 2,
            ("links", "user -> account", "model"): 3,
            ("links", "user -> account", "caveat"): 4,
        },
        4,
    ),
]


@pytest.mark.parametrize(
    "model, doc, file, lines, line", [row[1:] for row in CAVEATS], ids=[row[0] for row in CAVEATS]
)
def test_a_caveat_is_unknown_key_at_its_line_in_whichever_file_writes_it(
    model, doc, file, lines, line
):
    assert triples(translate(model, doc, file, lines)) == [("unknown_key", file, line)]


@pytest.mark.parametrize("value", ["x" * 501, ["a", "b"], 7], ids=["501 characters", "list", "int"])
def test_a_caveat_is_unknown_key_and_never_text_too_long_whatever_it_holds(value):
    # "`text_too_long` speaks of `description` only"
    found = translate(
        ModelFile, {"table": "t", "caveat": value}, "models/t.yml", {(): 1, ("caveat",): 2}
    )
    assert triples(found) == [("unknown_key", "models/t.yml", 2)]


def test_the_fix_for_a_caveat_lists_the_keys_a_model_takes_and_not_caveat():
    # unknown_key's fix names "the keys accepted at that place, from the model's fields"
    (finding,) = translate(
        ModelFile, {"table": "t", "caveat": "x"}, "models/t.yml", {(): 1, ("caveat",): 2}
    )
    assert "description" in finding.fix and "dimensions" in finding.fix


@pytest.mark.parametrize(
    "place, doc, lines, line",
    [
        (
            "measure name",
            {"table": "t", "measures": {"SmsSent": "count()"}},
            {(): 1, ("measures",): 2, ("measures", "SmsSent"): 3},
            3,
        ),
        (
            "derived name",
            {"table": "t", "derived": {"Slot_key": "slot_id"}},
            {(): 1, ("derived",): 2, ("derived", "Slot_key"): 3},
            3,
        ),
        (
            "tag",
            {"table": "t", "measures": {"m": {"is": "count()", "tags": ["Finance"]}}},
            {
                (): 1,
                ("measures", "m"): 3,
                ("measures", "m", "tags"): 5,
                ("measures", "m", "tags", 0): 5,
            },
            5,
        ),
        (
            "measure name starting with a digit",
            {"table": "t", "dimensions": ["plan"], "measures": {"9lives": "count()"}},
            {(): 1, ("measures",): 3, ("measures", "9lives"): 4},
            4,
        ),
    ],
)
def test_a_name_an_author_invents_that_breaks_the_rule_is_bad_name_at_its_line(
    place, doc, lines, line
):
    # rule 1: Pydantic's [key] mark is dropped and the key's own line is used
    assert triples(translate(ModelFile, doc, "models/t.yml", lines)) == [
        ("bad_name", "models/t.yml", line)
    ]


def test_a_warehouse_column_in_capitals_in_keys_clocks_and_valid_is_not_refused():
    # A warehouse column keeps its own spelling
    ModelFile.model_validate(
        {
            "table": "t",
            "keys": {"CAID": "foreign customer_account"},
            "clocks": ["SentAt"],
            "valid": ["From", "To"],
        }
    )


def test_a_warehouse_column_in_capitals_under_dimensions_is_not_refused():
    # ModelFile.dimensions is list[ColumnName]
    ModelFile.model_validate({"table": "t", "dimensions": ["RegionCode"]})


# ---------------------------------------------------------------- a metrics file
# 1 delivery_rate: emails_delivered / emails_sent as percent
# 2 avg_daily_balance:
# 3   formula: avg(credit_balance per day)
# 4   description: [a, b]
METRICS_DOC = {
    "delivery_rate": "emails_delivered / emails_sent as percent",
    "avg_daily_balance": {"formula": "avg(credit_balance per day)", "description": ["a", "b"]},
}
METRICS_LINES = {
    (): 1,
    ("delivery_rate",): 1,
    ("avg_daily_balance",): 2,
    ("avg_daily_balance", "formula"): 3,
    ("avg_daily_balance", "description"): 4,
    ("avg_daily_balance", "description", 0): 4,
    ("avg_daily_balance", "description", 1): 4,
}


def test_the_metrics_file_of_the_reference_gives_unknown_key_missing_key_and_text_too_long_and_no_fourth():
    found = translate(MetricsFile, METRICS_DOC, "metrics/balances.yml", METRICS_LINES)
    assert sorted(triples(found), key=lambda t: t[2]) == [
        ("missing_key", "metrics/balances.yml", 2),
        ("unknown_key", "metrics/balances.yml", 3),
        ("text_too_long", "metrics/balances.yml", 4),
    ]


def test_a_metric_written_with_formula_gives_exactly_unknown_key_and_missing_key():
    doc = {"avg_daily_balance": {"formula": "avg(credit_balance per day)"}}
    lines = {(): 1, ("avg_daily_balance",): 1, ("avg_daily_balance", "formula"): 2}
    found = translate(MetricsFile, doc, "metrics/balances.yml", lines)
    assert sorted(triples(found)) == [
        ("missing_key", "metrics/balances.yml", 1),
        ("unknown_key", "metrics/balances.yml", 2),
    ]


def test_a_metric_missing_is_names_is():
    doc = {"avg_daily_balance": {"description": "x"}}
    lines = {(): 1, ("avg_daily_balance",): 1, ("avg_daily_balance", "description"): 2}
    (finding,) = translate(MetricsFile, doc, "metrics/balances.yml", lines)
    assert finding.code == "missing_key" and "is" in finding.fix


def test_a_metric_that_is_a_number_is_one_bad_value():
    lines = {(): 1, ("rate",): 1}
    assert triples(translate(MetricsFile, {"rate": 3}, "metrics/m.yml", lines)) == [
        ("bad_value", "metrics/m.yml", 1)
    ]


@pytest.mark.parametrize("key", ["allow", "gaps"])
def test_allow_and_gaps_on_a_metric_are_unknown_key(key):
    doc = {"rate": {"is": "emails_sent", key: "none"}}
    lines = {(): 1, ("rate",): 1, ("rate", "is"): 2, ("rate", key): 3}
    assert triples(translate(MetricsFile, doc, "metrics/m.yml", lines)) == [
        ("unknown_key", "metrics/m.yml", 3)
    ]


def test_a_metric_name_that_breaks_the_rule_is_bad_name():
    lines = {(): 1, ("DeliveryRate",): 1}
    found = translate(
        MetricsFile, {"DeliveryRate": "emails_delivered / emails_sent"}, "metrics/m.yml", lines
    )
    assert triples(found) == [("bad_name", "metrics/m.yml", 1)]


# ---------------------------------------------------------------- a tests file
def test_an_unknown_key_in_a_test_is_unknown_key_and_a_test_with_no_call_is_missing_key():
    # 1 t:
    # 2   expect: {verdict: defined}
    # 3   note: x
    doc = {"t": {"expect": {"verdict": "defined"}, "note": "x"}}
    lines = {(): 1, ("t",): 1, ("t", "expect"): 2, ("t", "expect", "verdict"): 2, ("t", "note"): 3}
    assert sorted(triples(translate(TestsFile, doc, "tests/t.yml", lines))) == [
        ("missing_key", "tests/t.yml", 1),
        ("unknown_key", "tests/t.yml", 3),
    ]


def test_a_call_fault_in_a_test_is_one_invalid_request_at_the_test_line():
    # 1 other: ...
    # 4 t:
    # 5   call:
    # 6     limit: "50"
    doc = {"t": {"call": {"limit": "50"}, "expect": {"verdict": "defined"}}}
    lines = {(): 1, ("t",): 4, ("t", "call"): 5, ("t", "call", "limit"): 6, ("t", "expect"): 7}
    assert triples(translate(TestsFile, doc, "tests/t.yml", lines)) == [
        ("invalid_request", "tests/t.yml", 4)
    ]


def test_a_call_limit_below_1_in_a_test_is_invalid_request():
    # greater_than_equal is the call's type; inside a test it is invalid_request
    doc = {"t": {"call": {"limit": 0}, "expect": {"verdict": "defined"}}}
    lines = {(): 1, ("t",): 1, ("t", "call"): 2, ("t", "call", "limit"): 3}
    assert triples(translate(TestsFile, doc, "tests/t.yml", lines)) == [
        ("invalid_request", "tests/t.yml", 1)
    ]


def test_a_test_verdict_outside_the_six_is_bad_value():
    doc = {"t": {"call": {"metrics": ["emails_sent"]}, "expect": {"verdict": "ok"}}}
    lines = {(): 1, ("t",): 1, ("t", "call"): 2, ("t", "expect"): 3, ("t", "expect", "verdict"): 4}
    assert triples(translate(TestsFile, doc, "tests/t.yml", lines)) == [
        ("bad_value", "tests/t.yml", 4)
    ]


def test_a_date_where_a_test_call_period_is_due_is_one_invalid_request_at_the_tests_line():
    # Any fault of a call inside a tests/ file is one invalid_request finding at the test's line;
    # the "put it in quotes" row is for period literals in package files only
    doc = {
        "t": {"call": {"time": {"from": dt.date(2026, 6, 30)}}, "expect": {"verdict": "defined"}}
    }
    lines = {
        (): 1,
        ("t",): 1,
        ("t", "call"): 2,
        ("t", "call", "time"): 3,
        ("t", "call", "time", "from"): 3,
    }
    assert triples(translate(TestsFile, doc, "tests/t.yml", lines)) == [
        ("invalid_request", "tests/t.yml", 1)
    ]


# ---------------------------------------------------------------- rule 1: which line
def test_a_missing_key_takes_the_line_of_the_map_that_lacks_it_not_line_1():
    # 1 table: t
    # 2 snapshot:
    # 3   of: account
    doc = {"table": "t", "snapshot": {"of": "account"}}
    lines = {(): 1, ("table",): 1, ("snapshot",): 2, ("snapshot", "of"): 3}
    assert triples(translate(ModelFile, doc, "models/t.yml", lines)) == [
        ("missing_key", "models/t.yml", 2)
    ]


def test_a_union_label_in_loc_is_dropped_before_the_line_is_looked_up():
    # the error sits at ("measures", "m", "MeasureLong", "internal"); the label is not a key of the document
    doc = {"table": "t", "measures": {"m": {"is": "count()", "internal": "no"}}}
    lines = {
        (): 1,
        ("measures",): 2,
        ("measures", "m"): 3,
        ("measures", "m", "is"): 4,
        ("measures", "m", "internal"): 5,
    }
    assert triples(translate(ModelFile, doc, "models/t.yml", lines)) == [
        ("bad_value", "models/t.yml", 5)
    ]


# ---------------------------------------------------------------- rule 3: a custom error passes through
def custom_error(code: str, loc: tuple, problem: str, fix: str) -> ValidationError:
    return ValidationError.from_exception_data(
        "ModelFile",
        [
            {
                "type": PydanticCustomError(code, "{problem}", {"problem": problem, "fix": fix}),
                "loc": loc,
                "input": "sum(balance_usd) as usd",
            }
        ],
    )


def test_a_custom_error_becomes_its_own_code_at_the_line_of_its_place():
    error = custom_error(
        "snapshot_sum",
        ("measures", "credit_balance"),
        "credit_balance is a sum on a snapshot.",
        "credit_balance: last(balance_usd) as usd",
    )
    found = translate_validation_error(
        error,
        file="models/credit_balances_daily.yml",
        lines=LineMap({(): 1, ("measures",): 6, ("measures", "credit_balance"): 7}),
    )
    assert triples(found) == [("snapshot_sum", "models/credit_balances_daily.yml", 7)]


def test_a_custom_error_keeps_the_fix_the_validator_wrote():
    error = custom_error(
        "snapshot_sum",
        ("measures", "credit_balance"),
        "credit_balance is a sum on a snapshot.",
        "credit_balance: last(balance_usd) as usd",
    )
    (finding,) = translate_validation_error(
        error,
        file="models/credit_balances_daily.yml",
        lines=LineMap({(): 1, ("measures", "credit_balance"): 7}),
    )
    assert finding.fix == "credit_balance: last(balance_usd) as usd"
    assert finding.problem == "credit_balance is a sum on a snapshot."


@pytest.mark.parametrize(
    "code",
    [
        "count_takes_nothing",
        "unknown_function",
        "bad_key_line",
        "bad_arrow",
        "reserved_word",
        "unknown_unit",
        "derived_reads_derived",
    ],
)
def test_every_custom_code_passes_through_unchanged(code):
    error = custom_error(code, ("measures", "m"), "p", "f")
    (finding,) = translate_validation_error(
        error, file="models/t.yml", lines=LineMap({(): 1, ("measures", "m"): 3})
    )
    assert (finding.code, finding.line, finding.fix) == (code, 3, "f")


# ---------------------------------------------------------------- rule 5: an unmapped type
def raw_error(kind: str, loc: tuple) -> ValidationError:
    ctx = (
        {"error": ValueError("boom")}
        if kind == "value_error"
        else {"error": AssertionError("boom")}
    )
    return ValidationError.from_exception_data(
        "ModelFile", [{"type": kind, "loc": loc, "input": 1, "ctx": ctx}]
    )


@pytest.mark.parametrize("kind", ["value_error", "assertion_error"])
def test_an_error_type_with_no_entry_raises_untranslated_error(kind):
    with pytest.raises(UntranslatedError):
        translate_validation_error(
            raw_error(kind, ("table",)), file="models/t.yml", lines=LineMap({(): 1})
        )


@pytest.mark.parametrize("kind", ["value_error", "assertion_error"])
def test_untranslated_error_holds_the_type_and_the_place(kind):
    with pytest.raises(UntranslatedError) as caught:
        translate_validation_error(
            raw_error(kind, ("table",)), file="models/t.yml", lines=LineMap({(): 1})
        )
    assert (caught.value.type, tuple(caught.value.loc)) == (kind, ("table",))


def test_untranslated_error_holds_no_pydantic_sentence(codes):
    with pytest.raises(UntranslatedError) as caught:
        translate_validation_error(
            raw_error("value_error", ("table",)), file="models/t.yml", lines=LineMap({(): 1})
        )
    for word in codes.pydantic_words + ("Value error", "boom"):
        assert word not in str(caught.value), word


def test_frozen_instance_raises_untranslated_error():
    model = ModelFile.model_validate({"table": "t"})
    with pytest.raises(ValidationError) as caught:
        model.table = "u"
    with pytest.raises(UntranslatedError):
        translate_validation_error(caught.value, file="models/t.yml", lines=LineMap({(): 1}))


# ---------------------------------------------------------------- rule 4: no Pydantic sentence, anywhere
SENTENCE_CASES = [
    (PackageFile, PACKAGE_DOC),
    (ModelFile, MODEL_DOC),
    (MetricsFile, METRICS_DOC),
    (GraphFile, {"entities": "account", "links": [1], "routes": 2}),
    (TestsFile, {"t": {"call": {"limit": "50", "group_by": []}, "expect": {"verdict": "x"}}}),
]


@pytest.mark.parametrize("model, doc", SENTENCE_CASES, ids=lambda v: getattr(v, "__name__", ""))
def test_no_translated_problem_or_fix_holds_pydantic_wording(model, doc, codes):
    error = error_of(model, doc)
    for finding in translate_validation_error(error, file="f.yml", lines=LineMap({(): 1})):
        for word in codes.pydantic_words:
            assert word not in finding.problem and word not in finding.fix, (finding.code, word)


@pytest.mark.parametrize("model, doc", SENTENCE_CASES, ids=lambda v: getattr(v, "__name__", ""))
def test_no_translated_problem_or_fix_repeats_pydantic_msg(model, doc):
    error = error_of(model, doc)
    messages = {e["msg"] for e in error.errors()}
    for finding in translate_validation_error(error, file="f.yml", lines=LineMap({(): 1})):
        for message in messages:
            assert message not in finding.problem and message not in finding.fix, finding.code


# ---------------------------------------------------------------- rule 5: the sweep over every field
# For every field of every file model: a missing key (when the field is required), an extra key
# beside it, and a value of each wrong scalar type.
WRONG_VALUES = [1, 1.5, True, "text", ["a"], {"a": 1}, None]

# Each place: the file model, a valid document, and how to reach the nested map the field lives in.
PLACES = {
    "PackageFile": (PackageFile, lambda: {"warehouse": "duckdb", "schema": "s"}, ()),
    "Fill": (PackageFile, lambda: {"warehouse": "duckdb", "schema": "s", "fill": {}}, ("fill",)),
    "GraphFile": (GraphFile, lambda: {}, ()),
    "EntityOptions": (GraphFile, lambda: {"entities": {"account": {}}}, ("entities", "account")),
    "LinkLong": (
        GraphFile,
        lambda: {"links": {"user -> account": {"model": "users"}}},
        ("links", "user -> account"),
    ),
    "ModelFile": (ModelFile, lambda: {"table": "t"}, ()),
    "Snapshot": (
        ModelFile,
        lambda: {"table": "t", "snapshot": {"of": "account", "every": "d"}},
        ("snapshot",),
    ),
    "MeasureLong": (
        ModelFile,
        lambda: {"table": "t", "measures": {"m": {"is": "count()"}}},
        ("measures", "m"),
    ),
    "Rollup": (
        ModelFile,
        lambda: {
            "table": "t",
            "rollups": {"r": {"grain": "month", "clock": "c", "date": "d", "measures": {"m": "m"}}},
        },
        ("rollups", "r"),
    ),
    "MetricLong": (MetricsFile, lambda: {"m": {"is": "emails_sent"}}, ("m",)),
    "TestCase": (TestsFile, lambda: {"t": {"call": {}, "expect": {"verdict": "defined"}}}, ("t",)),
    "TestExpect": (
        TestsFile,
        lambda: {"t": {"call": {}, "expect": {"verdict": "defined"}}},
        ("t", "expect"),
    ),
}
FIELDS_OF = {
    "PackageFile": PackageFile,
    "Fill": Fill,
    "GraphFile": GraphFile,
    "EntityOptions": EntityOptions,
    "LinkLong": LinkLong,
    "ModelFile": ModelFile,
    "Snapshot": Snapshot,
    "MeasureLong": MeasureLong,
    "Rollup": Rollup,
    "MetricLong": MetricLong,
    "TestCase": TestCase,
    "TestExpect": TestExpect,
}

SWEEP = [
    (place, (field.alias or name), field.is_required())
    for place, cls in FIELDS_OF.items()
    for name, field in cls.model_fields.items()
]


def _at(doc, path):
    for key in path:
        doc = doc[key]
    return doc


def _faulty_documents(place: str, key: str, required: bool):
    model, make, path = PLACES[place]
    if required:
        doc = make()
        _at(doc, path).pop(key, None)
        yield model, doc
    doc = make()
    _at(doc, path)["not_a_key_" + key] = 1
    yield model, doc
    for value in WRONG_VALUES:
        doc = make()
        _at(doc, path)[key] = value
        yield model, doc


@pytest.mark.parametrize("place, key, required", SWEEP, ids=[f"{p}.{k}" for p, k, _ in SWEEP])
def test_every_structural_error_of_every_field_has_an_entry_in_the_translator(
    place, key, required, codes
):
    for model, doc in _faulty_documents(place, key, required):
        try:
            model.model_validate(doc)
        except ValidationError as error:
            found = translate_validation_error(error, file="f.yml", lines=LineMap({(): 1}))
            assert found, (place, key, doc)
            assert {f.code for f in found} <= codes.load, (place, key, doc, [f.code for f in found])


@pytest.mark.parametrize("model", [Connection, MetricsFile, TestsFile], ids=lambda m: m.__name__)
@pytest.mark.parametrize("value", WRONG_VALUES[:-1] + [[{"a": 1}]], ids=range(7))
def test_every_structural_error_of_a_root_model_has_an_entry_in_the_translator(model, value, codes):
    for doc in (value, {"name": value}):
        try:
            model.model_validate(doc)
        except ValidationError as error:
            found = translate_validation_error(error, file="f.yml", lines=LineMap({(): 1}))
            assert found and {f.code for f in found} <= codes.load, (doc, [f.code for f in found])
