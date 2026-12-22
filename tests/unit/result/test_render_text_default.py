"""render_text: the default text of a QueryResult, and what `include` and `verbose` add to it
(_render_text.py).

- "With `sees_sql` false the withheld sections never print, whatever is included."
- "Both are keyword-only; for a `Catalog`, `Values`, `CheckReport` or `Profile` they change
  nothing."
- "Every text of a `QueryResult` names the package and its revision once: inside "Definitions used"
  when that section prints, and otherwise as the last line ... That holds for an invalid request
  too, in the default text and with `verbose=True`".
- "A word in `include` that is not one of the three raises `ArgumentInvalid` naming `include`.
  `render_text` still raises `TypeError` for a value that is no result."

One test per kind of reply says what the default text holds and what it leaves out: an answer with
rows, a blank group with unmatched counts, a snapshot, a `for` entry, a filled grain and one with
periods left out, a grain with nothing empty, a refusal, an ask-back, an invalid request, a failure,
a dry run, a dry run for a caller whose view has `sees_sql` false, and a withheld caller. A failure
is held for each of the three kinds of `warehouse_error`, `connection_failed` among them.

    DEFINED: every name in the query is one governed definition.

    emails_sent by account.plan
    Window: 2026-01-01 to 2026-03-31. emails_sent dated by sent_at.
    Rows: 1 to 4 of 4, in order of account.plan.

    account.plan  emails_sent
    agency              3,921
    free                  149
    pro                19,729
    starter             6,386
    emails_sent may be added up across account.plan: yes.

    emails_sent reaches account through user (the package's route).
      Another way: campaign.account.plan.

    Package pigeon, revision <revision>."""

from __future__ import annotations

import re

import pytest

from semantic_rails import render_text
from semantic_rails.findings import ArgumentInvalid
from semantic_rails.reports import Catalog, CheckReport, Profile, Values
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
    "6.7 withheld dry run",
    "6.8 paging",
    "6.8 snapshot",
    "6.8 snapshot dry run",
    "2.6 moment",
    "2.7 for entry",
    "6.8 empty periods left out",
    "6.8 empty periods filled",
    "6.4 not_defined",
    "not_permitted",
    "orphans",
]
WITHHELD = ["6.1 withheld", "6.3 withheld", "6.6 withheld", "6.7 withheld dry run"]
REPORTS = [
    "catalog 1.3",
    "values 1.4",
    "check report pigeon",
    "check report faulted",
    "check report package invalid",
    "profile table",
    "profile listing",
]
MODELS = {"Catalog": Catalog, "Values": Values, "CheckReport": CheckReport, "Profile": Profile}

VERDICT_WORDS = {
    "defined": "DEFINED",
    "composed": "COMPOSED",
    "more_than_one_meaning": "MORE THAN ONE MEANING",
    "not_available": "NOT AVAILABLE",
    "invalid_request": "INVALID REQUEST",
    "failed": "FAILED",
}

ROWS, ABOUT, CHOICE, DEFINITIONS, READ, SQL_, NEXT, WHOLE, FILL = (
    "Rows:",
    "About all",
    "To make it the package's choice",
    "Definitions used",
    "Read from the warehouse:",
    "SQL:",
    "Next page:",
    "The whole table:",
    "(fill: ",
)
BESIDE = "SQL ("  # the heading of each statement beside the answer, up to its purpose
WORDS = ("definitions", "lineage", "sql")  # The three words `include` takes
OPENER = {"definitions": DEFINITIONS, "lineage": READ, "sql": SQL_}


def result_of(j: dict) -> QueryResult:
    return QueryResult.model_validate(j)


def default(j: dict) -> str:
    return render_text(result_of(j))


def verbose(j: dict) -> str:
    return render_text(result_of(j), verbose=True)


def including(j: dict, *words: str) -> str:
    return render_text(result_of(j), include=words)


def package_line(j: dict) -> str:
    return f"Package {j['package']}, revision {j['revision']}."


