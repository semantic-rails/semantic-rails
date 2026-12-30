"""The smoke tests smoke tests of the command line, `semantic-rails`, on Pigeon and its read-only
DuckDB file.

Rules held:
- `--dry-run` and `"dry_run": true` in the call each give a dry run, which needs no connection.
- The JSON reader refuses a key sent twice: `invalid_request` at that key.
- `--timeout-s 0` and a `--query-tag` outside the rule are `invalid_request` at `timeout_s` and
  `query_tag`.
- `check --static` reports `live.reason` "static"; `check` with no connection found reports
  "no_connection" and exits 0; `check` on Pigeon with its warehouse runs the live checks, finds no
  `fail` (every claim holds) and exits 0.
- `catalog`, `values` and `export-contract` print their typed results; `export-contract --format
  validation` is the default contract; with no connection the contract has no `data_type`; `--format
  metrics` prints the metric document of version 2 and exits 0.
- Without `--json`, `catalog` prints `render_text(catalog)`: one `Group by:` line and one `Clocks:`
  line for a measure's entry and for a metric's.
- The warehouse file is read only: the session's read-only connection stays open throughout, and
  every table's row count is unchanged at the end."""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.smoke

CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03"},
}
CALL_64 = {"metrics": ["accounts"], "by": ["user.country"]}
CALL_65 = {
    "metrics": ["emails_sent"],
    "time": {"from": "2026-01", "through": "2026-06", "grain": "month"},
}
CALL_67 = {
    "metrics": ["emails_sent"],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    "dry_run": True,
}
CHECKS = {
    "columns_exist",
    "key_types",
    "key_unique",
    "link_orphans",
    "key_orphans",
    "route_divergence",
    "snapshot_grain",
    "snapshot_gaps",
    "valid_overlaps",
    "load_dates",
}


def _query(run_cli, package, call, *flags):
    return run_cli(
        "query", "--path", str(package), "--query-json", json.dumps(call), "--json", *flags
    )


# ---------------------------------------------------------------- query
def test_a_defined_answer_exits_0_with_the_routing_of_the_reference(cli, run_cli, connected_pigeon):
    done = _query(run_cli, connected_pigeon, CALL_61)
    assert done.code == 0, done.stderr
    assert (done.json["verdict"], done.json["reason"], done.json["dry_run"]) == (
        "defined",
        None,
        False,
    )
    assert [(r["entity"], r["used"], r["chosen_by"]) for r in done.json["routing"]] == [
        ("account", "user.account", "package_route")
    ]
    assert done.json["rows"] is not None and done.json["warehouse_error"] is None


def test_a_prefix_is_the_callers_chain_through_the_command_line(cli, run_cli, connected_pigeon):
    call = {**CALL_61, "by": ["campaign.account.plan"]}
    done = _query(run_cli, connected_pigeon, call)
    assert done.code == 0, done.stderr
    assert [(r["used"], r["chosen_by"]) for r in done.json["routing"]] == [
        ("campaign.account", "caller_chain")
    ]


def test_no_route_exits_1_with_its_readings_by_name(cli, run_cli, connected_pigeon):
    done = _query(run_cli, connected_pigeon, CALL_64)
    assert done.code == 1
    assert (done.json["verdict"], done.json["reason"]) == ("not_available", "no_route")
    assert [b["send"] for b in done.json["routing"][0]["by_name"]] == [
        "owner.country",
        "billing.country",
        "any(user).country",
    ]


def test_an_invalid_request_exits_1_with_the_place_of_the_fault(cli, run_cli, plain_pigeon):
    done = _query(run_cli, plain_pigeon, CALL_65)
    assert done.code == 1
    assert done.json["verdict"] == "invalid_request"
    assert [e["at"] for e in done.json["errors"]] == ["time.through"]


def test_a_key_sent_twice_is_invalid_request_at_that_key(cli, run_cli, plain_pigeon):
    text = '{"metrics": ["emails_sent"], "metrics": ["sms_sent"], "dry_run": true}'
    done = run_cli("query", "--path", str(plain_pigeon), "--query-json", text, "--json")
    assert done.code == 1
    assert done.json["verdict"] == "invalid_request"
    assert "metrics" in [e["at"] for e in done.json["errors"]]


