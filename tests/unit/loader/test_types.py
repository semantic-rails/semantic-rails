"""The loader: the types that cross it, built and inspected on their own.

- the keys Python cannot spell (`schema`, `is`, `for`) are read by their key only;"""

from __future__ import annotations

import dataclasses
import datetime as dt

import pytest
import yaml
from pydantic import ValidationError

from semantic_rails.findings import ArgumentInvalid, Finding, LineMap, YamlText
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
from semantic_rails.package_model import (
    ClockDef,
    DerivedColumn,
    EntityDef,
    EntityGraph,
    KeyLine,
    LinkDef,
    LoadedPackage,
    LoadResult,
    MeasureDef,
    MetricDef,
    ModelDef,
    Package,
    RollupDef,
    RouteDef,
    SnapshotDef,
)

FILE_MODELS = [PackageFile, GraphFile, ModelFile, MetricsFile, TestsFile]
NESTED_MODELS = [
    Fill,
    EntityOptions,
    LinkLong,
    MeasureLong,
    MetricLong,
    Snapshot,
    Rollup,
    TestCase,
    TestExpect,
]


def errors_of(model, value) -> list[tuple[str, tuple]]:
    with pytest.raises(ValidationError) as caught:
        model.model_validate(value)
    return [(e["type"], tuple(e["loc"])) for e in caught.value.errors()]


# ---------------------------------------------------------------- Pigeon validates
@pytest.mark.parametrize(
    "path, model",
    [
        ("package.yml", PackageFile),
        ("graph.yml", GraphFile),
        ("models/accounts.yml", ModelFile),
        ("models/users.yml", ModelFile),
        ("models/campaigns.yml", ModelFile),
        ("models/email_sends.yml", ModelFile),
        ("models/sms_sends.yml", ModelFile),
        ("models/credit_balances_daily.yml", ModelFile),
        ("metrics/emails.yml", MetricsFile),
        ("metrics/balances.yml", MetricsFile),
    ],
)
def test_each_pigeon_file_validates_against_its_file_model(pigeon_texts, path, model):
    model.model_validate(yaml.safe_load(pigeon_texts[path]))


def test_pigeon_has_the_ten_files_of_the_reference(pigeon_texts):
    assert sorted(pigeon_texts) == sorted(
        [
            "package.yml",
            "graph.yml",
            "models/accounts.yml",
            "models/users.yml",
            "models/campaigns.yml",
            "models/email_sends.yml",
            "models/sms_sends.yml",
            "models/credit_balances_daily.yml",
            "metrics/emails.yml",
            "metrics/balances.yml",
        ]
    )


# ----------------------------------------------------------------
@pytest.mark.parametrize(
    "model", FILE_MODELS + NESTED_MODELS + [Connection], ids=lambda m: m.__name__
)
def test_every_file_model_is_frozen(model):
    assert model.model_config.get("frozen") is True


@pytest.mark.parametrize(
    "model", FILE_MODELS + NESTED_MODELS + [Connection], ids=lambda m: m.__name__
)
def test_every_file_model_is_strict(model):
    assert model.model_config.get("strict") is True


@pytest.mark.parametrize(
    "model", [PackageFile, GraphFile, ModelFile] + NESTED_MODELS, ids=lambda m: m.__name__
)
def test_every_file_model_that_is_not_a_root_model_forbids_an_unknown_key(model):
    assert model.model_config.get("extra") == "forbid"


def test_a_validated_model_file_cannot_be_changed():
    model = ModelFile.model_validate({"table": "sms_sends"})
    with pytest.raises(ValidationError) as caught:
        model.table = "other"
    assert [e["type"] for e in caught.value.errors()] == ["frozen_instance"]


def test_a_number_where_a_string_is_due_is_refused_not_converted():
    assert errors_of(ModelFile, {"table": 1}) == [("string_type", ("table",))]


def test_a_string_where_a_boolean_is_due_is_refused_not_converted():
    # `shared: "yes"`
    assert errors_of(ModelFile, {"table": "t", "shared": "yes"}) == [("bool_type", ("shared",))]


# ---------------------------------------------------------------- keys Python cannot spell
def test_package_file_reads_schema_by_its_key_and_dumps_it_under_the_key():
    package = PackageFile.model_validate({"warehouse": "duckdb", "schema": "pigeon"})
    assert package.model_dump(mode="json")["schema"] == "pigeon"


def test_package_file_refuses_schema_spelt_with_the_underscore():
    found = errors_of(PackageFile, {"warehouse": "duckdb", "schema_": "pigeon"})
    assert ("extra_forbidden", ("schema_",)) in found
    assert ("missing", ("schema",)) in found


