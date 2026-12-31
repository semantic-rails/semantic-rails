"""The grammar: the grammar is closed, and `parse` raises `GrammarError` and nothing else.

- The codes found by "G" from the text: `bad_key_line` (a key value that does not read `<kind>
  <entity>[ as <role>]`, or a comma between columns of one key), `bad_arrow`, `route_names_any`.
- The codes found by "G" from the text: `count_takes_nothing`, `unknown_function` (fix lists the
  functions at that place; `try_cast` names `cast`; upper case is unknown), `bad_call` (count of
  arguments, quoted unit, grain or type), `unknown_word` (`, not additive` names `allow:`; SQL text
  names `if(...)`), `like_refused` (fix names the text word the pattern says), `text_word_letter`,
  `time_word`, `unknown_unit`, `reserved_word`, `bad_name`.
- `null` is not a row value on its own; the suffixes come in a fixed order, each once; `any()` is
  for `by` only; a time function is never part of a measure line. A column named like a grammar word
  is written in double quotes. A count is a whole number above 0; `per any()` is refused. A route
  value never names `any()`. A metric file cannot compose `count_distinct(...)`.

- "Brackets round a measure with no `where` in a `for` entry (`account with (users) > 0`) are
  refused as the old spelling is, with the fix showing the entry without brackets: one spelling for
  one meaning."

- A text whose parsed tree is more than 120 nodes deep (a chain of operators folds one level for
  each operator) is `unknown_word`, whose fix says to write it in shorter parts and name the parts
  as metrics; so `print_tree` raises nothing on a tree `parse` returns. So is a name of more than 120
  steps."""

from __future__ import annotations

import re

import pytest

from semantic_rails.grammar import GrammarError, parse, print_tree

PARSE_CODES = {
    "bad_key_line",
    "bad_arrow",
    "route_names_any",
    "count_takes_nothing",
    "unknown_function",
    "bad_call",
    "unknown_word",
    "like_refused",
    "text_word_letter",
    "time_word",
    "unknown_unit",
    "reserved_word",
    "bad_name",
}

FORMS = [
    "measure_line",
    "row_value",
    "metric_line",
    "call_formula",
    "condition",
    "row_condition",
    "for_entry",
    "call_for_entry",
    "reference",
    "order_entry",
    "period",
    "key_columns",
    "key_line",
    "link_key",
    "route_key",
    "route_value",
]

# The closed list of calls of a row value.
ROW_CALLS = [
    "abs",
    "ceil",
    "ceiling",
    "floor",
    "exp",
    "ln",
    "sqrt",
    "log",
    "round",
    "power",
    "coalesce",
    "nullif",
    "concat",
    "length",
    "lower",
    "upper",
    "trim",
    "replace",
    "substr",
    "substring",
    "date_diff",
    "date_trunc",
    "date_add",
    "now",
    "cast",
    "if",
]

# The functions a formula has
FORMULA_FUNCTIONS = [
    "sum",
    "avg",
    "min",
    "max",
    "median",
    "percentile",
    "ytd",
    "qtd",
    "mtd",
    "running",
    "previous",
    "rolling",
    "share",
    "conversion",
]


def raised(text: str, form: str, **kwargs) -> GrammarError:
    with pytest.raises(GrammarError) as caught:
        parse(text, form, **kwargs)
    return caught.value


def names_word(fix: str, word: str) -> bool:
    return re.search(r"(?<![a-z_])" + re.escape(word) + r"(?![a-z_])", fix) is not None


# ---------------------------------------------------------------- GrammarError itself
def test_grammar_error_is_a_value_error():
    # Class GrammarError(ValueError)
    assert issubclass(GrammarError, ValueError)


def test_a_grammar_error_carries_its_code_problem_fix_text_and_position():
    error = raised("count(account)", "measure_line")
    assert error.code == "count_takes_nothing"
    assert isinstance(error.problem, str) and error.problem.strip()
    assert isinstance(error.fix, str) and error.fix.strip()
    assert error.text == "count(account)"
    assert isinstance(error.position, int)
    assert 0 <= error.position <= len("count(account)")


