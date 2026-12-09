"""The public API: the Package, `check_package(live=False)`, `export_contract(physical_types=False)`,
`ArgumentInvalid`, and `render_text`'s argument fault.

Rules held:
- Pigeon's Package names `pigeon`, warehouse `duckdb`, timezone `UTC`, a revision of 12 hex
  characters; it dumps six keys; it cannot be changed; it holds no connection. Pigeon without its
  `routes` line loads with the warning `route_needed` at `sending_accounts`' line: a Package holds
  warnings and info findings only, as a tuple.
- `check_package(pkg, live=False)` gives `live.ran` false, `live.reason` "static", no items, the load
  findings (the same warning), `compare` and `tests` null, a summary of zeros; it never raises for
  the package.
- `export_contract(pkg, physical_types=False)` returns a `Contract` whose dump has no `data_type`
  key, `contract_format_version` 1, the producer `semantic-rails` at the engine's version, one
  resource per model named by the model, no column the table does not have (`email_sends.account_id`),
  `required_by` entries spelled `<kind>:<name>` each once, and `semantic_hash` "sha256:" + the loaded
  package's sha256.
- A malformed `connection` given to `values`, `check_package`, `profile` or `export_contract` raises
  `ArgumentInvalid`, whose findings are errors with `file` and `line` null, code `unknown_key` or
  `bad_value`, and hold no value of the argument.

- `render_text` of something that is not a result raises `TypeError`; an argument of the wrong Python
  type (a number where a Package is due) raises `TypeError`."""

from __future__ import annotations

import json
import re

import pytest
from pydantic import ValidationError

import semantic_rails
from semantic_rails import (
    CheckReport,
    Package,
    check_package,
    export_contract,
    profile,
    render_text,
    values,
)
from semantic_rails.contracts.model import Contract
from semantic_rails.findings import ArgumentInvalid

SENTINEL = "sentinel-value-7c1e93"
PIGEON_MODELS = {
    "accounts",
    "campaigns",
    "credit_balances_daily",
    "email_sends",
    "sms_sends",
    "users",
}
REQUIRED_BY_KINDS = {
    "measure",
    "metric",
    "attribute",
    "key",
    "link",
    "clock",
    "dimension",
    "entity",
    "role",
    "snapshot",
    "valid",
}