def every_text(j: dict) -> dict[str, str]:
    """Each text `render_text` gives for one result: the default, the verbose one, and each way to include."""
    texts = {
        "default": default(j),
        "verbose": verbose(j),
        "all three": including(j, *WORDS),
        "definitions and lineage": including(j, "definitions", "lineage"),
    }
    texts.update({word: including(j, word) for word in WORDS})
    return texts


def lines_of(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.strip()]


def standalone(number: str, text: str) -> bool:
    """The number printed on its own, not inside a longer number."""
    return re.search(rf"(?<![\d,.]){re.escape(number)}(?![\d,]|\.\d)", text) is not None


def periods_left_out_or_filled(j: dict) -> bool:
    if j["time"] is None:
        return False
    counts = j["time"]["empty_periods"]
    return (counts["omitted"] or 0) > 0 or (counts["filled"] or 0) > 0


# ---------------------------------------------------------------- every kind of reply: what the default prints
@pytest.mark.parametrize("name", ALL)
def test_the_default_text_opens_with_the_verdict_line_of_the_verbose_text(query_reply, name):
    j = query_reply(name)
    first = default(j).splitlines()[0]
    assert first.startswith(VERDICT_WORDS[j["verdict"]])
    assert first == verbose(j).splitlines()[0]


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_leaves_out_the_definitions_and_what_was_read(query_reply, name):
    text = default(query_reply(name))
    assert DEFINITIONS not in text
    assert READ not in text


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_prints_the_sql_only_on_a_dry_run_that_holds_it(query_reply, name):
    # On a dry run it does, unless sees_sql is false (the reply then holds no sql)
    j = query_reply(name)
    assert (SQL_ in default(j)) == (j["dry_run"] and j["sql"] is not None)


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_ends_with_the_one_line_that_gives_the_package_and_its_revision(
    query_reply, name
):
    j = query_reply(name)
    lines = lines_of(default(j))
    assert lines[-1] == package_line(j)
    assert lines.count(package_line(j)) == 1


@pytest.mark.parametrize("name", ALL)
def test_every_other_line_of_the_default_text_is_a_line_of_the_verbose_text(query_reply, name):
    j = query_reply(name)
    in_verbose = set(lines_of(verbose(j)))
    for line in lines_of(default(j))[:-1]:
        assert line in in_verbose, line


def first_line_with(lines: list[str], opener: str) -> int | None:
    return next((i for i, line in enumerate(lines) if opener in line), None)


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_is_the_verbose_text_less_what_it_leaves_out_then_the_package_line(
    query_reply, name
):
    """Whole and line for line. The default text is therefore, in this order: the
    verbose lines before those sections, less an empty-periods line whose counts are not above 0; on
    a dry run that holds its SQL; the first line; the package line. The statements beside the
    answer end the verbose text and are not in the default. Nothing else may be added, dropped or
    moved. Blank lines are not compared."""
    j = query_reply(name)
    full = lines_of(verbose(j))
    if DEFINITIONS not in verbose(j):
        assert full[-1] == package_line(j)  # ends with the package line, as the default text does
        full = full[:-1]
    beside = first_line_with(full, BESIDE)
    full = full[:beside]
    at = {opener: first_line_with(full, opener) for opener in (DEFINITIONS, READ, SQL_, NEXT)}
    next_page = at[NEXT] if at[NEXT] is not None else len(full)
    left_out_from = min([i for i in at.values() if i is not None] + [len(full)])
    kept = [
        line for line in full[:left_out_from] if FILL not in line or periods_left_out_or_filled(j)
    ]
    sql_prints = j["dry_run"] and at[SQL_] is not None
    sql = full[at[SQL_] : next_page] if sql_prints else []
    section_16 = full[next_page:] if sql_prints else full[next_page : next_page + 1]
    assert lines_of(default(j)) == kept + sql + section_16 + [package_line(j)]


@pytest.mark.parametrize("name", [n for n in ALL if n != "6.5 invalid_request"])
def test_the_verbose_text_has_no_last_line_of_its_own_where_it_prints_the_definitions(
    query_reply, name
):
    j = query_reply(name)
    text = verbose(j)
    assert DEFINITIONS in text
    assert package_line(j) not in lines_of(text)


