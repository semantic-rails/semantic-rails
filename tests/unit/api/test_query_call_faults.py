"""The public API: `query` never raises for a call, and every fault is an `errors[]` entry.

Rules held, on Pigeon with no connection (a refusal decided before SQL is built needs none):
- A call with several faults gets one entry per fault. A lone `from` or `to` beside a key `time`
  does not have, or beside an end that is not text, is that one fault and no pairing fault.
- A `for` entry whose `where` is written after the number, the old spelling, is `invalid_request` at
  `for[i]`, and its fix shows the entry rewritten with the `where` inside brackets with the measure;
  the entry the fix shows answers when it is sent; and the `for` form a refusal offers for `any()`
  in `where` is in the new spelling. Brackets round a measure with no `where` are refused the same
  way, and the fix shows the entry without them.
- The columns the fix of a `having` entry names are those a `having` entry can compare: sent in
  one, each answers. The period's column and one made by `any()` are not among them.
- A call with no metric (no `metrics` key, or an empty list) is `not_available`, `unsupported`,
  `subject` "metrics", two `instead` entries each with `send` null, and `errors` empty, even when
  other keys would be refused: it is checked before the `Call` model runs. But a call with no metric
  that carries a top-level key the call does not have is `invalid_request` at that key, with its
  fix: the unknown keys are looked at first.
- `invalid_request` wins over every `not_available` reason.
- The arguments beside the call: a `timeout_s` not above zero is refused at `timeout_s`; a
  `query_tag` longer than 200 characters or holding a character outside ASCII letters, digits,
  space and `_ - . : = , /` is refused at `query_tag`; a malformed `connection` is refused at
  `connection.<key>`, and no value of the argument appears anywhere in the reply.
- Nothing about the call makes `query` raise (the call's half of the translator test): every
  malformed call below returns a `QueryResult`."""

from __future__ import annotations

import json
import re
import time

import pytest

from semantic_rails import CallerView, QueryResult, query

SENTINEL = "sentinel-value-7c1e93"
PYDANTIC_WORDING = (
    "Input should",
    "Extra inputs are not permitted",
    "Field required",
    "validation error",
    "pydantic",
    "errors.pydantic.dev",
    "[type=",
)
WINDOW = {"from": "2026-01", "to": "2026-03"}
OK_DRY = {
    "metrics": ["emails_sent"],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    "dry_run": True,
}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _invalid(result: QueryResult) -> list[str]:
    assert isinstance(result, QueryResult)
    assert result.verdict == "invalid_request"
    assert result.reason is None
    assert result.rows is None and result.sql is None
    for err in result.errors:
        assert err.at and err.problem and err.fix
    out = result.model_dump(mode="json")
    for text in _strings(out):
        for word in PYDANTIC_WORDING:
            assert word not in text, (word, text)
    return [e.at for e in result.errors]