@pytest.mark.parametrize("how", ["flag", "key"])
def test_a_dry_run_needs_no_connection_and_exits_0(cli, run_cli, plain_pigeon, how):
    if how == "flag":
        done = _query(
            run_cli, plain_pigeon, {k: v for k, v in CALL_67.items() if k != "dry_run"}, "--dry-run"
        )
    else:
        done = _query(run_cli, plain_pigeon, CALL_67)
    assert done.code == 0, done.stderr
    assert (done.json["verdict"], done.json["dry_run"], done.json["rows"]) == (
        "defined",
        True,
        None,
    )
    assert done.json["null_reasons"]["rows"] == "dry_run"


def test_a_run_with_no_connection_found_is_failed_and_exits_2(cli, run_cli, plain_pigeon):
    done = _query(run_cli, plain_pigeon, CALL_61)
    assert done.code == 2
    assert (done.json["verdict"], done.json["warehouse_error"]["kind"]) == (
        "failed",
        "warehouse_error",
    )


@pytest.fixture
def unreachable_pigeon(plain_pigeon, tmp_path):
    import shutil

    root = tmp_path / "pigeon"
    shutil.copytree(plain_pigeon, root)
    yml = root / "package.yml"
    yml.write_text(
        yml.read_text(encoding="utf-8").rstrip("\n")
        + f"\nconnection:\n  path: {tmp_path / 'no_such_folder_4a8e' / 'pigeon.duckdb'}\n",
        encoding="utf-8",
    )
    return root


def test_a_query_whose_connection_cannot_be_opened_is_connection_failed_and_exits_2(
    cli, run_cli, unreachable_pigeon
):
    done = _query(run_cli, unreachable_pigeon, CALL_61)
    assert done.code == 2, (done.code, done.stderr)
    assert (done.json["verdict"], done.json["warehouse_error"]["kind"]) == (
        "failed",
        "connection_failed",
    )


def test_values_whose_connection_cannot_be_opened_is_connection_failed_and_exits_2(
    cli, run_cli, unreachable_pigeon
):
    done = run_cli("values", "account.plan", "--path", str(unreachable_pigeon), "--json")
    assert done.code == 2, (done.code, done.stderr)
    assert done.json["warehouse_error"]["kind"] == "connection_failed"
    assert done.json["values"] == []


def test_timeout_s_zero_is_invalid_request_at_timeout_s(cli, run_cli, plain_pigeon):
    done = _query(run_cli, plain_pigeon, CALL_67, "--timeout-s", "0")
    assert done.code == 1
    assert [e["at"] for e in done.json["errors"]] == ["timeout_s"]


def test_a_query_tag_outside_the_rule_is_invalid_request_at_query_tag(cli, run_cli, plain_pigeon):
    done = _query(run_cli, plain_pigeon, CALL_67, "--query-tag", "a;b")
    assert done.code == 1
    assert [e["at"] for e in done.json["errors"]] == ["query_tag"]


def test_a_run_with_a_timeout_and_a_tag_answers(cli, run_cli, connected_pigeon):
    done = _query(
        run_cli, connected_pigeon, CALL_61, "--timeout-s", "60", "--query-tag", "smoke:tests"
    )
    assert done.code == 0, done.stderr
    assert done.json["verdict"] == "defined"


def test_without_json_the_text_is_printed_with_the_same_exit_code(cli, run_cli, plain_pigeon):
    done = run_cli("query", "--path", str(plain_pigeon), "--query-json", json.dumps(CALL_64))
    assert done.code == 1
    assert done.stdout.strip()


# ---------------------------------------------------------------- the text and its flags
# "The command line takes `--verbose` and `--sql` on `query` ... `--typed` and `--json` are unchanged."
DEFINITIONS, READ, SQL_ = "Definitions used", "Read from the warehouse:", "SQL:"


def _text(run_cli, package, call, *flags):
    return run_cli("query", "--path", str(package), "--query-json", json.dumps(call), *flags)


def test_the_text_of_an_answer_is_compact_by_default(cli, run_cli, connected_pigeon):
    done = _text(run_cli, connected_pigeon, CALL_61)
    assert done.code == 0, done.stderr
    assert done.stdout.startswith("DEFINED")
    for absent in (DEFINITIONS, READ, SQL_):
        assert absent not in done.stdout
    # "The text ends with one line, `Package <package>, revision <revision>.`"
    assert done.stdout.strip().splitlines()[-1].startswith("Package pigeon, revision ")