def test_the_verbose_text_of_an_invalid_request_ends_with_the_package_line(ex):
    # "That holds for an invalid request too, in the default text and with `verbose=True`"
    j = ex.reply_6_5()
    lines = lines_of(verbose(j))
    assert DEFINITIONS not in verbose(j)
    assert lines[-1] == package_line(j) and lines.count(package_line(j)) == 1


@pytest.mark.parametrize("name", ALL)
def test_every_text_of_a_query_result_names_the_package_and_its_revision_once(query_reply, name):
    # "once: inside "Definitions used" when that section prints, and otherwise as the last line".
    j = query_reply(name)
    said = f"revision {j['revision']}"
    for way, text in every_text(j).items():
        lines = lines_of(text)
        assert text.count(said) == 1, way
        (line,) = [one for one in lines if said in one]
        if DEFINITIONS in text:
            assert DEFINITIONS in line and j["package"] in line, way
            assert package_line(j) not in lines, way
        else:
            assert line == package_line(j) and lines[-1] == line, way


@pytest.mark.parametrize("name", ALL)
def test_the_line_that_points_at_the_sql_above_prints_exactly_when_the_sql_is_printed_in_the_same_text(
    query_reply, name
):
    # Where the SQL prints beside a next page, the line prints with it. So three states: no next
    # page, neither line; a next page and no SQL, the first line alone; a next page and the SQL,
    # both, the SQL above
    j = query_reply(name)
    for way, text in every_text(j).items():
        assert (NEXT in text) == (j["next_offset"] is not None), way
        assert (WHOLE in text) == (NEXT in text and SQL_ in text), way
        if WHOLE in text:
            assert text.index(SQL_) < text.index(NEXT) < text.index(WHOLE), way
        if (j["caller_view"] or {}).get("sees_sql") is False:
            assert SQL_ not in text and WHOLE not in text, way


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_prints_the_rows_section_exactly_when_rows_are(query_reply, name):
    j = query_reply(name)
    assert (ROWS in default(j)) == (j["rows"] is not None)


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_prints_about_all_rows_exactly_as_the_verbose_text_does(query_reply, name):
    j = query_reply(name)
    assert (ABOUT in default(j)) == (ABOUT in verbose(j))


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_prints_the_empty_periods_line_only_when_a_period_was_left_out_or_filled(
    query_reply, name
):
    j = query_reply(name)
    assert (FILL in default(j)) == periods_left_out_or_filled(j)


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_prints_the_next_page_line_and_not_the_line_about_the_sql(
    query_reply, name
):
    j = query_reply(name)
    text = default(j)
    assert (NEXT in text) == (j["next_offset"] is not None)
    if SQL_ not in text:
        assert WHOLE not in text


@pytest.mark.parametrize("name", ALL)
def test_the_default_text_says_how_to_make_a_choice_the_packages_whenever_the_reply_holds_one(
    query_reply, name
):
    j = query_reply(name)
    lines_to_add = [r["to_set_one"] for r in j["routing"] if r["to_set_one"] is not None]
    text = default(j)
    assert (CHOICE in text) == bool(lines_to_add)
    for line in lines_to_add:
        assert line in text


@pytest.mark.parametrize("name", ALL)
def test_the_sections_of_the_default_text_come_in_the_references_order(query_reply, name):
    text = default(query_reply(name))
    positions = [text.index(s) for s in (ROWS, ABOUT, CHOICE, SQL_, NEXT) if s in text]
    assert positions == sorted(positions)
    assert all(p > 0 for p in positions)