# ---------------------------------------------------------------- Row by row
FAULTS = [
    ("empty_projection", {"metrics": ["emails_sent"], "show": []}, "show"),
    ("duplicate_projection", {"metrics": ["emails_sent"], "show": ["emails_sent"] * 2}, "show"),
    ("unknown_projection", {"metrics": ["emails_sent"], "show": ["sms_sent"]}, "show[0]"),
    ("inline_projection", {"metrics": ["emails_sent"], "show": ["emails_sent + 1"]}, "show[0]"),
    # (id, call, the at the table names)
    (
        "unknown_key_group_by",
        {"metrics": ["emails_sent"], "group_by": ["account.plan"]},
        "group_by",
    ),
    ("unknown_key_select", {"metrics": ["emails_sent"], "select": ["emails_sent"]}, "select"),
    (
        "unknown_key_routes",
        {"metrics": ["emails_sent"], "routes": ["email_sends -> account: through user"]},
        "routes",
    ),
    ("unknown_key_totals", {"metrics": ["emails_sent"], "totals": True}, "totals"),
    (
        "connection_inside_the_call",
        {"metrics": ["emails_sent"], "connection": {"path": "x.duckdb"}},
        "connection",
    ),
    (
        "caller_view_inside_the_call",
        {"metrics": ["emails_sent"], "caller_view": {"sees_sql": False}},
        "caller_view",
    ),
    ("timeout_inside_the_call", {"metrics": ["emails_sent"], "timeout_s": 5}, "timeout_s"),
    ("query_tag_inside_the_call", {"metrics": ["emails_sent"], "query_tag": "x"}, "query_tag"),
    (
        "python_spelling_for_",
        {"metrics": ["emails_sent"], "for_": ["account with sms_sent > 1"]},
        "for_",
    ),
    (
        "time_through",
        {
            "metrics": ["emails_sent"],
            "time": {"from": "2026-01", "through": "2026-06", "grain": "month"},
        },
        "time.through",
    ),
    (
        "time_start",
        {"metrics": ["emails_sent"], "time": {"start": "2026-01", "to": "2026-06"}},
        "time.start",
    ),
    (
        "time_end",
        {"metrics": ["emails_sent"], "time": {"from": "2026-01", "end": "2026-06"}},
        "time.end",
    ),
    (
        "relative_period",
        {"metrics": ["emails_sent"], "time": {"from": "last 3 months", "to": "2026-06"}},
        "time.from",
    ),
    (
        "unreadable_period",
        {"metrics": ["emails_sent"], "time": {"from": "2026-13", "to": "2026-14"}},
        "time.from",
    ),
    (
        "now_not_iso",
        {"metrics": ["emails_sent"], "time": {**WINDOW, "now": "next tuesday"}},
        "time.now",
    ),
    (
        "fill_outside_its_list",
        {"metrics": ["emails_sent"], "time": {**WINDOW, "grain": "month", "fill": "yes"}},
        "time.fill",
    ),
    (
        "fill_false",
        {"metrics": ["emails_sent"], "time": {**WINDOW, "grain": "month", "fill": False}},
        "time.fill",
    ),
    (
        "fill_without_grain",
        {"metrics": ["emails_sent"], "time": {**WINDOW, "fill": "zero"}},
        "time.fill",
    ),
    (
        "unknown_grain",
        {"metrics": ["emails_sent"], "time": {**WINDOW, "grain": "fortnight"}},
        "time.grain",
    ),
    ("bare_string_where", {"metrics": ["emails_sent"], "where": "status = 'delivered'"}, "where"),
    ("bare_string_metrics", {"metrics": "emails_sent"}, "metrics"),
    ("negative_offset", {"metrics": ["emails_sent"], "offset": -1}, "offset"),
    ("limit_below_one", {"metrics": ["emails_sent"], "limit": 0}, "limit"),
    ("limit_as_text", {"metrics": ["emails_sent"], "limit": "50"}, "limit"),
    ("dry_run_as_text", {"metrics": ["emails_sent"], "dry_run": "yes"}, "dry_run"),
    (
        "clock_no_table_lists",
        {"metrics": ["emails_sent"], "time": {**WINDOW, "clock": "paid_at"}},
        "time.clock",
    ),
    (
        "order_names_no_column",
        {"metrics": ["emails_sent"], "by": ["account.plan"], "order": ["nope desc"]},
        "order[0]",
    ),
    (
        "having_names_no_column",
        {"metrics": ["emails_sent"], "by": ["account.plan"], "having": ["nope > 1"]},
        "having[0]",
    ),
    ("formula_with_no_name", {"metrics": ["emails_sent / sending_accounts"]}, "metrics[0]"),
    (
        "composition_named_like_a_definition",
        {"metrics": ["emails_sent", {"delivery_rate": "emails_delivered / emails_sent"}]},
        "metrics[1]",
    ),
    ("model_name_in_by", {"metrics": ["emails_sent"], "by": ["campaigns.channel"]}, "by[0]"),
    (
        "model_name_in_where",
        {"metrics": ["emails_sent"], "where": ["email_sends.status = 'delivered'"]},
        "where[0]",
    ),
    ("any_in_where", {"metrics": ["accounts"], "where": ["any(user).country = 'US'"]}, "where[0]"),
    ("measure_in_where", {"metrics": ["emails_sent"], "where": ["sms_sent > 1"]}, "where[0]"),
    (
        "like_in_a_condition",
        {"metrics": ["emails_sent"], "where": ["campaign.campaign_name like 'test%'"]},
        "where[0]",
    ),
    ("unknown_function", {"metrics": [{"x": "frobnicate(emails_sent)"}]}, "metrics[0]"),
    # "Each must fit a signed 64-bit integer: a larger one is invalid_request at its key"
    ("limit_beyond_64_bits", {"metrics": ["emails_sent"], "limit": 2**63}, "limit"),
    ("offset_beyond_64_bits", {"metrics": ["emails_sent"], "offset": 2**63}, "offset"),
]


