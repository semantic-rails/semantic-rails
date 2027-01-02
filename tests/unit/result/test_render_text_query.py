""" "The verdict leads", "Sections follow the fields", "Table names", "Every row of the page", '"About
all rows"'. It asserts the structured things the text must hold (a verdict word, a section's
presence and order, a value as printed, a name sent back), never a sentence's wording.

- row 1: the verdict in capitals leads, on every verdict, a dry run and a timeout included.
- row 2: computed and the window's days for defined and composed.
- row 1: a dry run says so on the verdict line; a timeout has its own verdict line.
- row 3: a stated moment on the measure's line (attributes that change over time) and a snapshot's
  closing days on one line, on a run and on a dry run (snapshots and closing days).
- row 4: a for entry's passing and of counts.
- row 5: every row of the page; integers with thousands separators; a decimal as held; a time
  column as the period literal of its grain (month, quarter, year, week); each total.
- row 6: the empty-periods line whenever a grain was asked, 0 counts included (in the verbose text;
  the default text prints it only when a count is above 0).
- row 7: an unmatched count above 0 is printed (unknown and blank values); a blank group's cell
  prints as `(blank)`.
- rows 8 to 11: the ways, the composed expressions, each option's and reading's send, each closest
  definition, each error's place, the warehouse's own text, to_set_one.
- row 12 is gone: no text has a "Caveat on" section.
- row 13: definitions with the package and revision, unless invalid_request.
- rows 14 to 16: "Read from the warehouse:", "SQL:" and "Next page:" exactly when tables_read,
  sql and next_offset are not null, in that order; the next page names the offset to send.
- the table-name rule: with the six table-naming fields null, no table name is in the text;
  physical_lineage is never printed, and sql_also only when the SQL is asked for."""

from __future__ import annotations

import re

import pytest

from semantic_rails import render_text
from semantic_rails.result import QueryResult

ALL = [
    "6.1 defined",
    "6.2 composed",
    "6.3 more_than_one_meaning",
    "6.4 not_available no_route",
    "6.5 invalid_request",
    "6.6 failed",
    "6.6 failed timeout",
    "6.7 dry run",
    "6.1 withheld",
    "6.3 withheld",
    "6.6 withheld",
    "6.8 paging",
    "6.8 snapshot",
    "6.8 snapshot dry run",
    "2.6 moment",
    "2.7 for entry",
    "6.4 not_defined",
    "not_permitted",
    "orphans",
    "6.7 withheld dry run",
    "6.8 empty periods left out",
    "6.8 empty periods filled",
]

VERDICT_WORDS = {
    "defined": "DEFINED",
    "composed": "COMPOSED",
    "more_than_one_meaning": "MORE THAN ONE MEANING",
    "not_available": "NOT AVAILABLE",
    "invalid_request": "INVALID REQUEST",
    "failed": "FAILED",
}

ROWS, ABOUT, CHOICE, DEFINITIONS, READ, SQL_, NEXT = (
    "Rows:",
    "About all",
    "To make it the package's choice",
    "Definitions used",
    "Read from the warehouse:",
    "SQL:",
    "Next page:",
)
ORDER = [ROWS, ABOUT, CHOICE, DEFINITIONS, READ, SQL_, NEXT]


def text_of(j: dict) -> str:
    return render_text(QueryResult.model_validate(j), verbose=True)


def standalone(number: str, text: str) -> bool:
    """The number printed on its own, not inside a longer number."""
    return re.search(rf"(?<![\d,.]){re.escape(number)}(?![\d,]|\.\d)", text) is not None


def period_literal(first_day: str, grain: str) -> str:
    y, m = first_day[:4], int(first_day[5:7])
    return {
        "month": first_day[:7],
        "quarter": f"{y}-Q{(m - 1) // 3 + 1}",
        "year": y,
        "week": first_day,
        "day": first_day,
    }[grain]