def test_measure_long_form_reads_is_by_its_key():
    assert MeasureLong.model_validate({"is": "count()"}).model_dump(mode="json")["is"] == "count()"


def test_measure_long_form_refuses_is_spelt_with_the_underscore():
    assert ("extra_forbidden", ("is_",)) in errors_of(MeasureLong, {"is_": "count()"})


def test_metric_long_form_reads_for_by_its_key():
    metric = MetricLong.model_validate({"is": "emails_sent", "for": ["account with sms_sent > 1"]})
    assert metric.model_dump(mode="json")["for"] == ["account with sms_sent > 1"]


def test_metric_long_form_refuses_for_spelt_with_the_underscore():
    assert ("extra_forbidden", ("for_",)) in errors_of(
        MetricLong, {"is": "emails_sent", "for_": []}
    )


def test_snapshot_reads_of_and_every():
    snapshot = Snapshot.model_validate({"of": "account", "every": "balance_date"})
    assert (snapshot.of, snapshot.every, snapshot.gaps) == ("account", "balance_date", None)


@pytest.mark.parametrize("model", [TestsFile, TestCase, TestExpect], ids=lambda m: m.__name__)
def test_the_models_named_test_are_not_collected_as_tests(model):
    assert model.__test__ is False


# ---------------------------------------------------------------- defaults
def test_package_file_defaults_are_those_of_the_reference():
    package = PackageFile.model_validate({"warehouse": "duckdb", "schema": "pigeon"})
    assert (package.package, package.timezone, package.week_start, package.connection) == (
        None,
        "UTC",
        "monday",
        None,
    )
    assert (package.fill.empty_periods, package.fill.snapshot_gaps) == ("none", "none")


def test_model_file_defaults_leave_every_optional_key_empty():
    model = ModelFile.model_validate({"table": "t"})
    assert (model.derived, model.keys, model.clocks, model.dimensions, model.measures) == (
        {},
        {},
        [],
        [],
        {},
    )
    assert (model.snapshot, model.valid, model.shared, model.rollups) == (None, None, False, {})


def test_measure_long_form_defaults():
    measure = MeasureLong.model_validate({"is": "count()"})
    assert (measure.internal, measure.allow, measure.gaps, measure.tags) == (False, None, None, [])


@pytest.mark.parametrize(
    "warehouse",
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
)
def test_each_of_the_nine_warehouses_is_accepted(warehouse):
    assert (
        PackageFile.model_validate({"warehouse": warehouse, "schema": "s"}).warehouse == warehouse
    )


@pytest.mark.parametrize(
    "operation",
    [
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
    ],
)
def test_each_of_the_fourteen_operations_is_accepted_in_allow(operation):
    assert MeasureLong.model_validate({"is": "count()", "allow": [operation]}).allow == [operation]


def test_entities_may_be_a_list_or_a_map_of_options():
    GraphFile.model_validate({"entities": ["account", "user"]})
    graph = GraphFile.model_validate(
        {"entities": {"account": {}, "customer_account": {"disallowed_names": ["caid"]}}}
    )
    assert graph.entities["customer_account"].disallowed_names == ["caid"]


def test_a_link_may_be_a_model_name_or_a_long_form():
    graph = GraphFile.model_validate(
        {
            "links": {
                "user -> account": {
                    "model": "users",
                    "description": "Each user belongs to one account.",
                },
                "campaign -> account": "campaigns",
            }
        }
    )
    assert graph.links["campaign -> account"] == "campaigns"
    assert graph.links["user -> account"].model == "users"


def test_the_reference_rollup_validates():
    model = ModelFile.model_validate(
        {
            "table": "orders",
            "keys": {"order_id": "primary order", "store_id": "foreign store"},
            "clocks": ["ordered_at", "closed_at"],
            "dimensions": ["store_id"],
            "measures": {
                "revenue": "sum(amount) by ordered_at as usd",
                "order_count": "count() by ordered_at",
            },
            "rollups": {
                "orders_monthly": {
                    "grain": "month",
                    "clock": "ordered_at",
                    "date": "month_start",
                    "keys": ["store_id"],
                    "dimensions": ["store_id"],
                    "measures": {"revenue": "revenue", "order_count": "order_count"},
                }
            },
        }
    )
    assert model.rollups["orders_monthly"].grain == "month"