@pytest.mark.parametrize("call, at", [(c, a) for _, c, a in FAULTS], ids=[i for i, _, _ in FAULTS])
def test_each_call_fault_is_invalid_request_at_the_place_the_reference_names(pkg, call, at):
    assert at in _invalid(query(pkg, call))


@pytest.mark.parametrize(
    "time", [{"from": "2026-01"}, {"to": "2026-06"}], ids=["from_alone", "to_alone"]
)
def test_one_end_of_the_window_alone_is_invalid_request_at_time(pkg, time):
    ats = _invalid(query(pkg, {"metrics": ["emails_sent"], "time": time}))
    assert set(ats) & {"time.from", "time.to"}


# "A lone from or to is the fault from_and_to_together only when nothing else explains it. When time
# holds a key the call does not have (such as the old through), or an end that is not text, that one
# fault is reported at its own place and the pairing fault is not added."
@pytest.mark.parametrize(
    "time, at",
    [
        ({"from": "2026-01", "through": "2026-06", "grain": "month"}, "time.through"),
        ({"start": "2026-01", "to": "2026-06"}, "time.start"),
        ({"from": "2026-01", "end": "2026-06"}, "time.end"),
        ({"from": 202601, "to": "2026-06"}, "time.from"),
        ({"from": "2026-01", "to": 202606}, "time.to"),
    ],
    ids=[
        "the_old_through",
        "start_for_from",
        "end_for_to",
        "a_from_that_is_not_text",
        "a_to_that_is_not_text",
    ],
)
def test_a_lone_end_that_another_fault_explains_is_that_one_fault_only(pkg, time, at):
    assert _invalid(query(pkg, {"metrics": ["emails_sent"], "time": time})) == [at]


# ---------------------------------------------------------------- A where in a for entry
# "In a `for` entry, a `where` on the measure is written inside brackets with the measure ... The old spelling,
# `... <number> where <condition>`, is refused wherever a `for` entry is read (a call, a metric's `for:`), as
# `invalid_request` in a call ..., and the fix shows the entry rewritten in the new form."
OLD_FOR_ENTRIES = [
    (
        "account with users > 0 where country = 'US'",
        "account with (users where country = 'US') > 0",
    ),
    (
        "account with users > 0 where country = 'US' and role = 'admin'",
        "account with (users where country = 'US' and role = 'admin') > 0",
    ),
    (
        "account with users = 0 where country = 'US' over all time",
        "account with (users where country = 'US') = 0 over all time",
    ),
]
# a comparison and a number, then `where`: the old spelling, wherever it stands in a text
OLD_FOR_SPELLING = re.compile(r"\bwith\s+\w+\s*(?:>=|<=|!=|=|>|<)\s*[\d.]+\s+where\b")


def _squeezed(text: str) -> str:
    return "".join(text.split())


@pytest.mark.parametrize("old, new", OLD_FOR_ENTRIES, ids=[old for old, _ in OLD_FOR_ENTRIES])
def test_a_for_entry_in_the_old_spelling_is_invalid_request_whose_fix_shows_it_rewritten(
    pkg, old, new
):
    result = query(pkg, {"metrics": ["accounts"], "for": [old]})
    assert _invalid(result) == ["for[0]"]
    assert _squeezed(new) in _squeezed(result.errors[0].fix)
    assert not OLD_FOR_SPELLING.search(result.errors[0].fix)


def test_the_old_spelling_is_found_in_the_entry_that_has_it_and_no_other(pkg):
    result = query(
        pkg, {"metrics": ["accounts"], "for": ["account with sms_sent > 1", OLD_FOR_ENTRIES[0][0]]}
    )
    assert _invalid(result) == ["for[1]"]


@pytest.mark.parametrize("old, new", OLD_FOR_ENTRIES, ids=[old for old, _ in OLD_FOR_ENTRIES])
def test_the_entry_the_fix_shows_answers_when_it_is_sent(pkg, old, new):
    sent = query(pkg, {"metrics": ["accounts"], "for": [new]}, dry_run=True)
    assert (sent.verdict, sent.reason, sent.errors) == ("defined", None, [])
    assert [f.entry for f in sent.for_] == [new]


