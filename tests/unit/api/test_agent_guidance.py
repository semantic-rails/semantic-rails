"""What the two servers tell an agent before it writes a package or a call, and that it holds."""

from __future__ import annotations

import pytest

from semantic_rails.architect_mcp._cards import START, TOPICS
from semantic_rails.query_mcp._tools import CALL_PROPERTIES, QUERY_DESCRIPTION


def _words(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize(
    ("key", "said"),
    [
        ("show", ["in this order", "used only to group", "every row stays"]),
        ("where", ["contains, starts_with, ends_with ignore case", "no like, ilike"]),
        ("include_empty", ["members with no rows", "counts and sums 0", "averages blank"]),
        ("for", ["account with sms_sent > 1", "account with any(user)"]),
        ("metrics", ["count_distinct(dim)", "rank(a desc)", "at(a, key)", '{"n": "formula"}']),
    ],
)
def test_a_call_key_says_what_it_can_do_within_the_listings_limit(key, said):
    description = CALL_PROPERTIES[key]["description"]
    assert [words for words in said if words not in description] == []
    assert len(description) <= 80


def test_the_keys_keep_their_types():
    texts = {"type": "array", "items": {"type": "string"}}
    for key in ("show", "where"):
        assert {k: v for k, v in CALL_PROPERTIES[key].items() if k != "description"} == texts
    names, formulas = CALL_PROPERTIES["metrics"]["items"]["anyOf"]
    assert names == {"type": "string"}
    assert formulas == {"type": "object", "additionalProperties": {"type": "string"}}
    assert len(QUERY_DESCRIPTION) <= 300


@pytest.mark.parametrize(
    ("topic", "said"),
    [
        ("models", "every column with one value per key"),
        ("models", "belongs to no entity"),
        ("models", "Keep the sibling for row measures"),
        ("models", "min and max of a dimension, never its sum or avg"),
        ("models", "say what a row is, how fresh and complete the table is"),
        ("graph", "with concat, substr, trim or if"),
        ("graph", 'source_column="account_ref", suggest_links=true'),
        ("graph", "`a <-> b:` only when both sides repeat"),
        ("check", "stranded_sibling_dimensions"),
        ("query", "there is no like or ilike"),
        ("query", "include_empty: true with by adds the members of by's entity"),
        ("query", "count_distinct(<dimension>), min(<dimension>) and max(<dimension>)"),
    ],
)
def test_a_card_gives_the_advice(topic, said):
    assert said in _words(TOPICS[topic])


def test_the_start_card_asks_for_whole_lookups_and_the_cards_keep_their_sizes():
    assert "holds every lookup attribute" in START
    assert len(START) <= 1500
    assert {topic: len(card) for topic, card in TOPICS.items() if len(card) > 4000} == {}


@pytest.fixture
def ask(pigeon_load):
    from semantic_rails import query

    def verdict(call):
        out = query(pigeon_load.package, {**call, "dry_run": True})
        return str(out.verdict), str(out.reason)

    return verdict


@pytest.mark.parametrize(
    ("call", "verdict"),
    [
        ({"metrics": ["emails_sent", {"n": "count_distinct(status)"}]}, "composed"),
        ({"metrics": ["emails_sent", {"n": "rank(emails_sent desc)"}], "by": ["user"]}, "composed"),
        ({"metrics": ["emails_sent"], "where": ["status starts_with 'DELIV'"]}, "defined"),
        ({"metrics": ["emails_sent"], "where": ["status like 'deliv%'"]}, "invalid_request"),
        ({"metrics": ["accounts", {"n": "max(plan)"}]}, "composed"),
        ({"metrics": ["accounts", {"n": "sum(plan)"}]}, "not_available"),
        (
            {"metrics": ["emails_sent"], "by": ["user", "status"], "show": ["emails_sent"]},
            "defined",
        ),
    ],
)
def test_the_engine_does_what_the_descriptions_say(ask, call, verdict):
    assert ask(call)[0] == verdict