def test_the_reference_tests_file_validates():
    TestsFile.model_validate(
        {
            "emails_by_plan_q1": {
                "call": {
                    "metrics": ["emails_sent"],
                    "by": ["account.plan"],
                    "time": {"from": "2026-01", "to": "2026-03"},
                },
                "expect": {
                    "verdict": "defined",
                    "rows": [
                        {"account.plan": "agency", "emails_sent": 3921},
                        {"account.plan": "free", "emails_sent": 149},
                        {"account.plan": "pro", "emails_sent": 19729},
                        {"account.plan": "starter", "emails_sent": 6386},
                    ],
                },
            },
            "sum_of_balances_refused": {
                "call": {
                    "metrics": [{"naive": "sum(credit_balance per day)"}],
                    "time": {"from": "2026-01", "to": "2026-01"},
                },
                "expect": {"verdict": "not_available", "reason": "forbidden_by_rule"},
            },
        }
    )


# ---------------------------------------------------------------- what the S step hands the translator
S_FAULTS = [
    (
        "misspelt top-level key",
        PackageFile,
        {"warehose": "duckdb", "warehouse": "duckdb", "schema": "s"},
        [("extra_forbidden", ("warehose",))],
    ),
    (
        "fill empty_periods false",
        PackageFile,
        {"warehouse": "duckdb", "schema": "s", "fill": {"empty_periods": False}},
        [("literal_error", ("fill", "empty_periods"))],
    ),
    ("schema removed", PackageFile, {"warehouse": "duckdb"}, [("missing", ("schema",))]),
    (
        "unknown warehouse",
        PackageFile,
        {"warehouse": "oracle", "schema": "s"},
        [("literal_error", ("warehouse",))],
    ),
    (
        "week_start tuesday",
        PackageFile,
        {"warehouse": "duckdb", "schema": "s", "week_start": "tuesday"},
        [("literal_error", ("week_start",))],
    ),
    (
        "package name in capitals",
        PackageFile,
        {"package": "Pigeon", "warehouse": "duckdb", "schema": "s"},
        [("string_pattern_mismatch", ("package",))],
    ),
    (
        "links as a list",
        GraphFile,
        {"links": ["user -> account: users"]},
        [("dict_type", ("links",))],
    ),
    (
        "routes as a list",
        GraphFile,
        {"routes": ["email_sends -> account: through user"]},
        [("dict_type", ("routes",))],
    ),
    ("table missing", ModelFile, {"keys": {}}, [("missing", ("table",))]),
    (
        "times instead of clocks",
        ModelFile,
        {"table": "t", "times": ["sent_at"]},
        [("extra_forbidden", ("times",))],
    ),
    (
        "dimensions as a string",
        ModelFile,
        {"table": "t", "dimensions": "plan"},
        [("list_type", ("dimensions",))],
    ),
    (
        "valid of one column",
        ModelFile,
        {"table": "t", "valid": ["valid_from"]},
        [("too_short", ("valid",))],
    ),
    (
        "valid of three columns",
        ModelFile,
        {"table": "t", "valid": ["a", "b", "c"]},
        [("too_long", ("valid",))],
    ),
    (
        "snapshot as a list",
        ModelFile,
        {"table": "t", "snapshot": ["account"]},
        [("model_type", ("snapshot",))],
    ),
    (
        "snapshot gaps unknown",
        ModelFile,
        {"table": "t", "snapshot": {"of": "a", "every": "d", "gaps": "zero"}},
        [("literal_error", ("snapshot", "gaps"))],
    ),
    (
        "description not a string",
        ModelFile,
        {"table": "t", "description": ["a", "b"]},
        [("string_type", ("description",))],
    ),
    (
        "description over 500 characters",
        ModelFile,
        {"table": "t", "description": "x" * 501},
        [("string_too_long", ("description",))],
    ),
    # Caveat is no key of a model file, so it is refused as an extra key, whatever it holds
    (
        "a caveat on a model",
        ModelFile,
        {"table": "t", "caveat": "x"},
        [("extra_forbidden", ("caveat",))],
    ),
    (
        "a caveat on a measure's long form",
        MeasureLong,
        {"is": "count()", "caveat": "x"},
        [("extra_forbidden", ("caveat",))],
    ),
    (
        "a caveat on a metric's long form",
        MetricLong,
        {"is": "emails_sent", "caveat": "x"},
        [("extra_forbidden", ("caveat",))],
    ),
    (
        "a caveat on a link's long form",
        LinkLong,
        {"model": "users", "caveat": "x"},
        [("extra_forbidden", ("caveat",))],
    ),
    (
        "measure name in capitals",
        ModelFile,
        {"table": "t", "measures": {"SmsSent": "count()"}},
        [("string_pattern_mismatch", ("measures", "SmsSent", "[key]"))],
    ),
    (
        "derived name in capitals",
        ModelFile,
        {"table": "t", "derived": {"SlotKey": "slot_id"}},
        [("string_pattern_mismatch", ("derived", "SlotKey", "[key]"))],
    ),
    (
        "rollup with no measure",
        ModelFile,
        {
            "table": "t",
            "rollups": {"r": {"grain": "month", "clock": "c", "date": "d", "measures": {}}},
        },
        [("too_short", ("rollups", "r", "measures"))],
    ),
    (
        "rollup grain hour",
        ModelFile,
        {
            "table": "t",
            "rollups": {"r": {"grain": "hour", "clock": "c", "date": "d", "measures": {"a": "a"}}},
        },
        [("literal_error", ("rollups", "r", "grain"))],
    ),
    (
        "rollup without grain",
        ModelFile,
        {"table": "t", "rollups": {"r": {"clock": "c", "date": "d", "measures": {"a": "a"}}}},
        [("missing", ("rollups", "r", "grain"))],
    ),
    ("a file that is not a map", ModelFile, ["table", "t"], [("model_type", ())]),
]