# ---------------------------------------------------------------- only GrammarError, whatever the text
JUNK = [
    "",
    " ",
    "(",
    ")",
    "((((",
    "))))",
    "'",
    "'unterminated",
    '"',
    '"unterminated',
    ",",
    ".",
    "..",
    "->",
    "<->",
    "+",
    "-",
    "*",
    "/",
    ":",
    "::",
    "a.",
    ".a",
    "a..b",
    "1e309",
    "99999999999999999999999",
    "0.000000000000000000000001",
    "\x00",
    "\n",
    "\t",
    "a\nb",
    "é",
    "ß",
    "名前",
    "🙂",
    "count(",
    "count())",
    "sum(",
    "if(",
    "if(a, b",
    "a = ",
    "= 'x'",
    "a in (",
    "a in ()",
    "not",
    "not not",
    "and",
    "or",
    "where",
    "by",
    "as",
    "per",
    "with",
    "over",
    "through",
    "primary",
    "foreign user as",
    "SELECT * FROM accounts",
    "DROP TABLE accounts;",
    "x; y",
    "x -- y",
    "/* x */",
    "${x}",
    "{{x}}",
    "%",
    "_",
    "true",
    "null",
    "2026-Q9",
    "any(",
    "any()",
    "any(any(x))",
]


LONG_JUNK = [
    "x" * 600,
    "(" * 100 + "x" + ")" * 100,
    "a." * 200 + "a",
    "a + " * 150 + "a",
    "'" + "a" * 1000 + "'",
    "f(" * 50 + ")" * 50,
]


def check_only_grammar_error(texts, form):
    for junk in texts:
        try:
            parse(junk, form)
        except GrammarError as error:
            assert error.code in PARSE_CODES, (junk, error.code)
            assert error.problem.strip(), junk
            assert error.fix.strip(), junk
            assert error.text == junk
            assert 0 <= error.position <= len(junk), (junk, error.position)


@pytest.mark.parametrize("form", FORMS)
def test_parse_raises_only_grammar_error_whatever_the_text(form):
    check_only_grammar_error(JUNK, form)


@pytest.mark.parametrize("form", ["row_value", "call_formula", "condition", "measure_line"])
def test_parse_raises_only_grammar_error_on_long_text(form):
    check_only_grammar_error(LONG_JUNK, form)


# ---------------------------------------------------------------- count_takes_nothing
@pytest.mark.parametrize(
    "line", ["count(account)", "count(*)", "count(1)", "count(distinct account)"]
)
def test_count_with_anything_in_its_brackets_is_count_takes_nothing(line):
    # Fix names count(), or count_distinct(x)
    error = raised(line, "measure_line")
    assert error.code == "count_takes_nothing"
    assert "count_distinct(" in error.fix


@pytest.mark.parametrize("line", ["count(account)", "count(distinct account)"])
def test_count_of_an_entity_names_count_distinct_of_that_entity_in_its_fix(line):
    # "For the number of different accounts write count_distinct(account)."
    assert "count_distinct(account)" in raised(line, "measure_line").fix


# ---------------------------------------------------------------- unknown_function
@pytest.mark.parametrize(
    "value",
    [
        "regexp_replace(name, 'a', 'b')",
        "ROUND(cost_usd, 2)",
        "try_cast(amount, 'integer')",
        "md5(name)",
        "current_time()",
    ],
)
def test_a_row_value_call_outside_the_closed_list_is_unknown_function(value):
    assert raised(value, "row_value").code == "unknown_function"


def test_unknown_function_in_a_row_value_lists_every_call_the_grammar_has_there():
    # "Anything else is the load error unknown_function, listing these names"
    fix = raised("regexp_replace(name, 'a', 'b')", "row_value").fix
    missing = [name for name in ROW_CALLS if not names_word(fix, name)]
    assert missing == []


def test_now_takes_no_arguments():
    assert raised("now(sent_at)", "row_value").code == "bad_call"