# ---------------------------------------------------------------- one kind of reply at a time
def test_an_answer_with_rows_prints_what_was_computed_its_window_rows_total_and_ways(ex):
    # Present: 5 and 8. Absent: 6 (no grain), 13, 14, 15
    j = ex.reply_6_1()
    text = default(j)
    assert j["computed"] in text
    assert j["time"]["first_day"] in text and j["time"]["last_day"] in text and "sent_at" in text
    for plan, printed in [
        ("agency", "3,921"),
        ("free", "149"),
        ("pro", "19,729"),
        ("starter", "6,386"),
    ]:
        assert any(plan in line and printed in line for line in text.splitlines())
    assert standalone("30,185", text)  # the column's total
    assert "campaign.account.plan" in text  # The other way to send
    for absent in (FILL, DEFINITIONS, READ, SQL_, NEXT, WHOLE, ABOUT, CHOICE):
        assert absent not in text, absent
    assert j["sql"] not in text
    for table in j["tables_read"]:
        assert table not in text


def test_the_default_text_of_the_reference_reads_in_the_order_drawn_by_hand(ex):
    j = ex.reply_6_1()
    text = default(j)
    drawn = [
        "DEFINED",
        j["computed"],
        j["time"]["first_day"],
        j["time"]["last_day"],
        "sent_at",
        ROWS,
        "agency",
        "3,921",
        "free",
        "149",
        "pro",
        "19,729",
        "starter",
        "6,386",
        "30,185",
        "campaign.account.plan",
        package_line(j),
    ]
    position = 0
    for piece in drawn:
        found = text.find(piece, position)
        assert found >= 0, (piece, "is missing, or is printed before what stands above it")
        position = found + len(piece)
    assert text.rstrip().endswith(package_line(j))


def test_a_blank_group_prints_its_row_and_the_unmatched_counts_above_0(ex):
    text = default(ex.reply_orphans())
    assert any("(blank)" in line and "127" in line for line in text.splitlines())
    assert standalone("120", text)
    for printed in ["25,569", "38,030", "56,408"]:
        assert printed in text
    for absent in (DEFINITIONS, READ, SQL_):
        assert absent not in text


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry run"])
def test_a_snapshot_prints_its_closing_days_and_its_gaps_by_default(ex, dry_run):
    j = ex.reply_snapshot(dry_run=dry_run)
    text = default(j)
    assert any(all(day in line for day in ex.CLOSING_DAYS_6_8) for line in text.splitlines())
    if not dry_run:
        assert "gaps: none" in text
        assert any("2026-01-05" in line and "136863.53" in line for line in text.splitlines())
    assert FILL not in text  # 0 periods left out, 0 filled
    assert DEFINITIONS not in text and READ not in text


def test_a_stated_moment_is_printed_by_default(ex):
    # "The reply always states it"
    j = ex.reply_moments()
    m = j["time"]["measures"][0]
    moment = m["moments"][0]
    assert any(
        m["measure"] in line and moment["reads"] in line and moment["clock"] in line
        for line in default(j).splitlines()
    )


def test_a_for_entry_prints_the_entry_and_how_many_pass_by_default(ex):
    j = ex.reply_for_entry()
    text = default(j)
    assert j["for"][0]["entry"] in text
    assert standalone("133", text) and standalone("600", text)
    assert "3,197" in text
    assert FILL not in text  # the one month has rows: nothing empty


def test_a_filled_grain_says_how_many_periods_were_filled(ex):
    # With "fill": "zero": 11 periods filled
    j = ex.reply_empty_periods("zero")
    text = default(j)
    line = next(line for line in text.splitlines() if FILL in line)
    assert "fill: zero" in line and standalone("11", line)


def test_a_grain_with_periods_left_out_says_how_many_and_how_to_show_them(ex):
    # Fill off: 11 periods left out, and the line names "fill": "zero"
    j = ex.reply_empty_periods("none")
    text = default(j)
    line = next(line for line in text.splitlines() if FILL in line)
    assert "fill: none" in line and standalone("11", line)
    assert '"fill": "zero"' in text


def test_a_grain_with_nothing_empty_prints_no_empty_periods_line_by_default_and_one_when_verbose(
    ex,
):
    # Omitted 0, filled 0. The default leaves "every disclosure line whose count is zero" out.
    j = ex.reply_6_2()
    assert (j["time"]["empty_periods"]["omitted"], j["time"]["empty_periods"]["filled"]) == (0, 0)
    assert FILL not in default(j)
    assert FILL in verbose(j)