@pytest.mark.parametrize(
    "model, value, expected", [row[1:] for row in S_FAULTS], ids=[row[0] for row in S_FAULTS]
)
def test_each_structural_fault_reaches_the_translator_as_the_type_and_place_the_reference_keys_on(
    model, value, expected
):
    found = errors_of(model, value)
    for error in expected:
        assert error in found, found


def test_a_measure_that_is_a_number_is_refused_once_per_shape_at_the_measures_place():
    # The translator makes these one bad_value
    found = errors_of(ModelFile, {"table": "t", "measures": {"accounts": 3}})
    assert {loc[:2] for _, loc in found} == {("measures", "accounts")}
    assert len(found) == 2


def test_a_metric_long_form_with_formula_for_is_is_refused_inside_the_long_form():
    found = errors_of(
        MetricsFile, {"avg_daily_balance": {"formula": "avg(credit_balance per day)"}}
    )
    assert ("missing", ("avg_daily_balance", "MetricLong", "is")) in found
    assert ("extra_forbidden", ("avg_daily_balance", "MetricLong", "formula")) in found


def test_entities_as_a_string_is_refused_once_per_shape_at_the_entities_place():
    found = errors_of(GraphFile, {"entities": "account"})
    assert {loc[0] for _, loc in found} == {"entities"} and len(found) == 2


def test_additive_in_a_measure_long_form_is_an_extra_key_inside_the_long_form():
    found = errors_of(
        ModelFile, {"table": "t", "measures": {"m": {"is": "sum(x)", "additive": False}}}
    )
    assert ("extra_forbidden", ("measures", "m", "MeasureLong", "additive")) in found


def test_an_unknown_operation_in_allow_is_a_literal_error_at_its_entry():
    found = errors_of(
        ModelFile, {"table": "t", "measures": {"m": {"is": "count()", "allow": ["avgg"]}}}
    )
    assert ("literal_error", ("measures", "m", "MeasureLong", "allow", 0)) in found


@pytest.mark.parametrize(
    "model, value",
    [
        (MetricLong, {"is": "x", "allow": ["avg"]}),
        (MetricLong, {"is": "x", "gaps": "none"}),
    ],
    ids=["allow on a metric", "gaps on a metric"],
)
def test_allow_and_gaps_are_unknown_keys_on_a_metric(model, value):
    # "Allow and gaps belong to measures; on a metric they are unknown keys"
    assert [t for t, _ in errors_of(model, value)] == ["extra_forbidden"]


def test_a_test_call_with_a_string_limit_is_refused_inside_the_call():
    found = errors_of(TestsFile, {"t": {"call": {"limit": "50"}, "expect": {"verdict": "defined"}}})
    assert found == [("int_type", ("t", "call", "limit"))]


def test_a_test_call_period_written_as_a_date_is_refused():
    # YAML reads 2026-06-30 unquoted as a date
    found = errors_of(
        TestsFile,
        {"t": {"call": {"time": {"from": dt.date(2026, 6, 30)}}, "expect": {"verdict": "defined"}}},
    )
    assert found == [("string_type", ("t", "call", "time", "from"))]


