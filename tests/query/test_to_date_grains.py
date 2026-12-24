"""`ytd`, `qtd` and `mtd` start again on the first day of each year, quarter or month, so they answer
by a period in which that day can only come first: by day, by month, and by a quarter or a year where
their own unit is at least as long. By any other period the call is refused and offers the same
question by day.

One loaf was sold on every day from 1 October 2024 to 30 June 2025, so a total is a number of days.
"""

import datetime as dt

import pytest

from semantic_rails import query

FIRST, DAYS = dt.date(2024, 10, 1), 273
MODELS = {
    "loaves": """\
table: loaves
keys: {loaf_id: primary loaf}
clocks: [sold_on]
measures:
  loaves: count()
  counted: {is: count(), allow: [sum, ytd, qtd, mtd, previous]}
"""
}
TABLES = {
    "loaves": (
        [("loaf_id", "int"), ("sold_on", "date")],
        [(n + 1, str(FIRST + dt.timedelta(days=n))) for n in range(DAYS)],
    )
}


@pytest.fixture(scope="module")
def ask(verifier_warehouse):
    package = verifier_warehouse.build(
        graph="entities: [loaf]\n",
        models=MODELS,
        tables=TABLES,
        metrics="loaves_ytd: ytd(loaves)\n",
    )

    def reply(metric, grain, start="2025-01-01", end="2025-06-30"):
        call = {"metrics": [metric], "time": {"from": start, "to": end, "grain": grain}}
        return query(package, call, connection=verifier_warehouse.connection)

    return reply


def _sold(function, last):
    """The loaves from the first day of the year, quarter or month of `last` to `last`."""
    month = {"ytd": 1, "qtd": last.month - (last.month - 1) % 3, "mtd": last.month}[function]
    return (last - max(dt.date(last.year, month, 1), FIRST)).days + 1


def _refused(result, subject):
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        subject,
    )
    assert (result.rows, result.sql) == (None, None)
    assert [i.send for i in result.instead] == [{"time": {"grain": "day"}}]


@pytest.mark.parametrize(
    "function, grain",
    [
        ("ytd", "week"),
        ("qtd", "week"),
        ("mtd", "week"),
        ("mtd", "quarter"),
        ("mtd", "year"),
        ("qtd", "year"),
    ],
)
def test_a_period_that_can_hold_the_first_day_inside_is_refused(ask, function, grain):
    total = {"total": f"{function}(loaves)"}
    result = ask(total, grain)
    _refused(result, f"{function}(loaves)")
    unit = {"ytd": "year", "qtd": "quarter", "mtd": "month"}[function]
    assert result.message == (
        f"{function}() starts again with each {unit}, which is not a whole number of the call's "
        f"{grain}s."
    )
    # What the refusal offers answers.
    offered = ask(total, result.instead[0].send["time"]["grain"], start="2025-06-29")
    assert [n for _, n in offered.rows] == [_sold(function, dt.date(2025, 6, d)) for d in (29, 30)]


@pytest.mark.parametrize(
    "metric, subject",
    [
        ("loaves_ytd", "ytd(loaves)"),
        ({"x": "previous(ytd(loaves))"}, "ytd(loaves)"),
        ({"x": "previous(qtd(loaves), 1 week)"}, "qtd(loaves)"),
        ({"x": "previous(loaves_ytd)"}, "ytd(loaves)"),
        ({"x": "mtd(loaves) / loaves"}, "mtd(loaves)"),
    ],
    ids=str,
)
def test_it_is_refused_by_week_inside_a_metric_and_another_form(ask, metric, subject):
    _refused(ask(metric, "week"), subject)
    assert ask(metric, "day").rows


@pytest.mark.parametrize("function", ["ytd", "qtd", "mtd"])
def test_by_day_it_starts_on_the_first_day(ask, function):
    result = ask({"total": f"{function}(loaves)"}, "day", "2024-12-30", "2025-02-02")
    days = [dt.date(2024, 12, 30) + dt.timedelta(days=n) for n in range(35)]
    assert [[str(day), n] for day, n in result.rows] == [[str(d), _sold(function, d)] for d in days]


@pytest.mark.parametrize(
    "function, grain",
    [("ytd", "month"), ("qtd", "month"), ("mtd", "month"), ("ytd", "quarter"), ("qtd", "quarter")],
)
def test_by_a_period_that_divides_its_unit_it_ends_with_the_period(ask, function, grain):
    result = ask({"total": f"{function}(loaves)"}, grain)
    months = range(1, 7) if grain == "month" else (3, 6)
    last_days = [dt.date(2025, m + 1, 1) - dt.timedelta(days=1) for m in months]
    assert [n for _, n in result.rows] == [_sold(function, last) for last in last_days]


def test_by_year_the_year_to_date_is_the_year(ask):
    assert [n for _, n in ask({"total": "ytd(loaves)"}, "year", end="2025-12-31").rows] == [181]


def test_another_refusal_offers_no_total_that_would_be_refused_too(ask):
    def offered(grain):
        result = ask({"x": "running(counted)"}, grain)
        assert (result.verdict, result.reason) == ("not_available", "forbidden_by_rule")
        formulas = [next(iter(i.send["metrics"][0].values())) for i in result.instead[1:]]
        return {f for f in formulas if f.split("(")[0] in ("ytd", "qtd", "mtd")}

    assert offered("day") == {"ytd(counted)", "qtd(counted)", "mtd(counted)"}
    assert offered("week") == set()
    assert offered("quarter") == {"ytd(counted)", "qtd(counted)"}