def test_try_cast_is_unknown_function_whose_fix_names_cast():
    # "try_cast gets the same error, whose fix names cast"
    error = raised("try_cast(amount, 'integer')", "row_value")
    assert error.code == "unknown_function"
    assert names_word(error.fix, "cast")


@pytest.mark.parametrize(
    "line", ["stddev(cost_usd)", "variance(cost_usd)", "Sum(cost_usd)", "total(cost_usd)"]
)
def test_an_aggregate_outside_the_measure_line_list_is_unknown_function(line):
    assert raised(line, "measure_line").code == "unknown_function"


@pytest.mark.parametrize("form", ["call_formula", "metric_line"])
@pytest.mark.parametrize("formula", ["stddev(sms_cost)", "cumsum(emails_sent)", "lag(emails_sent)"])
def test_a_formula_function_outside_the_grammar_is_unknown_function(formula, form):
    assert raised(formula, form).code == "unknown_function"


@pytest.mark.parametrize("line", ["ytd(emails_sent)", "previous(count())", "share(cost_usd)"])
def test_a_time_function_in_a_measure_line_is_unknown_function(line):
    # "A time function is never part of a measure line; it belongs to a metric or a call"; a
    # function the grammar does not have at that place is unknown_function
    assert raised(line, "measure_line").code == "unknown_function"


MEASURE_FUNCTIONS = [
    "count",
    "count_distinct",
    "sum",
    "avg",
    "min",
    "max",
    "median",
    "percentile",
    "last",
    "first",
]


def test_unknown_function_in_a_measure_line_lists_the_aggregates_a_measure_line_has():
    # Fix names "the functions it has at that place"
    fix = raised("stddev(cost_usd)", "measure_line").fix
    missing = [name for name in MEASURE_FUNCTIONS if not names_word(fix, name)]
    assert missing == []


def test_unknown_function_in_a_formula_lists_the_functions_a_formula_has():
    # Fix names "the functions it has at that place"
    fix = raised("stddev(sms_cost)", "call_formula").fix
    missing = [name for name in FORMULA_FUNCTIONS if not names_word(fix, name)]
    assert missing == []


@pytest.mark.parametrize(
    "formula", ["count_distinct(status)", "count_distinct(user.country)", "count_distinct(account)"]
)
def test_count_distinct_in_a_metric_file_is_unknown_function(formula):
    # A metric file cannot compose count_distinct(...)
    assert raised(formula, "metric_line").code == "unknown_function"


# ---------------------------------------------------------------- bad_call
BAD_CALLS = [
    "abs(x, y)",  # one row value
    "sqrt()",
    "power(x)",  # two row values
    "coalesce(x)",  # two or more
    "concat(x)",
    "nullif(x)",
    "nullif(a, b, c)",
    "replace(t, 'a')",  # three row values
    "substr(t)",  # then one or two
    "substr(t, 1, 2, 3)",
    "round(x, 1, 2)",
    "round(x, 2.5)",  # n a whole number
    "date_diff('day', a)",  # exactly three
    "date_diff('fortnight', a, b)",  # the unit minute to year
    "date_diff(day, a, b)",  # the unit in quotes
    "date_trunc('hour', created_at)",
    "date_trunc(month, created_at)",
    "date_trunc('month')",
    "date_add('decade', 1, created_at)",  # the unit minute to year
    "date_add('day', created_at)",
    "cast(amount, 'text')",
    "cast(amount)",
    "cast(amount, 'decimal(40,2)')",  # precision 1 to 38
    "cast(amount, 'decimal(5,6)')",  # scale 0 to the precision
    "if(x > 0, 1)",  # a condition, then two row values
    "if(x > 0, 1, 2, 3)",
]


@pytest.mark.parametrize("value", BAD_CALLS)
def test_a_closed_call_with_the_wrong_arguments_is_bad_call(value):
    # A wrong count, a wrong quoted word or a type is bad_call
    assert raised(value, "row_value").code == "bad_call"


