"""render_text: the two lists a catalog's text prints on a measure's and a metric's entry
(render_text.py).

Rules held:
- A measure's entry and a metric's entry each print one line that opens `Group by:` and one that opens
  `Clocks:`; an entry of the other five kinds prints neither.
- The `Group by:` line holds every name of the entry's `dimensions`, in the list's order, and the `Clocks:`
  line every name of its `clocks`; each entry's lines hold its own names and not another entry's.
- An empty list prints "none" after its opener.
- The lines are in the text however it is asked for: `include` and `verbose` change nothing for a
  catalog."""

from __future__ import annotations

import pytest

from semantic_rails.render_text import render_text
from semantic_rails.reports import Catalog

GROUP_BY, CLOCKS = "Group by:", "Clocks:"

SMS_SENT = {
    "name": "sms_sent",
    "kind": "measure",
    "description": None,
    "tags": [],
    "class": "event_count",
    "allows": [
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
    ],
    "may_be_added_up": {"across_groups": True, "across_periods": True},
    "clocks": ["sent_at"],
    "entities": {"account": "own key"},
    "dimensions": [
        "account.account_name",
        "account.plan",
        "account.region",
        "billing.country",
        "billing.role",
        "owner.country",
        "owner.role",
        "segments",
    ],
    "cannot_reach": [],
}
SMS_PER_ACCOUNT = {
    "name": "sms_per_account",
    "kind": "metric",
    "description": None,
    "tags": [],
    "dimensions": ["account.account_name", "account.plan", "account.region"],
    "clocks": ["created_at", "sent_at"],
    "cannot_reach": [],
}
OTHER_KINDS = [
    {"name": name, "kind": kind, "description": None, "tags": [], "cannot_reach": []}
    for name, kind in [
        ("status", "dimension"),
        ("account.plan", "attribute"),
        ("account", "entity"),
        ("owner", "role"),
        ("sent_at", "clock"),
    ]
]


def catalog_of(*entries: dict) -> Catalog:
    return Catalog.model_validate(
        {
            "package": "pigeon",
            "revision": "<revision>",
            "entries": list(entries),
            "total": len(entries),
            "refusal": None,
        }
    )


def lines_opening(text: str, opener: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip().startswith(opener)]


def after(line: str, opener: str) -> str:
    return line[len(opener) :].strip()


def in_order(names: list[str], line: str) -> bool:
    places = [line.find(name) for name in names]
    return -1 not in places and places == sorted(places)


def test_a_measures_entry_prints_one_group_by_line_and_one_clocks_line(ex):
    j = ex.catalog_1_3()
    (entry,) = j["entries"]
    text = render_text(Catalog.model_validate(j))
    (group_by,) = lines_opening(text, GROUP_BY)
    (clocks,) = lines_opening(text, CLOCKS)
    assert in_order(entry["dimensions"], after(group_by, GROUP_BY))
    assert in_order(entry["clocks"], after(clocks, CLOCKS))


def test_a_metrics_entry_prints_both_lines_too():
    text = render_text(catalog_of(SMS_PER_ACCOUNT))
    (group_by,) = lines_opening(text, GROUP_BY)
    (clocks,) = lines_opening(text, CLOCKS)
    assert in_order(SMS_PER_ACCOUNT["dimensions"], after(group_by, GROUP_BY))
    assert in_order(["created_at", "sent_at"], after(clocks, CLOCKS))


def test_every_measures_and_metrics_entry_prints_its_own_two_lines(ex):
    # "on every measure's and metric's entry": three such entries in the catalog's order, among five others
    (emails_sent,) = ex.catalog_1_3()["entries"]
    text = render_text(catalog_of(emails_sent, SMS_SENT, SMS_PER_ACCOUNT, *OTHER_KINDS))
    group_by, clocks = lines_opening(text, GROUP_BY), lines_opening(text, CLOCKS)
    assert (len(group_by), len(clocks)) == (3, 3)
    for line, entry in zip(group_by, (emails_sent, SMS_SENT, SMS_PER_ACCOUNT), strict=False):
        assert in_order(entry["dimensions"], after(line, GROUP_BY)), entry["name"]
    assert "segments" not in group_by[0] and "status" not in group_by[1]
    assert "owner.country" not in group_by[2]
    for line, entry in zip(clocks, (emails_sent, SMS_SENT, SMS_PER_ACCOUNT), strict=False):
        assert in_order(entry["clocks"], after(line, CLOCKS)), entry["name"]
    assert "created_at" not in clocks[0] + clocks[1]


def test_an_entry_of_the_other_five_kinds_prints_neither_line():
    text = render_text(catalog_of(*OTHER_KINDS))
    assert lines_opening(text, GROUP_BY) == [] and lines_opening(text, CLOCKS) == []


@pytest.mark.parametrize("entry", [SMS_SENT, SMS_PER_ACCOUNT], ids=["a measure", "a metric"])
def test_an_empty_list_prints_none(entry):
    # 'An empty list prints "none"': credit_balance has no dimension of its own table; a metric over
    # two tables may share none, and a clock may be hidden
    text = render_text(catalog_of(dict(entry, dimensions=[], clocks=[])))
    (group_by,) = lines_opening(text, GROUP_BY)
    (clocks,) = lines_opening(text, CLOCKS)
    assert after(group_by, GROUP_BY).rstrip(".") == "none"
    assert after(clocks, CLOCKS).rstrip(".") == "none"


def test_one_empty_list_prints_none_and_the_other_its_names():
    text = render_text(catalog_of(dict(SMS_SENT, dimensions=[])))
    (group_by,) = lines_opening(text, GROUP_BY)
    (clocks,) = lines_opening(text, CLOCKS)
    assert after(group_by, GROUP_BY).rstrip(".") == "none"
    assert "sent_at" in clocks and "none" not in clocks


def test_the_two_lines_are_in_the_text_however_it_is_asked_for(ex):
    # For a `Catalog`, `include` and `verbose` "change nothing"
    result = Catalog.model_validate(ex.catalog_1_3())
    for text in (
        render_text(result, verbose=True),
        render_text(result, include=("definitions", "lineage", "sql")),
    ):
        assert len(lines_opening(text, GROUP_BY)) == 1 and len(lines_opening(text, CLOCKS)) == 1