def printed_cells(r: QueryResult, row: list) -> list[str]:
    out = []
    for col, cell in zip(r.columns, row, strict=False):
        if cell is None:
            continue
        if col.kind == "time":
            out.append(period_literal(cell, col.grain))
        elif isinstance(cell, bool):
            out.append(str(cell))
        elif isinstance(cell, int):
            out.append(f"{cell:,}")
        else:
            out.append(str(cell))  # a decimal string or a float, as held
    return out


# ---------------------------------------------------------------- row 1: the verdict leads
@pytest.mark.parametrize("name", ALL)
def test_the_text_opens_with_the_verdict_in_capitals(query_reply, name):
    j = query_reply(name)
    assert text_of(j).startswith(VERDICT_WORDS[j["verdict"]])


@pytest.mark.parametrize("name", ["6.5 invalid_request", "6.4 not_available no_route"])
def test_a_refusal_says_nothing_was_run_only_when_nothing_was_sent(query_reply, name):
    j = query_reply(name)
    first = text_of(j).splitlines()[0]
    assert j["statement_sent"] is False and "nothing was run" in first
    sent = text_of({**j, "statement_sent": True}).splitlines()
    assert sent[0].startswith(VERDICT_WORDS[j["verdict"]])
    assert "nothing was run" not in sent[0] and "sent to the warehouse" in sent[0]
    assert sent[1:] == text_of(j).splitlines()[1:]
    # a reply written before the key existed reads as it did
    before = {key: value for key, value in j.items() if key != "statement_sent"}
    assert text_of(before).splitlines()[0] == first


@pytest.mark.parametrize("name", ALL)
def test_a_dry_run_is_said_on_the_verdict_line_and_only_on_a_dry_run(query_reply, name):
    """Row 1: on a dry run, "(dry run: nothing was run)" follows the verdict word."""
    j = query_reply(name)
    first = text_of(j).splitlines()[0]
    assert ("dry run" in first) == j["dry_run"]


@pytest.mark.parametrize(
    ("reason", "why"),
    [
        ("warehouse_error", "the warehouse returned an error"),
        ("timeout", "the call ran past its time limit"),
        ("memory_limit_exceeded", "DuckDB ran out of memory"),
        ("connection_failed", "the connection closed after an earlier check failed"),
        ("out_of_time", "the time for checks ran out"),
    ],
)
def test_a_check_not_measured_is_said_between_the_rows_and_the_totals(ex, reason, why):
    j = ex.reply_6_1()
    j.update(unmatched=None, not_measured=[{"check": "unmatched", "reason": reason}])
    text = text_of(j)
    line = f"Not measured: unmatched rows ({why}). Rows may be missing from this answer."
    assert text.index("starter") < text.index(line) < text.index("may be added up")
    assert text.startswith("DEFINED")


def test_a_timeout_opens_with_another_verdict_line_than_a_warehouse_error(ex):
    """Row 1: kind timeout has its own FAILED line."""
    error = text_of(ex.reply_6_6("warehouse_error")).splitlines()[0]
    timeout = text_of(ex.reply_6_6("timeout")).splitlines()[0]
    assert error.startswith("FAILED") and timeout.startswith("FAILED")
    assert error != timeout


# ---------------------------------------------------------------- sections follow the fields
@pytest.mark.parametrize("name", ALL)
def test_the_sql_section_is_there_exactly_when_sql_is_not_null(query_reply, name):
    j = query_reply(name)
    assert (SQL_ in text_of(j)) == (j["sql"] is not None)


@pytest.mark.parametrize("name", ALL)
def test_the_read_from_the_warehouse_section_is_there_exactly_when_tables_read_is_not_null(
    query_reply, name
):
    j = query_reply(name)
    assert (READ in text_of(j)) == (j["tables_read"] is not None)


@pytest.mark.parametrize("name", ALL)
def test_the_next_page_section_is_there_exactly_when_next_offset_is_not_null(query_reply, name):
    j = query_reply(name)
    assert (NEXT in text_of(j)) == (j["next_offset"] is not None)