def test_sql_adds_the_sql_and_nothing_else_to_the_text_of_an_answer(cli, run_cli, connected_pigeon):
    done = _text(run_cli, connected_pigeon, CALL_61, "--sql")
    assert done.code == 0, done.stderr
    assert SQL_ in done.stdout
    assert DEFINITIONS not in done.stdout and READ not in done.stdout


def test_verbose_prints_the_definitions_what_was_read_and_the_sql(cli, run_cli, connected_pigeon):
    done = _text(run_cli, connected_pigeon, CALL_61, "--verbose")
    assert done.code == 0, done.stderr
    positions = [done.stdout.index(s) for s in (DEFINITIONS, READ, SQL_)]
    assert positions == sorted(positions)


def test_a_dry_run_prints_its_sql_without_being_asked(cli, run_cli, plain_pigeon):
    # A dry run needs no connection
    done = _text(run_cli, plain_pigeon, CALL_67)
    assert done.code == 0, done.stderr
    assert SQL_ in done.stdout
    assert DEFINITIONS not in done.stdout and READ not in done.stdout


def test_a_refusal_takes_the_two_flags_and_keeps_its_exit_code(cli, run_cli, plain_pigeon):
    # a refusal compiled nothing, so the flags have no section to add; they are still taken
    plain = _text(run_cli, plain_pigeon, CALL_64)
    for flag in ("--verbose", "--sql"):
        done = _text(run_cli, plain_pigeon, CALL_64, flag)
        assert done.code == plain.code == 1
        assert done.stdout.startswith("NOT AVAILABLE")
        assert SQL_ not in done.stdout


@pytest.mark.parametrize("flag", ["--verbose", "--sql"])
def test_the_typed_result_is_the_same_with_and_without_the_flags(cli, run_cli, plain_pigeon, flag):
    # "The typed `QueryResult` does not change"; "`--typed` and `--json` are unchanged"
    call = {**CALL_67, "time": {**CALL_67["time"], "now": "2026-07-01T00:00:00Z"}}
    assert (
        _query(run_cli, plain_pigeon, call, flag).json == _query(run_cli, plain_pigeon, call).json
    )


def test_json_with_verbose_and_sql_is_accepted_and_prints_the_typed_result_it_prints_without_them(
    cli, run_cli, connected_pigeon
):
    # "`--json` or `--typed` together with `--verbose` or `--sql` is accepted, and the typed output
    # is the same as without them: the two flags change text only." An answer with rows, and the two
    # flags at once
    call = {**CALL_61, "time": {**CALL_61["time"], "now": "2026-07-01T00:00:00Z"}}
    plain = _query(run_cli, connected_pigeon, call)
    assert plain.code == 0 and plain.json["verdict"] == "defined", plain.stderr
    for flags in (("--verbose",), ("--sql",), ("--verbose", "--sql")):
        done = _query(run_cli, connected_pigeon, call, *flags)
        assert done.code == 0, (flags, done.stderr)
        assert done.json == plain.json, flags


@pytest.mark.parametrize(
    "flags", [(), ("--verbose",), ("--sql",)], ids=["default", "verbose", "sql"]
)
def test_the_text_of_an_invalid_request_ends_with_the_package_line(
    cli, run_cli, plain_pigeon, flags
):
    # "Every text of a `QueryResult` names the package and its revision once ... That holds for an
    # invalid request too, in the default text and with `verbose=True`"
    done = _text(run_cli, plain_pigeon, CALL_65, *flags)
    assert done.code == 1
    assert done.stdout.startswith("INVALID REQUEST")
    lines = [line for line in done.stdout.strip().splitlines() if line.strip()]
    assert lines[-1].startswith("Package pigeon, revision ")
    assert sum(line.startswith("Package pigeon, revision ") for line in lines) == 1
    assert DEFINITIONS not in done.stdout


# ---------------------------------------------------------------- the old policy flags
# Without the flag the same dry run exits 0 with its verdict, and the same listing exits 0 (the
# tests above and below).
OLD_POLICY_FLAGS = ["--environment", "--audience"]