# ---------------------------------------------------------------- Finding, LineMap, YamlText
def test_finding_fields_follow_reference_order_with_optional_technical_owner_last():
    finding = Finding(
        code="snapshot_sum",
        severity="error",
        file="models/credit_balances_daily.yml",
        line=7,
        problem="p",
        fix="credit_balance: last(balance_usd) as usd",
    )
    assert list(finding.model_dump(mode="json")) == [
        "code",
        "severity",
        "file",
        "line",
        "problem",
        "fix",
        "technical_owner",
    ]
    assert finding.model_dump(mode="json")["technical_owner"] is None


def test_the_reference_finding_example_validates_as_a_finding():
    Finding.model_validate(
        {
            "severity": "error",
            "file": "models/credit_balances_daily.yml",
            "line": 7,
            "code": "snapshot_sum",
            "problem": "credit_balance is sum(balance_usd), but this table is a snapshot (line 5).",
            "fix": "credit_balance: last(balance_usd) as usd",
        }
    )


def test_finding_line_may_be_null():
    assert (
        Finding(
            code="file_not_read",
            severity="error",
            file="policies.yml",
            line=None,
            problem="p",
            fix="f",
        ).line
        is None
    )


@pytest.mark.parametrize("severity", ["fatal", "Error", "notice"])
def test_finding_refuses_a_severity_outside_error_warning_info(severity):
    with pytest.raises(ValidationError):
        Finding(code="x", severity=severity, file="f", line=1, problem="p", fix="f")


def test_finding_refuses_an_extra_field():
    with pytest.raises(ValidationError):
        Finding.model_validate(
            {
                "code": "x",
                "severity": "error",
                "file": "f",
                "line": 1,
                "problem": "p",
                "fix": "f",
                "message": "m",
            }
        )


def test_finding_is_frozen():
    finding = Finding(code="x", severity="error", file="f", line=1, problem="p", fix="f")
    with pytest.raises(ValidationError):
        finding.code = "y"


def test_line_map_and_yaml_text_are_frozen_dataclasses():
    lines = LineMap({(): 1})
    text = YamlText(file="graph.yml", data=None, lines=lines, findings=())
    for value, field in ((lines, "lines"), (text, "data")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, field, None)


# ---------------------------------------------------------------- Package and the internal model
def _package(findings=()) -> Package:
    return Package(
        name="pigeon",
        root="pigeon",
        revision="0123456789ab",
        warehouse="duckdb",
        timezone="UTC",
        findings=findings,
    )


def test_package_dumps_exactly_its_six_public_fields_in_order():
    assert list(_package().model_dump(mode="json")) == [
        "name",
        "root",
        "revision",
        "warehouse",
        "timezone",
        "findings",
    ]


def test_package_dump_holds_no_connection():
    assert "connection" not in _package().model_dump(mode="json")


def test_package_findings_dump_as_a_list():
    warning = Finding(
        code="route_needed",
        severity="warning",
        file="models/email_sends.yml",
        line=10,
        problem="p",
        fix="email_sends -> account: through user",
    )
    assert isinstance(_package((warning,)).model_dump(mode="json")["findings"], list)


def test_package_is_frozen():
    with pytest.raises(ValidationError):
        _package().name = "other"


def test_package_holds_findings_as_a_tuple():
    warning = Finding(
        code="pass_through_metric",
        severity="warning",
        file="metrics/emails.yml",
        line=2,
        problem="p",
        fix="f",
    )
    assert isinstance(_package((warning,)).findings, tuple)


@pytest.mark.parametrize(
    "cls",
    [
        KeyLine,
        DerivedColumn,
        ClockDef,
        SnapshotDef,
        RollupDef,
        ModelDef,
        MeasureDef,
        MetricDef,
        EntityDef,
        LinkDef,
        RouteDef,
        EntityGraph,
        LoadedPackage,
        LoadResult,
    ],
    ids=lambda c: c.__name__,
)
def test_every_internal_type_of_the_loaded_package_is_a_frozen_dataclass(cls):
    assert dataclasses.is_dataclass(cls)
    assert cls.__dataclass_params__.frozen is True


def test_loaded_package_carries_both_revision_and_sha256():
    names = [f.name for f in dataclasses.fields(LoadedPackage)]
    assert "revision" in names and "sha256" in names and "connection" in names


# ---------------------------------------------------------------- ArgumentInvalid (findings.py)
def test_argument_invalid_is_a_value_error_carrying_its_findings():
    # One finding per fault, file "connection.<key>", line null
    finding = Finding(
        code="unknown_key",
        severity="error",
        file="connection.hostname",
        line=None,
        problem="p",
        fix="host",
    )
    error = ArgumentInvalid([finding])
    assert isinstance(error, ValueError)
    assert error.findings == [finding]