@pytest.mark.parametrize(
    "value", ["date_trunc('hour', created_at)", "date_trunc(month, created_at)"]
)
def test_bad_call_on_date_trunc_names_the_grains_day_to_year_in_its_fix(value):
    fix = raised(value, "row_value").fix
    assert names_word(fix, "date_trunc")
    assert names_word(fix, "day") and names_word(fix, "year")


def test_bad_call_inside_a_measure_line_is_found_too():
    assert raised("sum(power(cost_usd))", "measure_line").code == "bad_call"


# ---------------------------------------------------------------- unknown_word
def test_not_additive_inside_a_line_is_unknown_word_whose_fix_names_allow():
    # ", Not additive" is unknown_word, whose fix names allow: leaving out sum
    error = raised("sum(cost_usd), not additive", "measure_line")
    assert error.code == "unknown_word"
    assert "allow" in error.fix


def test_sql_text_in_a_derived_value_is_unknown_word_whose_fix_names_if():
    error = raised("CASE WHEN plan = 'free' THEN 'free' ELSE 'paid' END", "row_value")
    assert error.code == "unknown_word"
    assert "if(" in error.fix


@pytest.mark.parametrize(
    "line",
    [
        "count() as usd where status = 'x'",  # where before as
        "count() by sent_at where status = 'x'",  # where before by
        "sum(cost_usd) as usd by paid_at",  # by before as
        "count() where a = 1 where b = 2",  # each at most once
        "count() as usd as eur",
    ],
)
def test_measure_line_suffixes_out_of_order_or_repeated_are_refused(line):
    # Where, then by, then as, each at most once.
    assert raised(line, "measure_line").code in PARSE_CODES


# ---------------------------------------------------------------- like_refused
@pytest.mark.parametrize(
    "condition, word",
    [
        ("name like 'X%'", "starts_with"),
        ("name like '%X'", "ends_with"),
        ("name like '%X%'", "contains"),
        ("name ilike 'X%'", "starts_with"),
        ("name not like '%X'", "ends_with"),
        ("name not ilike '%X%'", "contains"),
    ],
)
def test_like_is_like_refused_and_the_fix_names_the_text_word_the_pattern_says(condition, word):
    # 'X%' is starts_with 'X', '%X' is ends_with 'X', '%X%' is contains 'X'
    error = raised(condition, "condition")
    assert error.code == "like_refused"
    assert names_word(error.fix, word)


def test_like_with_any_other_pattern_names_the_three_text_words():
    error = raised("name like 'a_b'", "condition")
    assert error.code == "like_refused"
    assert all(names_word(error.fix, w) for w in ("contains", "starts_with", "ends_with"))


@pytest.mark.parametrize("form", ["condition", "measure_line", "for_entry"])
def test_like_is_refused_wherever_a_condition_is_read(form):
    text = {
        "condition": "name like 'X%'",
        "measure_line": "count() where name like 'X%'",
        "for_entry": "account with (users where name like 'X%') > 0",
    }[form]
    assert raised(text, form).code == "like_refused"


# ---------------------------------------------------------------- text_word_letter
@pytest.mark.parametrize(
    "condition",
    [
        "name contains 'straße'",
        "name starts_with 'ς'",
        "name ends_with 'Maß'",
    ],
)
def test_a_text_word_holding_a_letter_warehouses_fold_differently_is_text_word_letter(condition):
    # Fix names in (...)
    error = raised(condition, "condition")
    assert error.code == "text_word_letter"
    assert "in (" in error.fix


def test_the_same_letters_in_an_equality_are_not_refused():
    # the rule is about the text words, which ignore letter case; = compares exactly
    parse("name = 'straße'", "condition")