def _keys(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from _keys(v)


# ---------------------------------------------------------------- the Package
def test_pigeons_package_names_its_package_warehouse_and_timezone(pkg):
    assert isinstance(pkg, Package)
    assert (pkg.name, pkg.warehouse, pkg.timezone) == ("pigeon", "duckdb", "UTC")


def test_the_revision_is_twelve_hex_characters(pkg):
    assert re.fullmatch(r"[0-9a-f]{12}", pkg.revision)


def test_the_revision_is_the_start_of_the_loaded_packages_sha256(pigeon_load):
    assert re.fullmatch(r"[0-9a-f]{64}", pigeon_load.loaded.sha256)
    assert pigeon_load.package.revision == pigeon_load.loaded.sha256[:12]


ROUTE_NEEDED = ("route_needed", "warning", "models/email_sends.yml", 10)  # sending_accounts


def _where(findings):
    return [(f.code, f.severity, f.file, f.line) for f in findings]


def test_pigeon_loads_with_no_finding(pkg):
    assert pkg.findings == ()


def test_a_package_holds_its_warnings_as_a_tuple(pkg_without_routes):
    assert isinstance(pkg_without_routes.findings, tuple)
    assert ROUTE_NEEDED in _where(pkg_without_routes.findings)
    assert all(f.severity in ("warning", "info") for f in pkg_without_routes.findings)


def test_a_package_dumps_six_keys_and_holds_no_connection(pkg):
    out = pkg.model_dump(mode="json")
    assert list(out) == ["name", "root", "revision", "warehouse", "timezone", "findings"]
    assert "connection" not in json.dumps(out)


def test_a_loaded_package_cannot_be_changed(pkg):
    with pytest.raises(ValidationError):
        pkg.name = "other"
    assert pkg.name == "pigeon"


# ---------------------------------------------------------------- check_package, static
def test_a_static_check_says_the_live_checks_were_not_run_because_static(pkg):
    report = check_package(pkg, live=False)
    assert isinstance(report, CheckReport)
    assert (
        report.live.ran,
        report.live.reason,
        report.live.items,
        report.live.warehouse_error,
    ) == (False, "static", [], None)


@pytest.mark.parametrize(("source", "probe"), [("", True), ("id", False)])
def test_source_column_requires_a_name_and_opt_in(pkg, source, probe):
    with pytest.raises(ArgumentInvalid, match="source_column"):
        check_package(pkg, live=False, source_column=source, suggest_links=probe)


def test_a_static_check_gives_the_load_findings(pkg_without_routes):
    report = check_package(pkg_without_routes, live=False)
    assert report.static.findings == list(pkg_without_routes.findings)
    assert ROUTE_NEEDED in _where(report.static.findings)
    assert report.summary.fail == 0


def test_a_static_check_names_the_package_and_leaves_compare_and_tests_out(pkg):
    report = check_package(pkg, live=False)
    assert (report.package, report.revision, report.warehouse) == ("pigeon", pkg.revision, "duckdb")
    assert (report.compare, report.tests) == (None, None)
    assert report.summary.model_dump() == {
        "fail": 0,
        "warn": 0,
        "ok": 0,
        "not_measured": 0,
        "stopped": 0,
        "failed": 0,
    }


def test_two_static_checks_are_equal_but_for_seconds(pkg):
    first = check_package(pkg, live=False).model_dump(mode="json")
    second = check_package(pkg, live=False).model_dump(mode="json")
    first["live"].pop("seconds"), second["live"].pop("seconds")
    assert first == second


# ---------------------------------------------------------------- export_contract, no warehouse
def test_export_contract_without_physical_types_returns_a_contract(pkg):
    contract = export_contract(pkg, physical_types=False)
    assert isinstance(contract, Contract)
    out = contract.model_dump(mode="json")
    assert out["contract_format_version"] == 1
    assert out["semantic"]["producer"] == {
        "name": "semantic-rails",
        "version": semantic_rails.__version__,
    }


def test_export_contract_without_physical_types_has_no_data_type_key(pkg):
    out = export_contract(pkg, physical_types=False).model_dump(mode="json")
    assert "data_type" not in set(_keys(out))


def test_the_contract_names_the_package_and_hashes_the_loaded_definitions(pkg, pigeon_load):
    package = export_contract(pkg, physical_types=False).model_dump(mode="json")["semantic"][
        "packages"
    ]
    assert len(package) == 1
    assert (package[0]["package_id"], package[0]["package_schema_version"]) == ("pigeon", 1)
    assert package[0]["semantic_hash"] == "sha256:" + pigeon_load.loaded.sha256


def test_the_contract_has_one_resource_per_model_named_by_the_model(pkg):
    resources = export_contract(pkg, physical_types=False).model_dump(mode="json")["semantic"][
        "packages"
    ][0]["resources"]
    assert sorted(r["semantic_model_id"] for r in resources) == sorted(PIGEON_MODELS)


def test_the_contract_lists_no_column_the_table_does_not_have(pkg):
    resources = export_contract(pkg, physical_types=False).model_dump(mode="json")["semantic"][
        "packages"
    ][0]["resources"]
    email_sends = [r for r in resources if r["semantic_model_id"] == "email_sends"][0]
    assert "account_id" not in [c["name"] for c in email_sends["columns"]]


def test_required_by_names_each_definition_once_as_kind_colon_name(pkg):
    resources = export_contract(pkg, physical_types=False).model_dump(mode="json")["semantic"][
        "packages"
    ][0]["resources"]
    for r in resources:
        for col in r["columns"]:
            assert col["required_by"] and len(col["required_by"]) == len(set(col["required_by"]))
            for entry in col["required_by"]:
                kind, _, name = entry.partition(":")
                assert kind in REQUIRED_BY_KINDS and name, entry


def test_each_resources_relation_is_its_table_under_the_packages_schema(pkg):
    # "`relation` is the table under the package's `schema:` (`main.customers`)".
    # Pigeon's schema is `pigeon`, and each of its models names a table of its own name
    resources = export_contract(pkg, physical_types=False).model_dump(mode="json")["semantic"][
        "packages"
    ][0]["resources"]
    assert {r["semantic_model_id"]: r["relation"] for r in resources} == {
        model: f"pigeon.{model}" for model in PIGEON_MODELS
    }


def test_the_contract_carries_no_binding(pkg):
    assert "binding" not in export_contract(pkg, physical_types=False).model_dump(mode="json")


# The check of the dump against the v1 schema reads the engine's package data, so it is a smoke
# test: tests/smoke/api/test_api_off_layer_3.py.


# ---------------------------------------------------------------- format
def test_format_contract_is_the_default(pkg):
    assert export_contract(pkg, format="contract", physical_types=False).model_dump(
        mode="json"
    ) == export_contract(pkg, physical_types=False).model_dump(mode="json")


# ---------------------------------------------------------------- format="metrics"
PIGEON_MEASURES = [
    "accounts",
    "credit_balance",
    "emails_delivered",
    "emails_sent",
    "sending_accounts",
    "sms_cost",
    "sms_sent",
    "users",
]
PIGEON_METRICS = ["avg_account_balance", "avg_daily_balance", "delivery_rate"]
PIGEON_INPUTS = {
    "delivery_rate": ["emails_delivered", "emails_sent"],  # the measures each reads
    "avg_account_balance": ["credit_balance"],
    "avg_daily_balance": ["credit_balance"],
}
MEASURE_ONLY_KEYS = ("class", "allows", "may_be_added_up")


def _metric_document(pkg, **kwargs) -> dict:
    from semantic_rails.contracts.model import MetricCatalog

    document = export_contract(pkg, format="metrics", **kwargs)
    assert isinstance(document, MetricCatalog)
    return document.model_dump(mode="json")


def _rows(pkg) -> dict:
    return {row["name"]: row for row in _metric_document(pkg, physical_types=False)["metrics"]}


def test_format_metrics_returns_the_metric_document_of_version_2_with_its_keys(pkg):
    out = _metric_document(pkg, physical_types=False)
    assert list(out) == ["metric_format_version", "producer", "package", "metrics"]
    assert out["metric_format_version"] == 2
    assert out["producer"] == {
        "name": "semantic-rails",
        "version": semantic_rails.__version__,
    }  # "as in the contract"


def test_the_metric_documents_package_block_names_the_package_its_revision_and_the_contracts_hash(
    pkg,
):
    # "`id` (the package's name), `namespace` (the same name: 0.4.0 has one), `revision` (as
    # `Package.revision`), `semantic_hash` (the `semantic_hash` the v1 contract of the same package carries)"
    block = _metric_document(pkg, physical_types=False)["package"]
    contract = export_contract(pkg, physical_types=False).model_dump(mode="json")["semantic"][
        "packages"
    ][0]
    assert block == {
        "id": "pigeon",
        "namespace": "pigeon",
        "revision": pkg.revision,
        "semantic_hash": contract["semantic_hash"],
    }


def test_the_metric_document_has_one_row_per_measure_and_metric_sorted_by_name(pkg):
    names = [row["name"] for row in _metric_document(pkg, physical_types=False)["metrics"]]
    assert names == sorted(PIGEON_MEASURES + PIGEON_METRICS)


def test_an_internal_definition_has_no_row(pkg_with_internal_emails_sent):
    # "an `internal: true` definition is left out"
    names = [
        row["name"]
        for row in _metric_document(pkg_with_internal_emails_sent, physical_types=False)["metrics"]
    ]
    assert "emails_sent" not in names
    assert "delivery_rate" in names and names == sorted(names)


@pytest.mark.parametrize("name", PIGEON_MEASURES + PIGEON_METRICS)
def test_each_row_has_its_id_kind_and_the_smallest_call_that_asks_for_it(pkg, name):
    row = _rows(pkg)[name]
    assert row["id"] == f"metric.{name}"
    assert row["kind"] == ("measure" if name in PIGEON_MEASURES else "metric")
    assert row["call"] == {"metrics": [name]}


@pytest.mark.parametrize("name", PIGEON_MEASURES + PIGEON_METRICS)
def test_each_rows_inputs_are_the_measures_it_reads_sorted_and_empty_for_a_measure(pkg, name):
    assert _rows(pkg)[name]["inputs"] == PIGEON_INPUTS.get(name, [])


@pytest.mark.parametrize("name", PIGEON_MEASURES + PIGEON_METRICS)
def test_each_rows_formula_is_the_definitions_one_line_as_the_grammar_prints_it(
    pkg, pigeon_load, name
):
    # "`formula` (the definition's one line as the grammar prints it)": the loaded definition's
    # `text` is print_tree of its line.
    loaded = pigeon_load.loaded
    definition = loaded.measures[name] if name in PIGEON_MEASURES else loaded.metrics[name]
    accepted = {definition.text}
    if name in PIGEON_METRICS and definition.unit:
        accepted.add(f"{definition.text} as {definition.unit}")
    assert _rows(pkg)[name]["formula"] in accepted


@pytest.mark.parametrize("name", PIGEON_MEASURES + PIGEON_METRICS)
def test_each_row_carries_what_catalog_gives_for_that_name_with_no_caller_view(pkg, name):
    # "what `catalog` gives for that name with no caller view: `clocks` and `dimensions` for both kinds, and
    # `class`, `allows` and `may_be_added_up` for a measure"
    from semantic_rails import catalog

    entry = catalog(pkg, name=name).entries[0].model_dump(mode="json")
    row = _rows(pkg)[name]
    for key in ("clocks", "dimensions") + (MEASURE_ONLY_KEYS if name in PIGEON_MEASURES else ()):
        assert row[key] == entry[key], key
    if name in PIGEON_METRICS:
        assert not set(MEASURE_ONLY_KEYS) & set(row)  # a key with no value is left out


@pytest.mark.parametrize("name", PIGEON_MEASURES + PIGEON_METRICS)
def test_a_row_carries_a_description_only_when_the_definition_has_one(pkg, name):
    # Pigeon's one description is avg_daily_balance's (metrics/balances.yml); "A key with no value is left out"
    row = _rows(pkg)[name]
    if name == "avg_daily_balance":
        assert row["description"] == "The average day's total credit balance across all accounts."
    else:
        assert "description" not in row


def test_no_key_of_the_metric_document_is_null(pkg):
    # "A key with no value is left out, as in the contract"
    def nulls(value, at=""):
        if isinstance(value, dict):
            for k, v in value.items():
                yield from ([f"{at}.{k}"] if v is None else nulls(v, f"{at}.{k}"))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                yield from nulls(v, f"{at}[{i}]")

    assert list(nulls(_metric_document(pkg, physical_types=False))) == []


class _Recorder:
    """An executor that records what it is sent and answers with no rows."""

    supports_parameters = True

    def __init__(self):
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append(sql)
        return []


@pytest.mark.parametrize(
    "physical_types", [False, True], ids=["no column types", "column types asked"]
)
def test_the_metric_document_makes_no_warehouse_call(pkg, physical_types):
    # "built from the loaded package alone, with no warehouse call"
    executor = _Recorder()
    out = _metric_document(pkg, physical_types=physical_types, connection=executor)
    assert executor.calls == []
    assert out == _metric_document(pkg, physical_types=False)


def test_format_contract_still_returns_the_v1_contract(pkg):
    assert isinstance(export_contract(pkg, format="contract", physical_types=False), Contract)


# ---------------------------------------------------------------- ArgumentInvalid
BAD_CONNECTIONS = [
    ({"no_such_key": SENTINEL}, "unknown_key"),
    ({"path": [SENTINEL]}, "bad_value"),
    ({"statement_timeout_seconds": SENTINEL}, "unknown_key"),
]
CALLERS = {
    "values": lambda pkg, c: values(pkg, "account.plan", connection=c),
    "check_package": lambda pkg, c: check_package(pkg, live=False, connection=c),
    "profile": lambda pkg, c: profile(pkg, connection=c),
    "export_contract": lambda pkg, c: export_contract(pkg, physical_types=False, connection=c),
}


@pytest.mark.parametrize("function", sorted(CALLERS))
@pytest.mark.parametrize(
    "connection, code", BAD_CONNECTIONS, ids=["unknown_key", "list_value", "not_a_connection_key"]
)
def test_a_malformed_connection_raises_argument_invalid_with_findings_that_echo_no_value(
    pkg, function, connection, code
):
    with pytest.raises(ArgumentInvalid) as info:
        CALLERS[function](pkg, connection)
    findings = info.value.findings
    assert findings
    for f in findings:
        assert (f.severity, f.line) == ("error", None)
        assert f.code in ("unknown_key", "bad_value") and f.fix
        assert SENTINEL not in json.dumps(f.model_dump(mode="json"))
    assert code in [f.code for f in findings]
    assert SENTINEL not in str(info.value)


@pytest.mark.parametrize("function", sorted(CALLERS))
def test_an_argument_invalid_finding_has_file_and_line_null(pkg, function):
    with pytest.raises(ArgumentInvalid) as info:
        CALLERS[function](pkg, {"no_such_key": SENTINEL})
    assert [(f.file, f.line) for f in info.value.findings] == [(None, None)] * len(
        info.value.findings
    )


# check_package with live=False runs nothing.
@pytest.mark.parametrize("function", sorted(CALLERS))
def test_a_port_of_the_wrong_type_raises_argument_invalid_bad_value_before_any_driver_is_called(
    pkg_on_postgres, function
):
    with pytest.raises(ArgumentInvalid) as info:
        CALLERS[function](
            pkg_on_postgres,
            {"host": "db.internal", "port": SENTINEL, "database": "pigeon", "user": "reader"},
        )
    assert "bad_value" in [f.code for f in info.value.findings]
    assert SENTINEL not in str(info.value)
    assert SENTINEL not in json.dumps([f.model_dump(mode="json") for f in info.value.findings])


# The two functions that open nothing here (a static check, a contract with no column types) take
# such a map.
@pytest.mark.parametrize("function", ["check_package", "export_contract"])
def test_a_postgresql_map_whose_host_is_a_socket_folder_needs_no_user(pkg_on_postgres, function):
    CALLERS[function](pkg_on_postgres, {"host": "/var/run/postgresql", "database": "pigeon"})


def test_argument_invalid_is_a_value_error(pkg):
    assert issubclass(ArgumentInvalid, ValueError)


# ---------------------------------------------------------------- arguments of the wrong Python type
def test_render_text_of_something_that_is_not_a_result_raises_type_error():
    with pytest.raises(TypeError):
        render_text({"verdict": "defined"})


@pytest.mark.parametrize("function", ["catalog", "query"])
def test_a_number_where_a_package_is_due_raises_type_error(function):
    fn = getattr(semantic_rails, function)
    with pytest.raises(TypeError):
        if function == "query":
            fn(5, {"metrics": ["emails_sent"]}, dry_run=True)
        else:
            fn(5)


def test_render_text_returns_text_for_a_static_check_report(pkg):
    text = render_text(check_package(pkg, live=False))
    assert isinstance(text, str) and text


# ---------------------------------------------------------------- a Package rebuilt from its dump
# "A `Package` is made by `load_package` or `check_package`. One rebuilt from its own dump does not
# carry what was loaded: every public function given one raises `TypeError` saying to call
# `load_package`. It never returns an empty catalog or reads the folder again." The functions that
# take a Package: check_package, catalog, values, query, export_contract and profile.
REBUILT_CALLS = {
    "check_package": lambda p: check_package(p, live=False),
    "catalog": lambda p: semantic_rails.catalog(p),
    "values": lambda p: values(p, "account.plan", connection=_Recorder()),
    "query": lambda p: semantic_rails.query(p, {"metrics": ["emails_sent"]}, dry_run=True),
    "export_contract": lambda p: export_contract(p, physical_types=False),
    "export_contract_metrics": lambda p: export_contract(p, format="metrics", physical_types=False),
    "profile": lambda p: profile(p, connection=_Recorder()),
}


def _rebuild(dump):
    """`Package.model_validate(dump)`, or the exception the class raises when it refuses to be rebuilt.
    A refusal is a `TypeError`, or a `ValueError` (Pydantic's `ValidationError` is one)."""
    try:
        return Package.model_validate(dump)
    except (TypeError, ValueError) as refused:
        return refused


@pytest.fixture(scope="module")
def rebuilt(pkg):
    return _rebuild(pkg.model_dump())


def test_a_package_rebuilt_from_its_dump_dumps_the_same(pkg, rebuilt):
    # The rebuilt value is a Package with the same six keys: only what was loaded is missing; or the
    # class refuses to be rebuilt, naming `load_package`
    if isinstance(rebuilt, Exception):
        assert "load_package" in str(rebuilt)
        return
    assert rebuilt.model_dump(mode="json") == pkg.model_dump(mode="json")


@pytest.mark.parametrize("function", sorted(REBUILT_CALLS))
def test_every_public_function_given_a_rebuilt_package_raises_type_error_naming_load_package(
    rebuilt, function
):
    if isinstance(rebuilt, Exception):  # The class refused; no function is reached
        assert "load_package" in str(rebuilt)
        return
    executor = _Recorder()
    calls = dict(
        REBUILT_CALLS,
        values=lambda p: values(p, "account.plan", connection=executor),
        profile=lambda p: profile(p, connection=executor),
    )
    with pytest.raises(TypeError) as info:
        calls[function](rebuilt)
    assert "load_package" in str(info.value)  # "saying to call `load_package`"
    assert executor.calls == []  # nothing was sent


def test_a_package_rebuilt_from_its_json_dump_raises_type_error_too(pkg):
    rebuilt = _rebuild(pkg.model_dump(mode="json"))
    if isinstance(rebuilt, Exception):
        assert "load_package" in str(rebuilt)
        return
    with pytest.raises(TypeError) as info:
        semantic_rails.catalog(rebuilt)
    assert "load_package" in str(info.value)