def test_a_composed_answer_prints_each_composed_expression_and_the_way_by_default(ex):
    j = ex.reply_6_2()
    text = default(j)
    for c in j["composed_columns"]:
        assert c["name"] in text and c["expr"] in text
    assert "campaign" in text  # the other way, by its chain
    for t in ["62,030", "490", "126.591837"]:
        assert standalone(t, text)


def test_a_refusal_prints_its_subject_and_each_reading_to_send_and_no_rows(ex):
    # Present: 10 and 11. Absent: 5, 13, 14, 15
    j = ex.reply_6_4()
    text = default(j)
    assert j["subject"] in text
    for b in j["routing"][0]["by_name"]:
        assert b["send"] in text
    assert j["routing"][0]["to_set_one"] in text
    for absent in (ROWS, DEFINITIONS, READ, SQL_):
        assert absent not in text


def test_a_refusal_for_a_name_with_no_definition_prints_the_closest_definitions(ex):
    j = ex.reply_not_defined()
    text = default(j)
    assert j["subject"] in text
    for c in j["closest"]:
        assert c["name"] in text and c["expr"] in text


def test_an_ask_back_prints_each_option_to_send_and_the_line_that_makes_one_the_packages_choice(ex):
    # "routing, when a name was routed, asked back or refused"
    j = ex.reply_6_3()
    text = default(j)
    for o in j["options"]:
        for v in o["send"]["by"]:
            assert v in text
    assert CHOICE in text and j["routing"][0]["to_set_one"] in text
    for absent in (ROWS, DEFINITIONS, READ, SQL_):
        assert absent not in text


def test_an_invalid_request_prints_the_place_of_each_fault_and_ends_with_the_package_line(ex):
    # The last line is added "whenever the result carries the two"
    j = ex.reply_6_5()
    text = default(j)
    for e in j["errors"]:
        assert e["at"] in text
    assert lines_of(text)[-1] == package_line(j)
    for absent in (ROWS, DEFINITIONS, READ, SQL_):
        assert absent not in text


@pytest.mark.parametrize("kind", ["warehouse_error", "timeout", "connection_failed"])
def test_a_failure_prints_the_warehouses_own_text_and_not_the_sql_it_holds(ex, kind):
    # The third kind, `connection_failed`, whose `message` is "the driver's own text under the rules
    # that already hold for it" the reply holds its sql and tables; "A refusal, a failure and a dry
    # run print in the same compact way"
    j = ex.reply_6_6(kind)
    text = default(j)
    assert j["sql"] is not None and j["tables_read"] is not None
    assert j["warehouse_error"]["message"] in text
    for absent in (ROWS, DEFINITIONS, READ, SQL_):
        assert absent not in text
    assert j["sql"] not in text
    assert SQL_ in verbose(j) and READ in verbose(j)


@pytest.mark.parametrize("name", ["6.7 dry run", "6.8 snapshot dry run"])
def test_a_dry_run_prints_its_sql_by_default_and_nothing_else_of_the_three(query_reply, name):
    j = query_reply(name)
    text = default(j)
    assert "dry run" in text.splitlines()[0]
    assert SQL_ in text and j["sql"] in text
    assert DEFINITIONS not in text and READ not in text
    assert ROWS not in text
    assert lines_of(text)[-1] == package_line(j)
    assert text.index(SQL_) < text.rindex(package_line(j))


def test_a_dry_run_for_a_caller_who_may_not_see_sql_prints_none(ex):
    # "With `sees_sql` false it does not print, as ever"
    j = ex.withheld(ex.reply_6_7())
    assert (j["dry_run"], j["sql"], j["caller_view"]["sees_sql"]) == (True, None, False)
    text = default(j)
    assert "dry run" in text.splitlines()[0]
    assert SQL_ not in text and READ not in text and DEFINITIONS not in text
    assert j["computed"] in text
    assert lines_of(text)[-1] == package_line(j)