@pytest.mark.parametrize("flag", OLD_POLICY_FLAGS)
def test_query_no_longer_takes_an_old_policy_flag(cli, run_cli, plain_pigeon, flag):
    done = _query(run_cli, plain_pigeon, CALL_67, flag, "analyst")
    assert done.code != 0, done.stdout
    assert not (isinstance(done.json, dict) and done.json.get("verdict") in ("defined", "composed"))


@pytest.mark.parametrize("flag", OLD_POLICY_FLAGS)
def test_catalog_no_longer_takes_an_old_policy_flag(cli, run_cli, plain_pigeon, flag):
    done = run_cli("catalog", "--path", str(plain_pigeon), "--json", flag, "analyst")
    assert done.code != 0, done.stdout
    assert not (isinstance(done.json, dict) and done.json.get("entries"))


# ---------------------------------------------------------------- catalog and values
def test_catalog_prints_the_typed_catalog(cli, run_cli, plain_pigeon):
    done = run_cli("catalog", "--path", str(plain_pigeon), "--json")
    assert done.code == 0, done.stderr
    assert (done.json["package"], done.json["refusal"]) == ("pigeon", None)
    assert done.json["total"] == len(done.json["entries"]) > 0


def test_catalog_with_a_name_returns_that_entry(cli, run_cli, plain_pigeon):
    done = run_cli("catalog", "emails_sent", "--path", str(plain_pigeon), "--json")
    assert done.code == 0, done.stderr
    assert [(e["name"], e["kind"], e["class"]) for e in done.json["entries"]] == [
        ("emails_sent", "measure", "event_count")
    ]


def test_catalog_shows_what_a_measure_and_a_metric_can_be_grouped_by_and_dated_by_with_no_connection(
    cli, run_cli, plain_pigeon
):
    # Which names each list holds is held in tests/unit/api/test_catalog.py; here, that the command
    # prints the two new keys
    measure = run_cli("catalog", "emails_sent", "--path", str(plain_pigeon), "--json")
    assert measure.code == 0, measure.stderr
    assert {"status", "user.country", "campaign.channel", "account.plan"} <= set(
        measure.json["entries"][0]["dimensions"]
    )
    metric = run_cli("catalog", "delivery_rate", "--path", str(plain_pigeon), "--json")
    assert metric.code == 0, metric.stderr
    entry = metric.json["entries"][0]
    assert {"status", "user.country", "campaign.channel", "account.plan"} <= set(
        entry["dimensions"]
    )
    assert entry["clocks"] == ["sent_at"]


@pytest.mark.parametrize(
    "name, names, clock",
    [
        ("emails_sent", ["account.plan", "campaign.channel", "status", "user.country"], "sent_at"),
        (
            "delivery_rate",
            ["account.plan", "campaign.channel", "status", "user.country"],
            "sent_at",
        ),
    ],
    ids=["a measure", "a metric"],
)
def test_the_text_of_the_catalog_shows_what_an_entry_can_be_grouped_by_and_dated_by(
    cli, run_cli, plain_pigeon, name, names, clock
):
    # "`render_text` of a `Catalog` prints both lists on every measure's and metric's entry, one
    # line each (`Group by: ...`, `Clocks: ...`)"; without `--json` the command prints that text.
    # Which names the lists hold is held in tests/unit/api/test_catalog.py
    done = run_cli("catalog", name, "--path", str(plain_pigeon))
    assert done.code == 0, done.stderr
    (group_by,) = [
        line for line in done.stdout.splitlines() if line.strip().startswith("Group by:")
    ]
    (clocks,) = [line for line in done.stdout.splitlines() if line.strip().startswith("Clocks:")]
    for dimension in names:
        assert dimension in group_by, dimension
    assert clock in clocks


def test_values_lists_an_attributes_values_from_the_warehouse(cli, run_cli, connected_pigeon):
    done = run_cli("values", "account.plan", "--path", str(connected_pigeon), "--json")
    assert done.code == 0, done.stderr
    assert (
        done.json["name"],
        done.json["count_of"],
        done.json["refusal"],
        done.json["warehouse_error"],
    ) == ("account.plan", "account", None, None)
    assert done.json["values"]