# ---------------------------------------------------------------- time_word
@pytest.mark.parametrize(
    "formula, fix_part",
    [
        ("emails_sent year to date", "ytd(emails_sent)"),
        ("emails_sent month to date", "mtd(emails_sent)"),
        ("emails_sent running total", "running(emails_sent)"),
        ("emails_sent last month", "previous("),
    ],
)
@pytest.mark.parametrize("form", ["call_formula", "metric_line"])
def test_english_time_words_after_a_name_are_time_word_naming_the_function(formula, fix_part, form):
    # "emails_sent year to date in any definition is the load error time_word, naming
    # ytd(emails_sent)"; ytd(..), mtd(..), previous(..), running(..)
    error = raised(formula, form)
    assert error.code == "time_word"
    assert fix_part in error.fix


# ---------------------------------------------------------------- unknown_unit
@pytest.mark.parametrize(
    "text, form",
    [
        ("sum(cost_usd) as dollars", "measure_line"),
        ("sum(cost_usd) as USD", "measure_line"),
        ("count() as percentage", "measure_line"),
        ("count() as abc", "measure_line"),
        ("emails_delivered / emails_sent as pct", "metric_line"),
    ],
)
def test_a_unit_that_is_not_a_word_or_a_lower_case_currency_code_is_unknown_unit(text, form):
    # Percent, ratio, count, number, or a lower-case ISO 4217 code
    assert raised(text, form).code == "unknown_unit"


@pytest.mark.parametrize(
    "unit", ["percent", "ratio", "count", "number", "usd", "eur", "gbp", "jpy"]
)
def test_each_accepted_unit_is_kept_on_the_measure_line(unit):
    assert parse(f"sum(cost_usd) as {unit}", "measure_line").unit == unit


# ---------------------------------------------------------------- key lines, arrows, routes
@pytest.mark.parametrize(
    "value",
    [
        "primary",
        "account",
        "primarily account",
        "primary account extra",
        "foreign user as",
        "foreign user owner",
        "foreign as owner",
        "foreign user as owner billing",
    ],
)
def test_a_key_value_that_does_not_read_kind_entity_as_role_is_bad_key_line(value):
    # "A key line's value must read <kind> <entity> or <kind> <entity> as <role>"
    assert raised(value, "key_line").code == "bad_key_line"


@pytest.mark.parametrize("columns", ["currency, rate_date", "currency,rate_date"])
def test_a_comma_between_the_columns_of_one_key_is_bad_key_line(columns):
    assert raised(columns, "key_columns").code == "bad_key_line"


@pytest.mark.parametrize(
    "key",
    [
        "user => account",
        "user <- account",
        "user - account",
        "user --> account",
        "user <=> account",
        "user > account",
        "user >? account",
        "user <> account",
    ],
)
def test_an_unknown_link_arrow_is_bad_arrow(key):
    error = raised(key, "link_key")
    assert error.code == "bad_arrow"
    assert "->?" in error.fix and "<->" in error.fix


@pytest.mark.parametrize(
    "key", ["email_sends => account", "email_sends <- account", "email_sends ->? account"]
)
def test_a_route_key_arrow_other_than_the_arrow_is_bad_arrow(key):
    assert raised(key, "route_key").code == "bad_arrow"


@pytest.mark.parametrize(
    "value", ["through any(user)", "through account.any(user)", "as any(user)"]
)
def test_a_route_value_naming_an_any_reading_is_route_names_any(value):
    # A route value "may never name an any() reading"
    assert raised(value, "route_value").code == "route_names_any"


# ---------------------------------------------------------------- names
@pytest.mark.parametrize("value", ["primary Account", "foreign user as Owner"])
def test_an_invented_name_breaking_the_name_rule_in_a_key_line_is_bad_name(value):
    # An entity or role name is lower-case letters, digits and _, starting with a letter; anything
    # else is bad_name
    assert raised(value, "key_line").code == "bad_name"


@pytest.mark.parametrize(
    "word", ["where", "by", "per", "with", "across", "count", "share", "month"]
)
def test_a_grammar_word_used_as_a_role_in_a_key_line_is_reserved_word(word):
    # The words of the grammar may not be used as a name: reserved_word
    assert raised(f"foreign user as {word}", "key_line").code == "reserved_word"