@pytest.mark.parametrize("name", ALL)
def test_the_rows_section_is_there_exactly_when_rows_are(query_reply, name):
    j = query_reply(name)
    assert (ROWS in text_of(j)) == (j["rows"] is not None)


@pytest.mark.parametrize("name", ALL)
def test_definitions_are_printed_on_every_verdict_but_invalid_request(query_reply, name):
    j = query_reply(name)
    text = text_of(j)
    assert (DEFINITIONS in text) == (j["verdict"] != "invalid_request")


@pytest.mark.parametrize("name", ALL)
def test_the_sections_come_in_the_order_of_the_reference(query_reply, name):
    text = text_of(query_reply(name))
    positions = [text.index(s) for s in ORDER if s in text]
    assert positions == sorted(positions)
    assert all(p > 0 for p in positions)  # the verdict line is first


@pytest.mark.parametrize("name", ["6.1 defined", "6.2 composed", "6.8 paging"])
def test_the_text_states_the_package_and_the_revision(query_reply, name):
    j = query_reply(name)
    text = text_of(j)
    assert j["package"] in text and j["revision"] in text


# ---------------------------------------------------------------- row 2: what was computed
@pytest.mark.parametrize("name", ["6.1 defined", "6.2 composed", "6.7 dry run"])
def test_defined_and_composed_print_what_was_computed_and_the_window(query_reply, name):
    j = query_reply(name)
    text = text_of(j)
    assert j["computed"] in text
    assert j["time"]["first_day"] in text and j["time"]["last_day"] in text
    for m in j["time"]["measures"]:
        assert m["clock"] in text


@pytest.mark.parametrize(
    ("through", "future"),
    [
        ("2025-12-31", True),
        ("2026-01-01", False),
        ("2026-03-31", False),
        (None, False),
    ],
)
def test_future_total_note_uses_a_strict_start_boundary(query_reply, through, future):
    data = query_reply("6.1 defined")
    data["time"]["data_through"] = through
    data["time"]["partial_periods"] = [{"period": "2026-01-01", "why": "data_not_through"}]
    for measure in data["time"]["measures"]:
        measure["data_through"] = through
    assert ("window lies after" in render_text(QueryResult.model_validate(data))) is future


@pytest.mark.parametrize(
    ("named", "said"),
    [
        (["emails_sent"], "ends after the data's last day (2026-06-10) for emails_sent."),
        ([], "ends after the data's last day."),  # of each measure, and their days differ
    ],
)
def test_a_period_the_data_ends_in_is_named_with_its_day(query_reply, named, said):
    data = query_reply("6.2 composed")
    mark = {"period": "2026-06-01", "why": "data_not_through", "measures": named}
    data["time"]["partial_periods"] = [mark]
    for measure, day in zip(data["time"]["measures"], ("2026-06-10", "2026-06-20"), strict=True):
        measure["data_through"] = day
    text = render_text(QueryResult.model_validate(data))
    assert f"Window: 2026-01-01 to 2026-06-30. The month of 2026-06-01 {said}" in text


# ---------------------------------------------------------------- row 5: rows and numbers
@pytest.mark.parametrize("name", ["6.1 defined", "6.2 composed", "6.8 paging", "6.8 snapshot"])
def test_every_row_of_the_page_is_on_a_line_of_its_own(query_reply, name):
    r = QueryResult.model_validate(query_reply(name))
    lines = render_text(r, verbose=True).splitlines()
    for row in r.rows:
        cells = printed_cells(r, row)
        assert any(all(c in line for c in cells) for line in lines), cells


def test_integers_are_printed_with_thousands_separators(ex):
    text = text_of(ex.reply_6_1())
    for printed, bare in [("3,921", "3921"), ("19,729", "19729"), ("6,386", "6386")]:
        assert printed in text
        assert bare not in text


def test_a_decimal_held_as_a_string_is_printed_as_held(ex):
    text = text_of(ex.reply_snapshot())
    assert "136863.53" in text
    assert "136,863.53" not in text