def test_values_with_no_connection_found_carries_the_warehouse_error_and_exits_2(
    cli, run_cli, plain_pigeon
):
    done = run_cli("values", "account.plan", "--path", str(plain_pigeon), "--json")
    assert done.code == 2
    assert done.json["warehouse_error"]["kind"] == "warehouse_error"
    assert done.json["values"] == []


# ---------------------------------------------------------------- check
def test_check_static_runs_no_live_check_and_exits_0(cli, run_cli, plain_pigeon):
    done = run_cli("check", "--static", "--path", str(plain_pigeon), "--json")
    assert done.code == 0, done.stderr
    assert (done.json["live"]["ran"], done.json["live"]["reason"]) == (False, "static")


def test_check_with_no_connection_found_says_so_and_exits_0(cli, run_cli, plain_pigeon):
    done = run_cli("check", "--path", str(plain_pigeon), "--json")
    assert done.code == 0, done.stderr
    assert (done.json["live"]["ran"], done.json["live"]["reason"]) == (False, "no_connection")


def test_check_on_pigeon_with_its_warehouse_finds_no_failing_claim(cli, run_cli, connected_pigeon):
    done = run_cli("check", "--path", str(connected_pigeon), "--json")
    assert done.code == 0, done.stderr
    live = done.json["live"]
    assert (live["ran"], live["reason"], live["warehouse_error"]) == (True, None, None)
    assert live["items"]
    assert {i["check"] for i in live["items"]} <= CHECKS
    assert "fail" not in [i["status"] for i in live["items"]]
    assert done.json["summary"]["fail"] == 0
    assert "suggestions" not in live


def test_check_suggest_links_reports_an_advisory_inventory(run_cli, connected_pigeon):
    done = run_cli("check", "--path", str(connected_pigeon), "--suggest-links", "2", "--json")
    suggestions = done.json["live"]["suggestions"]
    assert done.code == 0 and suggestions["advisory"]
    assert 0 < suggestions["examined"] <= suggestions["limit"] == 2


# ---------------------------------------------------------------- export-contract
def test_export_contract_prints_the_v1_contract_with_no_data_type_when_no_connection_is_found(
    cli, run_cli, plain_pigeon
):
    done = run_cli("export-contract", "--path", str(plain_pigeon))
    assert done.code == 0, done.stderr
    assert done.json["contract_format_version"] == 1
    assert done.json["semantic"]["packages"][0]["package_id"] == "pigeon"
    assert '"data_type"' not in done.stdout


def test_export_contract_format_validation_is_the_default_contract(cli, run_cli, plain_pigeon):
    default = run_cli("export-contract", "--path", str(plain_pigeon))
    validation = run_cli("export-contract", "--format", "validation", "--path", str(plain_pigeon))
    assert validation.code == 0, validation.stderr
    assert validation.json == default.json


def test_export_contract_format_metrics_prints_the_metric_document_of_version_2(
    cli, run_cli, plain_pigeon
):
    done = run_cli("export-contract", "--format", "metrics", "--path", str(plain_pigeon))
    assert done.code == 0, done.stderr
    assert done.json["metric_format_version"] == 2
    assert done.json["package"]["id"] == "pigeon"
    names = [row["name"] for row in done.json["metrics"]]
    assert names == sorted(names) and {"emails_sent", "delivery_rate"} <= set(names)


# ---------------------------------------------------------------- the warehouse is only read
def test_the_warehouse_rows_are_unchanged_by_the_commands(
    cli, run_cli, connected_pigeon, pigeon_db
):
    run_cli("check", "--path", str(connected_pigeon), "--json")
    now = {
        t: pigeon_db.con.execute(f"select count(*) from {t}").fetchone()[0]
        for t in pigeon_db.counts
    }
    assert now == pigeon_db.counts


def test_check_against_reads_explicit_calls_offline(run_cli, connected_pigeon, tmp_path):
    call = tmp_path / "call.json"
    call.write_text(json.dumps(CALL_61))
    path = str(connected_pigeon)
    done = run_cli("check", "--path", path, "--against", path, "--call", f"@{call}", "--json")
    assert done.code == 0 and done.json["live"]["reason"] == "static"
    assert done.json["compare"]["changes"] == [] and done.json["compare"]["data"] is None