# "Brackets round a measure with no `where` in a `for` entry (`account with (users) > 0`) are
# refused as the old spelling is, with the fix showing the entry without brackets: one spelling for
# one meaning."
BRACKETS_WITH_NO_WHERE = [
    ("account with (users) > 0", "account with users > 0"),
    ("account with (users) = 0 over all time", "account with users = 0 over all time"),
    ("account with (sms_sent) > 1", "account with sms_sent > 1"),
]


@pytest.mark.parametrize(
    "bracketed, plain", BRACKETS_WITH_NO_WHERE, ids=[b for b, _ in BRACKETS_WITH_NO_WHERE]
)
def test_brackets_round_a_measure_with_no_where_are_invalid_request_whose_fix_shows_the_entry_without_them(
    pkg, bracketed, plain
):
    result = query(pkg, {"metrics": ["accounts"], "for": [bracketed]})
    assert _invalid(result) == ["for[0]"]
    assert _squeezed(plain) in _squeezed(result.errors[0].fix)
    assert _squeezed(bracketed) not in _squeezed(result.errors[0].fix)


def test_the_brackets_are_found_in_the_entry_that_has_them_and_no_other(pkg):
    result = query(
        pkg,
        {
            "metrics": ["accounts"],
            "for": ["account with (users where country = 'US') > 0", "account with (users) > 0"],
        },
    )
    assert _invalid(result) == ["for[1]"]


@pytest.mark.parametrize(
    "bracketed, plain", BRACKETS_WITH_NO_WHERE, ids=[b for b, _ in BRACKETS_WITH_NO_WHERE]
)
def test_the_entry_without_brackets_answers_when_it_is_sent(pkg, bracketed, plain):
    # a fix never shows a form the engine would refuse; the reply echoes the entry as it was written
    sent = query(pkg, {"metrics": ["accounts"], "for": [plain]}, dry_run=True)
    assert (sent.verdict, sent.reason, sent.errors) == ("defined", None, [])
    assert [f.entry for f in sent.for_] == [plain]


def test_the_for_form_offered_for_any_in_where_has_its_where_inside_the_brackets(pkg):
    result = query(pkg, {"metrics": ["accounts"], "where": ["any(user).country = 'US'"]})
    assert _invalid(result) == ["where[0]"]
    fix = result.errors[0].fix
    assert not OLD_FOR_SPELLING.search(fix)
    assert re.search(r"\bwith\s*\(\s*users\s+where\b", fix)


@pytest.mark.parametrize("entry", ["nope > 1", "avg(emails_sent) > 1", "any(user).country = 'US'"])
@pytest.mark.parametrize(
    "by, compared",
    [
        (["account.any(user).country"], []),
        (["account.any(user).country", "account.plan"], ["account.plan"]),
    ],
)
def test_every_column_a_having_fix_names_can_be_compared(pkg, entry, by, compared):
    call = {"metrics": ["emails_sent"], "by": by, "time": {"grain": "month"}}
    result = query(pkg, {**call, "having": [entry]}, dry_run=True)
    assert _invalid(result) == ["having[0]"]
    lead, _, named = result.errors[0].fix.partition(": ")
    assert (lead, named.split(", ")) == (
        "compare a result column by name",
        [*compared, "emails_sent"],
    )
    for column in named.split(", "):
        sent = query(pkg, {**call, "having": [f"{column} is not null"]}, dry_run=True)
        assert (sent.verdict, sent.errors) == ("defined", [])


@pytest.mark.parametrize("by", ["account.any(user).country", "account.plan"])
def test_a_having_with_no_column_to_compare_asks_for_a_metric(pkg, by):
    """A listing has none, whatever it lists: with no metric, a condition belongs in `where`."""
    result = query(pkg, {"by": [by], "having": ["nope > 1"]}, dry_run=True)
    assert _invalid(result) == ["having[0]"]
    assert result.errors[0].fix == "name a metric in metrics, and compare it by name"
    # nor does the fix of an entry that does not parse offer the columns of the listing
    unread = query(pkg, {"by": [by], "having": ["avg(emails_sent) > 1"]}, dry_run=True)
    assert _invalid(unread) == ["having[0]"]
    assert not unread.errors[0].fix.startswith("compare a result column by name")