def test_a_float_is_printed_unrounded(ex):
    text = text_of(ex.reply_6_2())
    for v in ["26.212885", "25.549724", "32.522472", "29.473684", "32.557185", "29.115274"]:
        assert v in text


def test_a_month_prints_as_its_period_literal_not_its_first_day(ex):
    lines = text_of(ex.reply_6_2()).splitlines()
    row_line = next(line for line in lines if "9,249" in line)
    assert "2026-02" in row_line
    assert "2026-02-01" not in row_line


@pytest.mark.parametrize("grain", ["quarter", "year"])
def test_a_quarter_and_a_year_print_as_their_period_literals(ex, grain):
    j, literal, printed = ex.reply_one_period(grain)
    lines = [line for line in text_of(j).splitlines() if standalone(printed, line)]
    # the literal on its own: "2026" for a year, never "2026-01" or "2026-01-01"
    on_its_own = re.compile(rf"(?<![\w-]){re.escape(literal)}(?![\w-])")
    assert any(on_its_own.search(line) for line in lines)
    assert not any("2026-01" in line for line in lines if on_its_own.search(line))


def test_a_week_prints_as_its_first_day_in_full(ex):
    lines = text_of(ex.reply_snapshot()).splitlines()
    assert any("2026-01-05" in line and "136863.53" in line for line in lines)


@pytest.mark.parametrize(
    "name, totals", [("6.1 defined", ["30,185"]), ("6.2 composed", ["62,030", "490", "126.591837"])]
)
def test_each_value_columns_total_is_printed(query_reply, name, totals):
    text = text_of(query_reply(name))
    for t in totals:
        assert standalone(t, text)


def test_the_true_total_beside_an_overlapping_column_is_printed(ex):
    """'Accounts may be added up across account.any(user).country: no. 600 in all.'"""
    j = ex.reply_6_1()
    j["columns"][0]["name"] = "account.any(user).country"
    j["columns"][1].update(
        {
            "name": "accounts",
            "definition": "accounts",
            "clock": None,
            "may_be_added_up": {"across_groups": False, "across_periods": None},
            "total": 600,
            "marks": ["overlapping_groups"],
        }
    )
    j["rows"] = [["US", 206], ["GB", 94], ["CA", 91]]
    j.update(
        {
            "rows_total": 12,
            "limit": 3,
            "next_offset": 3,
            "column_summaries": None,
            "order": ["account.any(user).country asc"],
        }
    )
    text = text_of(j)
    assert standalone("600", text)
    assert "account.any(user).country" in text


# ---------------------------------------------------------------- row 5a: about all rows
@pytest.mark.parametrize("name", ALL)
def test_about_all_rows_is_printed_exactly_when_the_page_does_not_hold_every_row(query_reply, name):
    j = query_reply(name)
    holds_all = j["rows"] is None or j["rows_total"] is None or j["rows_total"] <= len(j["rows"])
    expected = j["column_summaries"] is not None and not holds_all
    assert (ABOUT in text_of(j)) == expected


def in_a_summary(number: str, text: str) -> bool:
    """The number printed on its own in a line of row 5a, whose form puts a comma after a number
    (`1 to 1,383, median 57.5`): a comma follows a number as punctuation when no digit follows the comma."""
    return re.search(rf"(?<![\d,.]){re.escape(number)}(?!\d|,\d|\.\d)", text) is not None


def test_about_all_rows_prints_each_summary_in_the_form_row_5a_draws(ex):
    text = text_of(ex.reply_paging())
    about = text[text.index(ABOUT) :]
    for v in ["598", "1,383", "57.5"]:  # the max of the key; the max and the median of the value
        assert in_a_summary(v, about)


# ---------------------------------------------------------------- row 6: empty periods
def test_the_empty_periods_line_is_printed_with_a_grain_even_when_its_counts_are_0(ex):
    # The default text leaves the line out when both counts are 0 (test_render_text_default.py)
    j = ex.reply_6_2()
    assert j["time"]["empty_periods"]["omitted"] == 0
    assert '"fill": "zero"' in text_of(j)