@pytest.mark.parametrize("name", WITHHELD)
def test_with_sees_sql_false_the_withheld_sections_never_print_whatever_is_included(
    ex, query_reply, name
):
    # "With `sees_sql` false the withheld sections never print, whatever is included"; with those
    # fields null "nothing else in the text names a table"
    j = query_reply(name)
    result = result_of(j)
    ways = [{}, {"verbose": True}, {"include": WORDS}] + [{"include": (word,)} for word in WORDS]
    for way in ways:
        text = render_text(result, **way)
        for absent in (SQL_, BESIDE, READ, WHOLE):
            assert absent not in text, (way, absent)
        for table in ex.TABLE_KEYS_6_1:
            assert table not in text, (way, table)
        assert "email_sends" not in text, way
        assert "<the warehouse's own text, unchanged>" not in text, way


def test_a_caller_who_may_not_see_sql_is_never_told_to_run_the_sql_above(ex):
    # With `sees_sql` false the SQL never prints, "whatever is included". So a paged answer for such
    # a caller keeps its "Next page:" line and never gains "The whole table: run the SQL above
    # yourself.".
    j = ex.withheld(ex.reply_paging())
    assert (j["next_offset"], j["sql"], j["caller_view"]["sees_sql"]) == (2, None, False)
    for text in (default(j), including(j, "sql"), including(j, *WORDS), verbose(j)):
        assert NEXT in text
        assert SQL_ not in text and WHOLE not in text


def test_a_withheld_caller_still_gets_the_definitions_when_they_are_included(ex):
    # The definitions name no table and are not among the six withheld fields
    j = ex.withheld(ex.reply_6_1())
    text = including(j, "definitions")
    assert DEFINITIONS in text
    for d in j["definitions_used"]:
        assert d["name"] in text


# ---------------------------------------------------------------- include: one section each
@pytest.mark.parametrize(
    "name",
    ["6.1 defined", "6.2 composed", "6.3 more_than_one_meaning", "6.6 failed", "6.7 dry run"],
)
def test_including_definitions_adds_the_definitions_used_and_no_last_line(query_reply, name):
    j = query_reply(name)
    text = including(j, "definitions")
    assert DEFINITIONS in text
    for d in j["definitions_used"]:
        assert d["name"] in text
        if d["expr"] is not None:
            assert d["expr"] in text
    assert j["package"] in text and j["revision"] in text
    assert package_line(j) not in lines_of(text)
    assert READ not in text
    assert (SQL_ in text) == j["dry_run"]


@pytest.mark.parametrize("name", ["6.1 defined", "6.6 failed", "6.7 dry run"])
def test_including_lineage_adds_what_was_read_from_the_warehouse(query_reply, name):
    j = query_reply(name)
    text = including(j, "lineage")
    assert READ in text
    for table in j["tables_read"]:
        assert table in text
    assert DEFINITIONS not in text
    assert (SQL_ in text) == j["dry_run"]
    assert lines_of(text)[-1] == package_line(j)


@pytest.mark.parametrize("name", ["6.1 defined", "6.6 failed", "6.8 paging"])
def test_including_sql_adds_the_sql_as_the_result_holds_it(query_reply, name):
    j = query_reply(name)
    assert SQL_ not in default(j)
    text = including(j, "sql")
    assert SQL_ in text and j["sql"] in text
    assert DEFINITIONS not in text and READ not in text
    assert lines_of(text)[-1] == package_line(j)


def test_including_sql_adds_the_second_line_of_the_next_page_section(ex):
    j = ex.reply_paging()
    assert NEXT in default(j) and WHOLE not in default(j)
    assert WHOLE in including(j, "sql")
    assert WHOLE in verbose(j)
    assert WHOLE not in including(j, "definitions", "lineage")


def test_including_sql_on_a_dry_run_adds_only_the_statements_beside_the_answer(ex):
    j = ex.reply_6_7()
    assert BESIDE not in default(j)
    beside = [line for s in j["sql_also"] for line in (f"SQL ({s['for']}):", s["sql"])]
    lines = lines_of(default(j))
    assert beside and lines_of(including(j, "sql")) == [*lines[:-1], *beside, lines[-1]]