def test_to_before_from_is_invalid_request_at_time(pkg):
    ats = _invalid(
        query(pkg, {"metrics": ["emails_sent"], "time": {"from": "2026-06", "to": "2026-01"}})
    )
    assert set(ats) & {"time.from", "time.to"}


def test_several_faults_give_one_entry_each(pkg):
    call = {
        "metrics": ["emails_sent"],
        "group_by": ["account.plan"],
        "limit": 0,
        "time": {"from": "2026-01", "to": "2026-03", "through": "2026-06"},
    }
    assert sorted(_invalid(query(pkg, call))) == ["group_by", "limit", "time.through"]


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": [5]},
        {"metrics": [{"a": "emails_sent", "b": "sms_sent"}]},
        {"metrics": [None]},
        {"metrics": ["emails_sent"], "time": "2026"},
        {
            "metrics": ["emails_sent"],
            "time": {"from": "2026-01", "to": "2026-03", "grain": {"x": 1}},
        },
        {"metrics": ["emails_sent"], "limit": True},
        {"metrics": ["emails_sent"], "limit": 1.0},
        {"metrics": ["emails_sent"], "by": [["account.plan"]]},
        {"metrics": ["emails_sent"], "order": [{"emails_sent": "desc"}]},
        {"metrics": ["emails_sent"], "dry_run": None},
    ],
    ids=[
        "number_in_metrics",
        "two_key_composition",
        "null_in_metrics",
        "time_as_text",
        "grain_as_object",
        "limit_as_bool",
        "limit_as_float",
        "nested_list_in_by",
        "object_in_order",
        "dry_run_null",
    ],
)
def test_no_call_structure_makes_query_raise(pkg, call):
    ats = _invalid(query(pkg, call))
    assert ats


def test_query_accepts_any_read_only_mapping_as_the_call(pkg):
    import types

    result = query(pkg, types.MappingProxyType({"metrics": ["emails_sent"], "group_by": ["x"]}))
    assert "group_by" in _invalid(result)


# ---------------------------------------------------------------- a call with no metric
NO_METRIC = [
    ("no_metrics_key", {}),
    ("empty_metrics", {"metrics": []}),
    ("entity_listing", {"by": ["account"]}),
    ("empty_metrics_and_bad_limit", {"metrics": [], "limit": 0, "time": {"through": "2026-06"}}),
]
NO_METRIC_AND_UNKNOWN_KEY = [
    ("empty_metrics_and_unknown_key", {"metrics": [], "group_by": ["account"]}),
]


@pytest.mark.parametrize(
    "call", [c for _, c in NO_METRIC_AND_UNKNOWN_KEY], ids=[i for i, _ in NO_METRIC_AND_UNKNOWN_KEY]
)
def test_a_call_with_no_metric_that_carries_an_unknown_key_is_invalid_request_at_that_key(
    pkg, call
):
    # invalid_request, the unknown key named at its place with its fix, as when metrics is there;
    # `at` is the key, and the fix the nearest accepted key (`group_by` -> `by`)
    result = query(pkg, call)
    ats = _invalid(result)
    assert "group_by" in ats
    (fix,) = [e.fix for e in result.errors if e.at == "group_by"]
    assert re.search(r"\bby\b", fix.replace("group_by", "")), fix


# ---------------------------------------------------------------- which verdict wins
def test_invalid_request_wins_over_not_defined(pkg):
    result = query(pkg, {"metrics": ["hours_to_first_email"], "limit": 0})
    assert _invalid(result) == ["limit"]


def test_invalid_request_wins_over_no_route(pkg):
    result = query(pkg, {"metrics": ["accounts"], "by": ["user.country"], "offset": -1})
    assert _invalid(result) == ["offset"]


# ---------------------------------------------------------------- the arguments beside the call
@pytest.mark.parametrize("timeout_s", [0, 0.0, -1, -0.5])
def test_a_timeout_not_above_zero_is_invalid_request_at_timeout_s(pkg, timeout_s):
    assert _invalid(query(pkg, OK_DRY, timeout_s=timeout_s)) == ["timeout_s"]