def test_no_empty_periods_line_without_a_grain(ex):
    assert '"fill": "zero"' not in text_of(ex.reply_6_1())


# ---------------------------------------------------------------- row 3: moments and closing days
def test_a_stated_moment_is_printed_on_a_line_naming_the_measure_what_it_reads_and_the_clock(ex):
    """Row 3: 'emails_sent: account.plan read as of each row's sent_at.' (attributes that change
    over time: the moment is always stated)."""
    j = ex.reply_moments()
    m = j["time"]["measures"][0]
    moment = m["moments"][0]
    lines = text_of(j).splitlines()
    assert any(
        m["measure"] in line and moment["reads"] in line and moment["clock"] in line
        for line in lines
    )


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry run"])
def test_a_snapshot_prints_every_closing_day_it_was_read_on_one_line(ex, dry_run):
    """Row 3: '<every read_on day, joined by ", ">' on the snapshot's line, on a run and a dry run."""
    lines = text_of(ex.reply_snapshot(dry_run=dry_run)).splitlines()
    assert any(all(day in line for day in ex.CLOSING_DAYS_6_8) for line in lines)


# ---------------------------------------------------------------- row 4: for
def test_a_for_entry_prints_how_many_passed_of_how_many(ex):
    text = text_of(ex.reply_for_entry())
    assert standalone("133", text) and standalone("600", text)
    assert "3,197" in text


# ---------------------------------------------------------------- row 7: unmatched
def test_an_unmatched_count_above_0_is_printed(ex):
    text = text_of(ex.reply_orphans())
    assert standalone("120", text)


def test_a_row_of_the_blank_group_is_printed(ex):
    r = QueryResult.model_validate(ex.reply_orphans())
    lines = render_text(r, verbose=True).splitlines()
    assert any("127" in line for line in lines)
    for printed in ["25,569", "38,030", "56,408"]:
        assert printed in "\n".join(lines)


def test_the_blank_group_prints_as_blank(ex):
    # render_text prints a blank group's cell as (blank)
    lines = text_of(ex.reply_orphans()).splitlines()
    assert any("(blank)" in line and "127" in line for line in lines)


# ---------------------------------------------------------------- rows 8 to 11
def test_the_ways_section_names_each_other_way_to_send(ex):
    assert "campaign.account.plan" in text_of(ex.reply_6_1())


def test_a_measures_own_entity_names_the_other_way_by_its_chain(ex):
    assert "campaign" in text_of(ex.reply_6_2())


def test_each_composed_column_prints_its_expression(ex):
    j = ex.reply_6_2()
    text = text_of(j)
    for c in j["composed_columns"]:
        assert c["expr"] in text


@pytest.mark.parametrize("name", ["6.3 more_than_one_meaning", "6.3 withheld"])
def test_each_option_prints_what_to_send(query_reply, name):
    j = query_reply(name)
    text = text_of(j)
    for o in j["options"]:
        for v in o["send"]["by"]:
            assert v in text


def test_each_reading_by_name_prints_what_to_send(ex):
    j = ex.reply_6_4()
    text = text_of(j)
    assert j["subject"] in text
    for b in j["routing"][0]["by_name"]:
        assert b["send"] in text


def test_each_closest_definition_prints_its_name_and_one_line_form(ex):
    """Row 10: not_available, not_defined: 'Closest definitions:'."""
    j = ex.reply_not_defined()
    text = text_of(j)
    assert j["subject"] in text
    for c in j["closest"]:
        assert c["name"] in text and c["expr"] in text


def test_each_error_prints_its_place_in_the_call(ex):
    j = ex.reply_6_5()
    text = text_of(j)
    for e in j["errors"]:
        assert e["at"] in text


@pytest.mark.parametrize("name", ["6.6 failed", "6.6 failed timeout"])
def test_a_failed_reply_prints_the_warehouses_own_text(query_reply, name):
    j = query_reply(name)
    assert j["warehouse_error"]["message"] in text_of(j)