@pytest.mark.parametrize("word", ["where", "per", "count_distinct", "rolling", "week", "null"])
def test_a_grammar_word_used_as_an_entity_in_a_key_line_is_reserved_word(word):
    # Every function name and every grain word is reserved too
    assert raised(f"primary {word}", "key_line").code == "reserved_word"


@pytest.mark.parametrize("value", ["date_trunc('day', month)", "month", "lower(by)"])
def test_a_column_named_like_a_grammar_word_is_refused_unless_written_in_double_quotes(value):
    # A column whose name is a grammar word is written in double quotes inside a row expression (the
    # quoted form parses: test_grammar_parse_trees.py).
    raised(value, "row_value")


# ---------------------------------------------------------------- other refusals of the text
@pytest.mark.parametrize("value", ["null", "sum(null)"])
def test_null_alone_is_not_a_row_value(value):
    # Null "is not a row value on its own"
    form = "row_value" if value == "null" else "measure_line"
    raised(value, form)


@pytest.mark.parametrize("line", ["count_distinct(any(user))"])
def test_any_is_refused_inside_count_distinct(line):
    # any() is for by only
    raised(line, "measure_line")


@pytest.mark.parametrize(
    "formula", ["avg(sms_cost per any(user))", "sum(emails_sent per any(user))"]
)
def test_any_is_refused_as_a_per_target(formula):
    # Per any(user) is refused
    raised(formula, "call_formula")


@pytest.mark.parametrize(
    "formula",
    [
        "rolling(emails_sent, 0 days)",  # count: a whole number greater than 0
        "rolling(emails_sent, 1.5 days)",
        "rolling(emails_sent)",  # rolling needs a count and a unit
        "rolling(emails_sent, 7 fortnights)",
        "previous(emails_sent, 1 minute)",  # unit_of_time is day to year
        "conversion(sessions, orders per customer, within 0 days)",
        "conversion(sessions, orders per customer, within 7 seconds)",
        "conversion(sessions, orders)",
    ],
)
def test_a_time_count_or_unit_outside_the_grammar_is_refused(formula):
    raised(formula, "call_formula")


@pytest.mark.parametrize("keys", ["", "+ user", "user +", "user ++ shop", "user + shop + user"])
def test_conversion_needs_distinct_nonempty_matching_names(keys):
    raised(f"conversion(sessions, orders per {keys}, within 7 days)", "call_formula")


@pytest.mark.parametrize(
    "text, form",
    [
        ("percentile(latency_ms, 1.5)", "measure_line"),  # p a number from 0 to 1
        ("percentile(latency_ms)", "measure_line"),
        ("percentile(sms_cost, 2)", "call_formula"),
    ],
)
def test_a_percentile_needs_a_p_from_0_to_1(text, form):
    raised(text, form)


@pytest.mark.parametrize(
    "entry",
    [
        "account with sms_sent",  # a comparison and a number
        "account sms_sent > 1",
        "account with sms_sent > 'x'",  # a number
        "account with sms_sent > 1 over sometime",
    ],
)
def test_a_for_entry_not_in_its_form_is_refused(entry):
    raised(entry, "for_entry")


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
    (
        "account with users > 0 where country = 'US' over window",
        "account with (users where country = 'US') > 0 over window",
    ),
    (
        "account with sms_sent > 1 where segments = 2 over 2025-12",
        "account with (sms_sent where segments = 2) > 1 over 2025-12",
    ),
]


def squeezed(text: str) -> str:
    """The text with its white space taken out, so an entry is found however it is spaced."""
    return "".join(text.split())


@pytest.mark.parametrize("old, new", OLD_FOR_ENTRIES, ids=[old for old, _ in OLD_FOR_ENTRIES])
def test_a_for_entry_with_its_where_after_the_number_is_refused_and_the_fix_shows_it_rewritten(
    old, new
):
    error = raised(old, "for_entry")
    assert error.code in PARSE_CODES
    assert squeezed(new) in squeezed(error.fix)
    assert squeezed(old) not in squeezed(error.fix)