def test_a_timeout_above_zero_is_accepted(pkg):
    assert query(pkg, OK_DRY, timeout_s=0.5).verdict == "defined"


@pytest.mark.parametrize(
    "tag",
    [
        "x" * 201,
        "café",
        "rapport-é",
        "a;b",
        "a*b",
        "line\nbreak",
        "tab\there",
        "quote'd",
        "/* x */",
        "a b",
    ],
    ids=[
        "201_chars",
        "non_ascii_letter",
        "non_ascii_inside",
        "semicolon",
        "star",
        "newline",
        "tab",
        "quote",
        "comment_markers",
        "non_breaking_space",
    ],
)
def test_a_query_tag_outside_the_allowed_characters_or_length_is_invalid_request_at_query_tag(
    pkg, tag
):
    assert _invalid(query(pkg, OK_DRY, query_tag=tag)) == ["query_tag"]


@pytest.mark.parametrize(
    "tag",
    ["x" * 200, "team:analytics/job=7, run-1.2_x", "A Z 0 9 _ - . : = , /"],
    ids=["200_chars", "every_allowed_mark", "spaces_and_marks"],
)
def test_a_query_tag_inside_the_rule_is_accepted(pkg, tag):
    assert query(pkg, OK_DRY, query_tag=tag).verdict == "defined"


@pytest.mark.parametrize(
    "connection, at",
    [
        ({"no_such_key": SENTINEL}, "connection.no_such_key"),
        ({"path": [SENTINEL]}, "connection.path"),
        ({"path": {"nested": SENTINEL}}, "connection.path"),
        ({"schema": SENTINEL}, "connection.schema"),
        ({"statement_timeout_seconds": SENTINEL}, "connection.statement_timeout_seconds"),
    ],
    ids=[
        "unknown_key",
        "list_value",
        "map_value",
        "schema_is_not_a_connection_key",
        "statement_timeout_is_not_a_connection_key",
    ],
)
def test_a_malformed_connection_is_invalid_request_at_its_key_and_never_echoed(pkg, connection, at):
    result = query(pkg, OK_DRY, connection=connection)
    assert at in _invalid(result)
    assert SENTINEL not in json.dumps(result.model_dump(mode="json"))


def test_a_malformed_connection_is_refused_even_on_a_call_that_would_answer_without_a_run(pkg):
    result = query(
        pkg, {"metrics": ["accounts"], "by": ["user.country"]}, connection={"no_such_key": SENTINEL}
    )
    assert "connection.no_such_key" in _invalid(result)


def test_faults_of_the_call_and_of_the_arguments_are_listed_together(pkg):
    result = query(
        pkg, {"metrics": ["emails_sent"], "group_by": ["x"]}, timeout_s=0, query_tag="a;b"
    )
    assert sorted(_invalid(result)) == ["group_by", "query_tag", "timeout_s"]


# ----------------------------------------------------------------
class _Recorder:
    """A fake executor that records what it is sent and answers with no rows."""

    def __init__(self):
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return []


@pytest.mark.parametrize("key", ["limit", "offset"])
def test_a_limit_or_offset_beyond_64_bits_never_reaches_the_warehouse(pkg, key):
    recorder = _Recorder()
    result = query(
        pkg, {"metrics": ["emails_sent"], "by": ["account.plan"], key: 2**63}, connection=recorder
    )
    assert key in _invalid(result)
    assert recorder.calls == []


@pytest.mark.parametrize("key", ["limit", "offset"])
def test_a_limit_or_offset_of_the_largest_64_bit_integer_is_accepted(pkg, key):
    result = query(pkg, {**OK_DRY, key: 2**63 - 1})
    assert result.verdict == "defined", [e.at for e in result.errors]


# ----------------------------------------------------------------
def test_a_port_of_the_wrong_type_is_invalid_request_at_connection_port_before_any_driver_is_called(
    pkg_on_postgres,
):
    # A map whole but for the port, so no other fault of the map can stand in for it
    result = query(
        pkg_on_postgres,
        OK_DRY,
        connection={
            "host": "db.internal",
            "port": SENTINEL,
            "database": "pigeon",
            "user": "reader",
        },
    )
    assert "connection.port" in _invalid(result)
    assert SENTINEL not in json.dumps(result.model_dump(mode="json"))


