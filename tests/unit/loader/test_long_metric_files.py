"""A long metrics file whose `for:` entries lead into a loop loads in time in step with its length,
and every finding is as in a short one."""

from __future__ import annotations

import time

import pytest

ACCOUNTS = """\
table: accounts
keys: {id: primary account}
measures: {accounts: count(), spent: sum(amount)}
"""


def files(metrics: str) -> dict[str, str]:
    return {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": "entities: [account]\n",
        "models/accounts.yml": ACCOUNTS,
        "metrics/all.yml": metrics,
    }


def chain(length: int) -> str:
    """`length` metrics, each of which names the next, and a last one that names itself."""
    named = "".join(f"m{i}: m{i + 1} / accounts\n" for i in range(length))
    return f"{named}m{length}: m{length} / accounts\n"


def ring(length: int) -> str:
    """`length` metrics, each of which names the next, and the last one the first."""
    return "".join(f"m{i}: m{(i + 1) % length} / accounts\n" for i in range(length))


def one_entry_each(length: int) -> str:
    """Metrics with one `for:` entry each, which all lead through one chain into its loop."""
    return chain(length) + "".join(
        f"x{i}: {{is: accounts / spent, for: [account with m0 > 1]}}\n" for i in range(length)
    )


def one_metric(length: int) -> str:
    """One metric with a `for:` entry for each metric of one loop."""
    entries = "".join(f"  - account with m{i} > 1\n" for i in range(length))
    return f"{ring(length)}x:\n  is: accounts / spent\n  for:\n{entries}"


def found(result) -> list[tuple[str, str, int | None, str]]:
    return [(f.code, f.file, f.line, f.problem) for f in result.findings]


def through(length: int) -> str:
    """What is said of a formula that names m0, which leads to m<length - 1> and round again."""
    names = " and ".join(f"m{i}" for i in range(length))
    return f"The metrics {names} name each other in a loop."


@pytest.mark.parametrize("length", [1, 3, 800])
def test_entries_that_lead_through_one_chain_into_a_loop(length, load):
    started = time.process_time()
    result = load(files(one_entry_each(length)))
    assert time.process_time() - started < 2
    assert found(result) == [
        ("metric_cycle", "metrics/all.yml", length + 1, through(1).replace("m0", f"m{length}")),
        *(
            ("unknown_name", "metrics/all.yml", length + 2 + i, through(length + 1))
            for i in range(length)
        ),
    ]


@pytest.mark.parametrize("length", [2, 3, 2500])
def test_entries_of_one_metric_that_name_a_loop(length, load):
    started = time.process_time()
    result = load(files(one_metric(length)))
    assert time.process_time() - started < 2
    names = ", ".join(sorted(f"m{i}" for i in range(length)))
    assert found(result) == [
        ("metric_cycle", "metrics/all.yml", 1, f"The metrics {names} name each other in a loop."),
        ("unknown_name", "metrics/all.yml", length + 1, through(length)),
    ]


def test_each_metric_of_several_loops_is_told_of_its_own(load, show):
    """Three loops, metrics that lead into them by other metrics, and one that leads into two."""
    result = load(
        files(
            "a: b + accounts\nb: a + accounts\nc: c / 2\nto_a: accounts + b\nto_c: accounts + c\n"
            "both: to_c + to_a\nd: accounts + e\ne: to_c + d\nsound: accounts / spent\n"
        )
    )
    assert [(f.code, f.line, f.fix) for f in result.findings] == [
        ("metric_cycle", 1, "break the loop b -> a -> b: define one of them by measures only"),
        ("metric_cycle", 3, "break the loop c -> c: define one of them by measures only"),
    ], show(result)


def test_a_metric_on_the_line_of_one_at_fault_is_still_left_out_of_the_census(load, show):
    """Two metrics on one line: what the first has no way to is not reported twice at that line."""
    texts = files("{by_page: avg(accounts per page), spent_by_page: avg(spent per page)}\n")
    texts["graph.yml"] = "entities: [account, page]\n"
    result = load(texts)
    assert [(f.code, f.line) for f in result.findings if f.severity == "error"] == [
        ("no_way", 1)
    ], show(result)
