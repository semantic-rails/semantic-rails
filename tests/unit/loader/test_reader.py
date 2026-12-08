"""The loader: the YAML reader and its line map."""

from __future__ import annotations

import re

import pytest

from semantic_rails.findings import LineMap, YamlText, read_yaml_text

CREDIT = "models/credit_balances_daily.yml"

# The map for Pigeon's models/credit_balances_daily.yml
CREDIT_LINES = {
    (): 1,
    ("table",): 1,
    ("keys",): 2,
    ("keys", "account_id"): 3,
    ("clocks",): 4,
    ("clocks", 0): 4,
    ("snapshot",): 5,
    ("snapshot", "of"): 5,
    ("snapshot", "every"): 5,
    ("measures",): 6,
    ("measures", "credit_balance"): 7,
}


def test_the_line_map_of_credit_balances_daily_is_the_one_the_reference_draws(pigeon_texts):
    read = read_yaml_text(pigeon_texts[CREDIT], file=CREDIT)
    assert dict(read.lines.lines) == CREDIT_LINES


def test_the_reader_returns_a_yaml_text_naming_its_file(pigeon_texts):
    read = read_yaml_text(pigeon_texts[CREDIT], file=CREDIT)
    assert isinstance(read, YamlText)
    assert read.file == CREDIT


def test_the_reader_gives_the_data_as_yaml_reads_it(pigeon_texts):
    read = read_yaml_text(pigeon_texts[CREDIT], file=CREDIT)
    assert read.data == {
        "table": "credit_balances_daily",
        "keys": {"account_id": "foreign account"},
        "clocks": ["balance_date"],
        "snapshot": {"of": "account", "every": "balance_date"},
        "measures": {"credit_balance": "last(balance_usd) as usd"},
    }


def test_every_pigeon_file_reads_with_no_finding(pigeon_texts):
    for path, text in pigeon_texts.items():
        assert read_yaml_text(text, file=path).findings == (), path


def test_every_pigeon_top_level_key_is_mapped_to_the_line_it_is_written_on(pigeon_texts, line_of):
    for path, text in pigeon_texts.items():
        read = read_yaml_text(text, file=path)
        assert read.lines.lines[()] == 1, path
        for key in read.data:
            assert read.lines.lines[(key,)] == line_of(text, f"{key}:"), (path, key)


def test_a_metric_long_form_key_is_mapped_to_its_own_line(pigeon_texts):
    read = read_yaml_text(pigeon_texts["metrics/balances.yml"], file="metrics/balances.yml")
    assert read.lines.lines[("avg_daily_balance",)] == 2
    assert read.lines.lines[("avg_daily_balance", "is")] == 3
    assert read.lines.lines[("avg_daily_balance", "description")] == 4


def test_a_graph_link_and_route_are_mapped_to_their_lines(pigeon_texts):
    read = read_yaml_text(pigeon_texts["graph.yml"], file="graph.yml")
    assert read.lines.lines[("links", "user -> account")] == 10
    assert read.lines.lines[("links", "campaign -> account")] == 11
    assert read.lines.lines[("routes", "email_sends -> account")] == 15


def test_each_item_of_a_flow_list_is_mapped_to_its_line(pigeon_texts):
    read = read_yaml_text(pigeon_texts["graph.yml"], file="graph.yml")
    assert [read.lines.lines[("entities", i)] for i in range(3)] == [1, 1, 1]


def test_each_item_of_a_block_list_is_mapped_to_its_own_line():
    read = read_yaml_text("table: t\nclocks:\n  - sent_at\n  - paid_at\n", file="models/t.yml")
    assert (read.lines.lines[("clocks", 0)], read.lines.lines[("clocks", 1)]) == (3, 4)