def test_including_sql_prints_each_statement_beside_the_answer_headed_by_its_purpose(ex):
    j = ex.reply_paging()
    j["sql_also"] = [
        {"for": "unmatched", "sql": "SELECT 'first count'\nFROM pigeon.users"},
        {"for": "unmatched", "sql": "SELECT 'second count'"},
        {"for": "total", "sql": "SELECT 'total'"},
    ]
    assert BESIDE not in default(j)
    assert BESIDE not in including(j, "definitions", "lineage")
    for text in (including(j, "sql"), verbose(j)):
        # after the next page, whose "the SQL above" is the answer's
        assert text.index(SQL_) < text.index(WHOLE) < text.index(BESIDE)
        assert (
            "SQL (unmatched):\nSELECT 'first count'\nFROM pigeon.users\n\n"
            "SQL (unmatched):\nSELECT 'second count'\n\nSQL (total):\nSELECT 'total'"
        ) in text
    assert lines_of(including(j, "sql"))[-1] == package_line(j)


def test_a_control_character_in_a_statement_beside_the_answer_is_escaped(ex):
    j = ex.reply_6_1()
    j["sql_also"] = [{"for": "total", "sql": "SELECT 'a\x1b[31m\nb'\nFROM t"}]
    assert "SQL (total):\nSELECT 'a\\x1b[31m\\nb'\nFROM t" in including(j, "sql")


def test_physical_lineage_is_printed_by_no_include(ex):
    j = ex.reply_6_1()
    j["tables_read"] = None  # so a table name can only come from the lineage
    for text in (default(j), verbose(j), including(j, *WORDS)):
        for table in ex.TABLE_KEYS_6_1:
            assert table not in text


def test_an_invalid_request_has_no_definitions_to_include(ex):
    # Row 13: "always, unless `invalid_request`".
    j = ex.reply_6_5()
    text = including(j, "definitions")
    assert DEFINITIONS not in text
    assert lines_of(text)[-1] == package_line(j)


@pytest.mark.parametrize("name", ["6.1 defined", "6.8 paging", "6.6 failed"])
def test_the_included_sections_print_in_their_place_in_the_references_order(query_reply, name):
    text = including(query_reply(name), "sql", "lineage", "definitions")
    for opener in (DEFINITIONS, READ, SQL_):
        assert opener in text
    positions = [
        text.index(s) for s in (ROWS, ABOUT, CHOICE, DEFINITIONS, READ, SQL_, NEXT) if s in text
    ]
    assert positions == sorted(positions)


@pytest.mark.parametrize("word", WORDS)
@pytest.mark.parametrize(
    "name", ["6.1 defined", "6.2 composed", "6.8 paging", "6.3 more_than_one_meaning"]
)
def test_including_one_word_adds_lines_of_the_verbose_text_and_takes_none_away(
    query_reply, name, word
):
    j = query_reply(name)
    before, after, full = (
        lines_of(default(j)),
        lines_of(including(j, word)),
        set(lines_of(verbose(j))),
    )
    assert set(before[:-1]) <= set(after)
    assert len(after) > len(before) - 1
    for line in after:
        assert line in full or line == package_line(j), line
    for other in WORDS:
        if other != word:
            assert OPENER[other] not in "\n".join(after)


@pytest.mark.parametrize("name", ["6.1 defined", "6.8 paging", "6.6 failed"])
def test_include_takes_any_collection_of_the_words_in_any_order(query_reply, name):
    # "include: Collection[Literal["definitions", "lineage", "sql"]]"
    result = result_of(query_reply(name))
    expected = render_text(result, include=("definitions", "sql"))
    for given in (
        ["definitions", "sql"],
        ("sql", "definitions"),
        {"definitions", "sql"},
        frozenset({"sql", "definitions"}),
    ):
        assert render_text(result, include=given) == expected