def test_a_clickhouse_map_with_no_host_is_refused_as_the_postgresql_one_is(
    pkg_on_postgres, pkg_on_clickhouse
):
    call = {"metrics": ["emails_sent"], "by": ["account.plan"]}
    connection = {"database": "pigeon"}
    pg, ch = (
        query(pkg_on_postgres, call, connection=connection),
        query(pkg_on_clickhouse, call, connection=connection),
    )
    # The unit guard fails the test if either call opens a socket: "it never dials localhost by
    # default"
    assert ch.verdict not in ("defined", "composed") and ch.rows is None
    assert (ch.verdict, ch.reason, sorted(e.at for e in ch.errors)) == (
        pg.verdict,
        pg.reason,
        sorted(e.at for e in pg.errors),
    )


@pytest.mark.parametrize("key, value", [("timeout_s", 5), ("query_tag", "x")])
def test_the_fix_for_a_runner_argument_inside_the_call_does_not_say_to_pass_it_to_query(
    pkg, key, value
):
    result = query(pkg, {"metrics": ["emails_sent"], key: value})
    assert key in _invalid(result)
    (fix,) = [e.fix for e in result.errors if e.at == key]
    assert "query(" not in fix


# ----------------------------------------------------------------
# "When a PostgreSQL map's host is a socket folder (it starts with `/`) and the map names no `user` and no
# `user_env`, the engine connects as the operating-system account it runs as". So such a map is no fault of the
# argument: a dry run with it is answered, and nothing is said at `connection.user` (a dry run opens nothing).
def test_a_postgresql_map_whose_host_is_a_socket_folder_needs_no_user(pkg_on_postgres):
    result = query(
        pkg_on_postgres, OK_DRY, connection={"host": "/var/run/postgresql", "database": "pigeon"}
    )
    assert result.verdict == "defined", [(e.at, e.problem) for e in result.errors]
    assert not [e.at for e in result.errors if e.at.startswith("connection")]


# Reading a call takes time in step with the length of its texts.
LONG = 60_000
LONG_TEXTS = {
    "letters with no closing quote": {"where": [f"account.plan = '{'a' * LONG}"]},
    "letters before a word out of place": {"metrics": [{"m": f"{'a' * LONG} !"}]},
    "a dotted name in by": {"by": ["a." * (LONG // 2) + "a"]},
    "a dotted name in where": {"where": ["a." * (LONG // 2) + "a = 1"]},
    "a name that goes round in circles": {"by": ["account.owner." * (LONG // 14) + "country"]},
    "a condition of many parts": {"where": [" and ".join(["nope = 1"] * (LONG // 13))]},
    "a dotted name in a formula": {"metrics": [{"m": f"count_distinct({'a.' * (LONG // 2)}a)"}]},
}


@pytest.mark.parametrize("part", LONG_TEXTS.values(), ids=LONG_TEXTS)
def test_a_long_text_is_refused_in_time_in_step_with_its_length(pkg, part):
    started = time.process_time()
    result = query(pkg, {"metrics": ["emails_sent"], **part}, dry_run=True)
    assert time.process_time() - started < 4
    assert result.verdict in ("invalid_request", "not_available")


def test_many_faults_under_a_view_that_hides_names_are_read_in_time(pkg):
    view = CallerView(hidden_names=frozenset({"account.plan"}))
    call = {"metrics": ["emails_sent"], "by": ["nope"] * (LONG // 6)}
    started = time.process_time()
    result = query(pkg, call, caller_view=view, dry_run=True)
    assert time.process_time() - started < 4
    assert result.verdict == "invalid_request"


def test_a_fix_offers_no_hidden_name_the_call_did_not_write(pkg):
    """The fix for a measure in `where` shows an example with `sms_sent`."""
    call = {"metrics": ["emails_sent"], "where": ["users = 1"]}
    assert "sms_sent" in query(pkg, call, dry_run=True).errors[0].fix
    view = CallerView(hidden_names=frozenset({"sms_sent"}))
    hidden = query(pkg, call, caller_view=view, dry_run=True)
    assert "sms_sent" not in hidden.model_dump_json()
    written = {**call, "where": ["users = 1", "sms_sent = 1"]}
    errors = query(pkg, written, caller_view=view, dry_run=True).errors
    assert "sms_sent" in errors[0].fix