# ---------------------------------------------------------------- LineMap.line
@pytest.mark.parametrize(
    "loc, line",
    [
        ((), 1),
        (("measures", "credit_balance"), 7),
        (("measures", "credit_balance", "is"), 7),  # longest leading part the map holds
        (("snapshot", "gaps"), 5),
        (("keys", "account_id", "role"), 3),
        (("rollups", "r", "grain"), 1),  # nothing of it held: the document's line
    ],
    ids=[
        "document",
        "exact",
        "deeper than the map",
        "missing child",
        "below a key",
        "nothing held",
    ],
)
def test_line_map_gives_the_line_of_the_longest_leading_part_of_loc_it_holds(loc, line):
    assert LineMap(CREDIT_LINES).line(loc) == line


# ---------------------------------------------------------------- repeated_key
REPEATED = [
    ("top level", "table: a\nclocks: [sent_at]\ntable: b\n", 3, 1),
    ("inside a map", "table: a\nkeys:\n  user_id: primary user\n  user_id: foreign user\n", 4, 3),
    (
        "a measure",
        "table: a\nmeasures:\n  sent: count()\n  other: count()\n  sent: count()\n",
        5,
        3,
    ),
]


@pytest.mark.parametrize(
    "text, second, first", [r[1:] for r in REPEATED], ids=[r[0] for r in REPEATED]
)
def test_a_repeated_key_is_repeated_key_at_its_second_line(text, second, first):
    read = read_yaml_text(text, file="models/a.yml")
    assert [(f.code, f.file, f.line) for f in read.findings] == [
        ("repeated_key", "models/a.yml", second)
    ]


@pytest.mark.parametrize(
    "text, second, first", [r[1:] for r in REPEATED], ids=[r[0] for r in REPEATED]
)
def test_a_repeated_key_fix_names_the_first_line(text, second, first):
    (finding,) = read_yaml_text(text, file="models/a.yml").findings
    # the number as a whole word, so the first line 3 is not passed by a fix that holds 13 or 2023
    assert re.search(rf"(?<!\d){first}(?!\d)", finding.fix), finding.fix


def test_a_repeated_key_is_an_error():
    (finding,) = read_yaml_text("table: a\ntable: b\n", file="models/a.yml").findings
    assert finding.severity == "error"


# ---------------------------------------------------------------- yaml_unreadable
UNREADABLE = [
    ("a tab for indentation", "table: a\nkeys:\n\taccount_id: primary account\n"),
    ("an unclosed bracket", "table: a\nclocks: [sent_at\n"),
    ("an unclosed quote", "table: 'a\n"),
]


@pytest.mark.parametrize("text", [r[1] for r in UNREADABLE], ids=[r[0] for r in UNREADABLE])
def test_a_text_that_is_not_yaml_is_one_yaml_unreadable_finding_with_line_null(text):
    read = read_yaml_text(text, file="models/a.yml")
    assert [(f.code, f.severity, f.file, f.line) for f in read.findings] == [
        ("yaml_unreadable", "error", "models/a.yml", None)
    ]


@pytest.mark.parametrize("text", [r[1] for r in UNREADABLE], ids=[r[0] for r in UNREADABLE])
def test_a_text_that_is_not_yaml_has_data_none(text):
    assert read_yaml_text(text, file="models/a.yml").data is None


@pytest.mark.parametrize("text", [r[1] for r in UNREADABLE], ids=[r[0] for r in UNREADABLE])
def test_a_yaml_unreadable_finding_has_a_fix_and_no_pydantic_or_parser_wording(text, codes):
    (finding,) = read_yaml_text(text, file="models/a.yml").findings
    assert finding.fix.strip() and finding.problem.strip()
    for word in codes.pydantic_words:
        assert word not in finding.problem and word not in finding.fix


# ---------------------------------------------------------------- anchors, aliases and merge keys
NO_ANCHORS = [
    # (what, the text, the lines a finding may stand at, the line one must stand at)
    ("an anchor with no alias", "table: a\nclocks: &c [sent_at]\n", {2}, 2),
    ("an anchor and its alias", "table: a\nclocks: &c [sent_at]\ndimensions: *c\n", {2, 3}, 2),
    ("an alias with no anchor", "table: a\nclocks: [sent_at]\ndimensions: *c\n", {3}, 3),
    ("a merge key", "table: a\nkeys:\n  <<: {a_id: primary a}\n", {3}, 3),
]