@pytest.mark.parametrize("name", ["6.3 more_than_one_meaning", "6.4 not_available no_route"])
def test_to_set_one_is_printed_when_it_is_not_null(query_reply, name):
    j = query_reply(name)
    text = text_of(j)
    assert CHOICE in text
    assert j["routing"][0]["to_set_one"] in text


@pytest.mark.parametrize("name", ["6.1 defined", "6.3 withheld"])
def test_no_package_choice_line_when_to_set_one_is_null(query_reply, name):
    assert CHOICE not in text_of(query_reply(name))


# ---------------------------------------------------------------- rows 12 and 13
def test_no_text_has_a_caveat_section(query_reply):
    # "`render_text` has no "Caveat on" section"; row 12 is gone
    for name in ALL:
        result = QueryResult.model_validate(query_reply(name))
        assert "Caveat on" not in render_text(result, verbose=True), name
        assert "Caveat on" not in render_text(result), name


@pytest.mark.parametrize("name", ["6.1 defined", "6.2 composed", "6.3 more_than_one_meaning"])
def test_each_definition_used_is_printed_with_its_one_line_form(query_reply, name):
    j = query_reply(name)
    text = text_of(j)
    for d in j["definitions_used"]:
        assert d["name"] in text
        if d["expr"] is not None:
            assert d["expr"] in text


def test_read_from_the_warehouse_prints_each_table_read(ex):
    j = ex.reply_6_1()
    text = text_of(j)
    for table in j["tables_read"]:
        assert table in text


# ---------------------------------------------------------------- the table-name rule
@pytest.mark.parametrize(
    "name", ["6.1 withheld", "6.3 withheld", "6.6 withheld", "6.7 withheld dry run"]
)
def test_with_the_table_naming_fields_null_no_table_name_is_in_the_text(ex, query_reply, name):
    text = text_of(query_reply(name))
    for table in ex.TABLE_KEYS_6_1:
        assert table not in text
    assert "email_sends" not in text  # The model named by to_set_one
    assert "<the warehouse's own text, unchanged>" not in text


def test_physical_lineage_is_never_printed(ex):
    j = ex.reply_6_1()
    j.update({"tables_read": None, "sql": None, "sql_also": None})
    text = text_of(j)
    for table in ex.TABLE_KEYS_6_1:
        assert table not in text


def test_sql_also_is_printed_only_with_the_answers_own_sql(ex):
    j = ex.reply_6_1()
    j["sql_also"] = [
        {"for": "total", "sql": "SELECT 'sql_also_total_statement'"},
        {"for": "data_through", "sql": "SELECT 'sql_also_data_through_statement'"},
    ]
    text = text_of(j)
    assert "sql_also_total_statement" in text and "sql_also_data_through_statement" in text
    j["sql"] = None  # withheld: the others name the same tables
    assert "sql_also" not in text_of(j)


def test_a_row_limit_warning_appears_only_when_another_page_exists(ex):
    data = ex.reply_paging()
    assert f"Row limit {data['limit']} reached" in text_of(data)
    data["next_offset"] = None
    assert "Row limit" not in text_of(data)


def test_the_next_page_line_gives_the_offset_to_send(ex):
    """Row 16: 'Next page: the same query with "offset": <next_offset>.'"""
    j = ex.reply_paging()
    line = next(line for line in text_of(j).splitlines() if NEXT in line)
    assert re.search(rf'"offset":\s*{j["next_offset"]}(?!\d)', line)


def test_the_sql_is_printed_as_the_result_holds_it(ex):
    j = ex.reply_6_1()
    assert j["sql"] in text_of(j)