@pytest.mark.parametrize("name", ALL)
def test_an_empty_include_and_verbose_false_are_the_default(query_reply, name):
    result = result_of(query_reply(name))
    expected = render_text(result)
    assert render_text(result, include=()) == expected
    assert render_text(result, include=[]) == expected
    assert render_text(result, verbose=False) == expected
    assert render_text(result, include=(), verbose=False) == expected


@pytest.mark.parametrize(
    "name",
    [
        "6.1 defined",
        "6.2 composed",
        "6.5 invalid_request",
        "6.7 dry run",
        "6.8 paging",
        "6.1 withheld",
    ],
)
def test_verbose_is_all_three_whatever_is_included(query_reply, name):
    # "`verbose=True` is all three and the lines the default leaves out"
    result = result_of(query_reply(name))
    expected = render_text(result, verbose=True)
    assert render_text(result, verbose=True, include=("sql",)) == expected
    assert render_text(result, verbose=True, include=WORDS) == expected


@pytest.mark.parametrize(
    "name", ["6.1 defined", "6.8 paging", "6.3 more_than_one_meaning", "6.6 failed", "orphans"]
)
def test_all_three_included_is_the_verbose_text_where_no_other_line_is_left_out(query_reply, name):
    # Verbose "is all three and the lines the default leaves out". These replies have no grain, so
    # the default leaves no empty-periods line out: with the three included, the text is the verbose
    # one
    j = query_reply(name)
    assert j["time"]["grain"] is None
    assert lines_of(including(j, *WORDS)) == lines_of(verbose(j))


# ---------------------------------------------------------------- a word include does not take
@pytest.mark.parametrize(
    "words",
    [("rows",), ("definition",), ("sql", "rows"), ["everything"]],
    ids=["rows", "definition", "sql and rows", "everything"],
)
def test_a_word_in_include_that_is_not_one_of_the_three_raises_argument_invalid_naming_include(
    ex, words
):
    # "A word in `include` that is not one of the three raises `ArgumentInvalid` naming `include`";
    # an `ArgumentInvalid` finding has `file` and `line` null, and its `problem` names the argument
    result = result_of(ex.reply_6_1())
    with pytest.raises(ArgumentInvalid) as caught:
        render_text(result, include=words)
    findings = caught.value.findings
    assert findings
    assert all((f.severity, f.file, f.line) == ("error", None, None) for f in findings)
    assert any("include" in f.problem for f in findings)


def test_argument_invalid_from_render_text_is_a_value_error_and_no_type_error(ex):
    # `ArgumentInvalid` is a `ValueError`; a `TypeError` is kept for what is no result
    with pytest.raises(ValueError) as caught:
        render_text(result_of(ex.reply_6_1()), include=("rows",))
    assert not isinstance(caught.value, TypeError)


@pytest.mark.parametrize(
    "value", [None, {"verdict": "defined"}, "DEFINED"], ids=["None", "a dict", "a string"]
)
def test_a_value_that_is_no_result_is_still_a_type_error_when_include_is_given(value):
    # "`render_text` still raises `TypeError` for a value that is no result"
    with pytest.raises(TypeError):
        render_text(value, include=("sql",))


# ---------------------------------------------------------------- keyword-only; the other four result types
def test_include_and_verbose_are_keyword_only(ex):
    # "Both are keyword-only"
    result = result_of(ex.reply_6_1())
    with pytest.raises(TypeError):
        render_text(result, ("sql",))
    with pytest.raises(TypeError):
        render_text(result, (), True)


@pytest.mark.parametrize("name", REPORTS)
def test_include_and_verbose_change_nothing_for_the_other_four_result_types(report_json, name):
    # "For a `Catalog`, `Values`, `CheckReport` or `Profile` they change nothing"
    kind, j = report_json(name)
    result = MODELS[kind].model_validate(j)
    expected = render_text(result)
    assert render_text(result, verbose=True) == expected
    assert render_text(result, include=WORDS) == expected
    for word in WORDS:
        assert render_text(result, include=(word,)) == expected
    assert render_text(result, include=WORDS, verbose=True) == expected