@pytest.mark.parametrize("old, new", OLD_FOR_ENTRIES, ids=[old for old, _ in OLD_FOR_ENTRIES])
def test_the_rewritten_for_entry_parses_with_its_where_and_its_scope(old, new):
    # what the fix shows is itself taken by the grammar, and keeps the where and the scope the old entry had
    tree = parse(new, "for_entry")
    assert tree.where is not None
    assert (tree.scope is not None) == (" over " in old)
    assert print_tree(parse(print_tree(tree), "for_entry")) == print_tree(tree)


# Brackets round a measure with no `where`, and the same entry without them
BRACKETS_WITH_NO_WHERE = [
    ("account with (users) > 0", "account with users > 0"),
    ("account with ( users ) > 0", "account with users > 0"),
    ("account with (users) = 0 over all time", "account with users = 0 over all time"),
    ("account with (users) > 0 over window", "account with users > 0 over window"),
    ("account with (sms_sent) > 1 over 2025-12", "account with sms_sent > 1 over 2025-12"),
]


@pytest.mark.parametrize(
    "bracketed, plain", BRACKETS_WITH_NO_WHERE, ids=[b for b, _ in BRACKETS_WITH_NO_WHERE]
)
def test_brackets_round_a_measure_with_no_where_are_refused_and_the_fix_shows_the_entry_without_them(
    bracketed, plain
):
    # "refused as the old spelling is": the grammar's error, whose fix shows the entry to write
    error = raised(bracketed, "for_entry")
    assert error.code in PARSE_CODES
    assert squeezed(plain) in squeezed(error.fix)
    assert squeezed(bracketed) not in squeezed(error.fix)


@pytest.mark.parametrize(
    "bracketed, plain", BRACKETS_WITH_NO_WHERE, ids=[b for b, _ in BRACKETS_WITH_NO_WHERE]
)
def test_the_entry_without_brackets_parses_with_no_where_and_prints_without_brackets(
    bracketed, plain
):
    # "one spelling for one meaning": what the fix shows is taken by the grammar, has no where, keeps the
    # scope, and is printed as it was written, never with the brackets
    tree = parse(plain, "for_entry")
    assert tree.where is None
    assert (tree.scope is not None) == (" over " in bracketed)
    assert "(" not in print_tree(tree)
    assert print_tree(parse(print_tree(tree), "for_entry")) == print_tree(tree)


def test_brackets_stay_the_spelling_of_a_measure_with_a_where():
    tree = parse("account with (users where country = 'US') > 0", "for_entry")
    assert tree.where is not None and "(" in print_tree(tree)


@pytest.mark.parametrize(
    "entry",
    [
        "account with (users where country = 'US' > 0",  # the bracket is never closed
        "account with users where country = 'US') > 0",  # or never opened
        "account with (users where) > 0",  # a where with no condition
        "account with (where country = 'US') > 0",  # no measure
        "account with (users where country = 'US')",  # no comparison and no number
    ],
)
def test_a_bracketed_for_entry_not_in_its_form_is_refused(entry):
    raised(entry, "for_entry")


@pytest.mark.parametrize(
    "entry",
    [
        "account with any(user) > 0",  # whether there is one, not how many
        "account with any(user where)",
        "account with any(user where country = 'US').role = 'admin'",
        "account with any(user).any(account).plan = 'pro'",
        "account with any()",
        "account with any(user).country",  # a name with no test
        "account with any(user).country = role",  # a value, not another column
        "account with any(user) or any(campaign)",
    ],
)
def test_an_entry_of_any_members_not_in_its_form_is_refused(entry):
    raised(entry, "call_for_entry")