def test_value_column_header_shows_unit_without_rounding_float(ex):
    j = ex.reply_6_2()
    j["columns"][-1]["unit"] = "percent"
    j["rows"][0][-1] = 11 / 12
    text = render_text(QueryResult.model_validate(j))
    assert f"{j['columns'][-1]['name']} (percent)" in text
    assert "0.9166666666666666" in text
    # Columns without a unit keep their bare name in the header.
    assert f"{j['columns'][1]['name']} (" not in text


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {"case": "no_member", "step": "account", "rows": 1, "keys": 1},
            "1 row names an account that is not in the account list (1 account).",
        ),
        (
            {"case": "no_member", "step": "account", "rows": 2, "keys": 2},
            "2 rows name an account that is not in the account list (2 accounts).",
        ),
        (
            {"case": "no_member", "step": "account.plan", "rows": 1, "keys": 1},
            "1 row reaches a plan, through account, that is not in the plan list (1 plan).",
        ),
        (
            {"case": "no_member", "step": "account.plan", "rows": 2, "keys": 2},
            "2 rows reach a plan, through account, that is not in the plan list (2 plans).",
        ),
        (
            {"case": "blank_key", "step": "account", "rows": 1},
            "1 row names no account.",
        ),
        (
            {"case": "blank_key", "step": "account", "rows": 2},
            "2 rows name no account.",
        ),
        (
            {"case": "blank_key", "step": "account.plan", "rows": 1},
            "1 row reaches an account with no plan.",
        ),
        (
            {"case": "blank_key", "step": "account.plan", "rows": 2},
            "2 rows reach an account with no plan.",
        ),
        (
            {"case": "no_version", "step": "account", "rows": 1, "keys": 1},
            "1 row finds no version of its account at the row's moment (1 account).",
        ),
        (
            {"case": "no_version", "step": "account", "rows": 2, "keys": 2},
            "2 rows find no version of their account at the row's moment (2 accounts).",
        ),
        (
            {"case": "two_versions", "step": "account", "rows": 1, "keys": 1},
            "1 row finds two versions of its account at the row's moment and stands in each group (1 account).",
        ),
        (
            {"case": "two_versions", "step": "account", "rows": 2, "keys": 2},
            "2 rows find two versions of their account at the row's moment and stand in each group (2 accounts).",
        ),
        (
            {"case": "no_any_member", "step": "any(tag)", "rows": 1},
            "1 row has no member for any(tag).",
        ),
        (
            {"case": "no_any_member", "step": "any(tag)", "rows": 2},
            "2 rows have no member for any(tag).",
        ),
        (
            {
                "case": "filter_untested",
                "step": "account",
                "rows": 1,
                "filter": "account.plan = 'pro'",
            },
            "1 row could not be tested by account.plan = 'pro' and is not in the answer.",
        ),
        (
            {
                "case": "filter_untested",
                "step": "account",
                "rows": 2,
                "filter": "account.plan = 'pro'",
            },
            "2 rows could not be tested by account.plan = 'pro' and are not in the answer.",
        ),
        (
            {"case": "blank_clock", "step": "sent_at", "rows": 1},
            "1 row has a blank sent_at and is left out of the window.",
        ),
        (
            {"case": "blank_clock", "step": "sent_at", "rows": 2},
            "2 rows have a blank sent_at and are left out of the window.",
        ),
    ],
)
def test_unmatched_line_uses_singular_and_plural_grammar(fields, expected):
    from semantic_rails._render_text import _unmatched_line
    from semantic_rails.result import Unmatched

    base = {
        "measure": "emails_sent",
        "rows": None,
        "keys": None,
        "filter": None,
        "period": None,
        "day": None,
        "of": None,
        "gaps": None,
    }
    u = Unmatched(**(base | fields))
    assert _unmatched_line(u) == expected


def test_snapshot_line_keeps_existing_plural_form():
    from semantic_rails._render_text import _snapshot_line
    from semantic_rails.result import Unmatched

    u = Unmatched(
        measure="credit_balance",
        case="snapshot_missing",
        step="account",
        rows=None,
        keys=1,
        filter=None,
        period=None,
        day=None,
        of=3,
        gaps=None,
    )
    assert _snapshot_line(u) == "1 of 3 accounts have no row on the closing day."