@pytest.mark.parametrize(
    "text, lines, line", [r[1:] for r in NO_ANCHORS], ids=[r[0] for r in NO_ANCHORS]
)
def test_an_anchor_an_alias_or_a_merge_key_is_yaml_unreadable_at_its_line(text, lines, line):
    # "One is the load error `yaml_unreadable` at its line". With an anchor and its alias the anchor
    # comes first, so its line is held; a finding at the alias's line is taken beside it. An alias
    # alone is held at its own line
    read = read_yaml_text(text, file="models/a.yml")
    found = [(f.code, f.severity, f.file, f.line) for f in read.findings]
    assert found and all(f[:3] == ("yaml_unreadable", "error", "models/a.yml") for f in found), (
        found
    )
    assert {f[3] for f in found} <= lines and line in {f[3] for f in found}, found


@pytest.mark.parametrize("text", [r[1] for r in NO_ANCHORS], ids=[r[0] for r in NO_ANCHORS])
def test_the_fix_for_an_anchor_an_alias_or_a_merge_key_says_to_write_the_value_out(text):
    # 'With the fix "write the value out where it is used"'
    read = read_yaml_text(text, file="models/a.yml")
    assert all("write the value out where it is used" in f.fix.lower() for f in read.findings), [
        f.fix for f in read.findings
    ]


@pytest.mark.parametrize("text", [r[1] for r in NO_ANCHORS], ids=[r[0] for r in NO_ANCHORS])
def test_a_text_with_an_anchor_an_alias_or_a_merge_key_has_data_none(text):
    # "decided ... before anything is expanded": nothing of the file is handed on as data
    assert read_yaml_text(text, file="models/a.yml").data is None


@pytest.mark.parametrize(
    "text",
    [
        "description: Tom & Jerry *wild* <<x\n",
        "description: 'a &b *c << d'\n",
        'description: "&x *x"\n',
        "description: a # &x *x\n",
    ],
    ids=["plain text", "single quotes", "double quotes", "a comment"],
)
def test_an_ampersand_or_a_star_inside_a_value_or_a_comment_is_no_anchor(text):
    # "Decided on the file's tokens": the characters inside a value's text are no token
    read = read_yaml_text(text, file="models/a.yml")
    assert [f.code for f in read.findings] == []
    assert isinstance(read.data, dict) and read.data["description"].startswith(("Tom", "a", "&x"))


# ---------------------------------------------------------------- never raises
ODD_TEXTS = [
    "",
    "~",
    "null",
    "42",
    "'text'",
    "- a\n- b\n",
    "\x00\x01\x02",
    "a: &x [*x]\n",
    "!!python/object/apply:os.system ['true']\n",
    "[" * 200 + "]" * 200,
    "{" * 50,
    "key: value\n" * 3,
    "? complex\n: key\n",
    "a: b: c\n",
    "%YAML 9.9\n---\na: 1\n",
    "---\na: 1\n---\nb: 2\n",
    "﻿a: 1\n",
    "a: 1\r\nb: 2\r\n",
    "\t",
    ": \n",
]


@pytest.mark.parametrize("text", ODD_TEXTS, ids=range(len(ODD_TEXTS)))
def test_the_reader_never_raises(text):
    assert isinstance(read_yaml_text(text, file="models/a.yml"), YamlText)


@pytest.mark.parametrize("text", ODD_TEXTS, ids=range(len(ODD_TEXTS)))
def test_data_none_from_a_text_that_is_not_empty_comes_with_yaml_unreadable(text):
    read = read_yaml_text(text, file="models/a.yml")
    if read.data is None and text.strip() not in ("", "~", "null"):
        assert "yaml_unreadable" in [f.code for f in read.findings]


def test_the_reader_never_runs_a_python_tag():
    read = read_yaml_text("!!python/object/apply:os.system ['true']\n", file="models/a.yml")
    assert not callable(read.data)
    assert read.data is None or isinstance(read.data, (str, list, dict))