@pytest.mark.parametrize(
    "entry, fix",
    [
        (
            "account with any(user).country = 'US' and any(user).role = 'admin'",
            "account with any(user where user.country = 'US' and user.role = 'admin') when",
        ),
        (
            "account with not (any(user).country = 'US' or any(user).role = 'admin') over window",
            "account with not any(user where user.country = 'US' or user.role = 'admin') over window",
        ),
        (
            "account with any(user).country = 'US' and any(campaign).name = 'x'",
            "write one entry for each member tested",
        ),
    ],
)
def test_two_tests_of_members_in_one_entry_are_refused_with_both_ways_to_write_them(entry, fix):
    error = raised(entry, "call_for_entry")
    assert "same member" in error.problem and fix in error.fix


@pytest.mark.parametrize("entry", ["account with any(user)", "account with not any(user).age > 3"])
def test_a_package_entry_counts_a_measure_and_takes_no_any(entry):
    error = raised(entry, "for_entry")
    assert "in a call only" in error.problem
    assert "account with (users where country = 'US') > 0" in error.fix


@pytest.mark.parametrize(
    "entry", ["emails_sent descending", "emails_sent desc asc", "emails_sent up"]
)
def test_an_order_entry_not_in_its_form_is_refused(entry):
    raised(entry, "order_entry")


@pytest.mark.parametrize(
    "condition",
    [
        "a in (b)",
        "a not in ('yes', b)",
        "a contains b",
        "a starts_with b",
        "a ends_with b",
        "a = any(b).c",
        "a = NULL",
        "a != null",
        "a = TRUE",
        "a = b + 1",
        "a + 1 > 2",
        "'x' = status",
    ],
)
def test_a_comparison_rejects_expressions_and_literal_left_operands(condition):
    raised(condition, "condition")


@pytest.mark.parametrize("op", ["=", "!=", "<", "<=", ">", ">="])
def test_column_comparisons_only_in_ordinary_conditions(op):
    condition = f'used {op} account."limit"'
    assert print_tree(parse(condition, "condition")) == f"used {op} account.limit"
    raised(condition, "row_condition")
    raised(f"region = :region and {condition}", "row_condition")


# ---------------------------------------------------------------- the depth bound
def chain(operators: int) -> str:
    """One name, then that many `+ name`: the tree folds one level deeper for each operator."""
    return "emails_sent" + " + emails_sent" * operators


@pytest.mark.parametrize("form", ["metric_line", "call_formula"])
def test_a_formula_folded_far_deeper_than_120_levels_is_unknown_word_naming_metrics_for_its_parts(
    form,
):
    # "parse refuses a text whose parsed tree is more than 120 nodes deep ..., with unknown_word and the
    # fix 'write it in shorter parts, and name the parts as metrics'"
    error = raised(chain(300), form)
    assert error.code == "unknown_word"
    assert names_word(error.fix, "metrics")


@pytest.mark.parametrize("form", ["metric_line", "call_formula"])
def test_a_chain_of_100_operators_is_within_the_bound_and_prints(form):
    # "so print_tree and check_formula raise nothing on any tree parse returns"
    tree = parse(chain(100), form)
    assert isinstance(print_tree(tree), str)


@pytest.mark.parametrize(
    "formula",
    ["at(sales)", "at(sales, market, store)", "rank(sales desc)", "dense_rank(sales asc)"],
)
def test_call_grouping_formula_round_trip(formula):
    assert print_tree(parse(formula, "call_formula")) == formula


@pytest.mark.parametrize("formula", ["at()", "rank(sales)", "dense_rank(sales sideways)"])
def test_malformed_grouping_call_has_its_own_form(formula):
    assert raised(formula, "call_formula").code == "bad_call"


def test_where_function_points_to_inline_filter():
    assert "(<measure> where <condition>)" in raised("where(sales, qty > 0)", "call_formula").fix


@pytest.mark.parametrize("form", ["reference", "call_formula"])
def test_a_name_of_more_than_120_steps_is_refused(form):
    write = "{}" if form == "reference" else "count_distinct({})"
    longest = write.format(".".join(["a"] * 120))
    assert print_tree(parse(longest, form)) == longest
    with pytest.raises(GrammarError) as refused:
        parse(write.format(".".join(["a"] * 121)), form)
    assert refused.value.code == "unknown_word" and "120 steps" in refused.value.problem
