"""Metrics that name the one below them twice: what the loader says of the topmost, and how long
it takes.

Opened all the way down, such a metric doubles with each level. A refusal costs no more for that, and
it offers each form once."""

from __future__ import annotations

import time

import pytest

ACCOUNTS = """\
table: accounts
keys: {id: primary account}
measures: {accounts: count(), spent: sum(amount), rate: avg(score)}
"""
RATE_FORMS = ["rate (rate as defined)"] + [
    f"{stat}(rate{per})"
    for stat in ("avg", "max", "min", "median")
    for per in ("", " per day", " per account")
]
# The lowest metric, the topmost one, and the code and the start of what is said of that one.
REFUSED = {
    "a product": ("rate", "{} * accounts", "forbidden_by_rule", "m{} * accounts multiplies"),
    "a statistic of a statistic": (
        "accounts",
        "max(avg({} per account) per day)",
        "forbidden_by_rule",
        "max() runs over another statistic",
    ),
    "a statistic of a time function": (
        "accounts",
        "avg(ytd({}) per account)",
        "unsupported",
        "avg() runs over a time function",
    ),
    "a sum of quotients": (
        "spent / accounts",
        "sum({} per account)",
        "forbidden_by_rule",
        "A quotient of two values",
    ),
    "a window of a statistic": (
        "avg(accounts per account)",
        "ytd({})",
        "forbidden_by_rule",
        "ytd(m{}) would add up",
    ),
}


def files(lowest: str, top: str, levels: int, each: str = "+") -> dict[str, str]:
    lines = [f"m0: {lowest}"]
    lines += [f"m{i}: m{i - 1} {each} m{i - 1}" for i in range(1, levels + 1)]
    lines.append(f"top: {top.format(f'm{levels}')}")
    return {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": "entities: [account]\n",
        "models/accounts.yml": ACCOUNTS,
        "metrics/all.yml": "\n".join(lines) + "\n",
    }


@pytest.mark.parametrize("name", REFUSED)
def test_a_refusal_does_not_cost_twice_as_much_for_each_level(name, load, show):
    lowest, top, code, problem = REFUSED[name]
    started = time.process_time()
    result = load(files(lowest, top, 14))
    assert time.process_time() - started < 0.5
    found = result.findings[-1]
    assert (found.code, found.file, found.line) == (code, "metrics/all.yml", 16), show(result)
    assert found.problem.startswith(problem.format(14)), show(result)
    assert len(found.fix) < 1000


@pytest.mark.parametrize("each", ["+", "*"])
@pytest.mark.parametrize("levels", [0, 1, 4, 12])
def test_a_refusal_offers_each_form_once(each, levels, load):
    [*_, found] = load(files("rate", "{} * accounts", levels, each)).findings
    assert found.fix == "; or ".join(f"top: {form}" for form in RATE_FORMS)


def test_the_inner_statistic_is_offered_while_it_is_short(load):
    def fix(levels):
        top = "max(avg({} per account) per day)"
        return load(files("accounts", top, levels)).findings[-1].fix

    inner = "top: avg(accounts + accounts + (accounts + accounts) per account); or "
    assert fix(2).startswith(inner)
    assert fix(12) == fix(2).removeprefix(inner)
