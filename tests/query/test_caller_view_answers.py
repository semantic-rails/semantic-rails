"""An answered reply names no definition the view hides, unless the call wrote it.

Every kind of answer is asked on a small package under each name a view can hide, with either
value of `hidden_as`. The package spells each definition, table and column in a way of its own, and
none as a word of the engine's sentences, so a hidden name found in a reply is that definition.

- The typed reply, its text, its SQL, and the file and report of an export hold none.
- A column made by `any()` is named as the call wrote it when its long form would name one, and
  `order`, `show` and `share` take that name. The long form is a hidden name the call wrote.
- The metric a composed column is the same as is one the caller may use.
- With no view, or with a view that hides no step of the way, the column keeps its long form.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from semantic_rails import CallerView, export, query, render_text
from semantic_rails._hidden import defined_names, hidden_names

pytestmark = pytest.mark.usefixtures("files_kept_open")

GRAPH = """\
entities: [stable, rider, horse, saddle]
links:
  rider -> stable: rider_rows
  horse -> rider: horse_rows
  horse -> saddle: horse_rows
  saddle -> stable: saddle_rows
routes:
  horse_rows -> stable: through rider
"""
MODELS = {
    "stable_rows": """\
table: t_stables
keys:
  stable_key: primary stable
  head_key: foreign rider as trainer
clocks: [built_at]
dimensions: [county]
measures:
  stabling: count()
""",
    "rider_rows": """\
table: t_riders
keys:
  rider_key: primary rider
  home_key: foreign stable
clocks: [enrolled_at]
dimensions: [nation, grade]
measures:
  riding: count()
  juniors: count() where grade = 'junior'
""",
    "badge_rows": """\
table: t_badges
keys:
  badge_rider: unique rider
valid: [worn_from, worn_to]
dimensions: [badge]
""",
    "horse_rows": """\
table: t_horses
keys:
  horse_key: primary horse
  jockey_key: foreign rider
  tack_key: foreign saddle
clocks: [foaled_at, raced_at]
dimensions: [breed]
measures:
  racing: count()
  winnings: sum(purse) as usd
  retired: count() by raced_at
  mounted: count_distinct(rider) by foaled_at
  lodged: count_distinct(stable) by foaled_at
""",
    "saddle_rows": """\
table: t_saddles
keys:
  saddle_key: primary saddle
  depot_key: foreign stable
dimensions: [leather]
""",
    "weigh_rows": """\
table: t_weighings
keys:
  weighed_horse: foreign horse
clocks: [weighed_on]
snapshot: {of: horse, every: weighed_on}
measures:
  mass: last(kilos)
""",
}
METRICS = """\
purse_each: winnings / racing
purse_twin: winnings / racing
mounts_per_rider: racing / riding
"""


def _at(day: str) -> str:
    return f"{day} 00:00:00"


TABLES: dict[str, Any] = {
    "t_stables": (
        [
            ("stable_key", "int"),
            ("head_key", "int?"),
            ("built_at", "timestamp?"),
            ("county", "text?"),
        ],
        [
            [1, 10, _at("2025-01-05"), "kent"],
            [2, 12, None, None],
            [3, None, _at("2025-03-01"), "x"],
        ],
    ),
    "t_riders": (
        [
            ("rider_key", "int"),
            ("home_key", "int?"),
            ("enrolled_at", "timestamp?"),
            ("nation", "text?"),
            ("grade", "text"),
        ],
        [
            [10, 1, _at("2026-01-03"), "no", "junior"],
            [11, 1, _at("2026-02-03"), "pe", "senior"],
            [12, 2, None, None, "junior"],
            [13, None, _at("2026-02-09"), "no", "senior"],
        ],
    ),
    "t_badges": (
        [
            ("badge_rider", "int"),
            ("worn_from", "timestamp"),
            ("worn_to", "timestamp?"),
            ("badge", "text"),
        ],
        [
            [10, _at("2025-01-01"), _at("2026-02-01"), "tin"],
            [10, _at("2026-02-01"), None, "gold"],
            [12, _at("2025-01-01"), None, "iron"],
        ],
    ),
    "t_horses": (
        [
            ("horse_key", "int"),
            ("jockey_key", "int?"),
            ("tack_key", "int?"),
            ("foaled_at", "timestamp"),
            ("raced_at", "timestamp?"),
            ("breed", "text"),
            ("purse", "int?"),
        ],
        [
            [100, 10, 1, _at("2026-01-06"), _at("2026-02-06"), "arab", 5],
            [101, 12, 1, _at("2026-01-07"), None, "shire", 7],
            [102, 10, 2, _at("2026-02-07"), _at("2026-02-09"), "arab", None],
            [103, None, 9, _at("2026-02-08"), _at("2026-03-09"), "shire", 2],
        ],
    ),
    "t_saddles": (
        [("saddle_key", "int"), ("depot_key", "int?"), ("leather", "text")],
        [[1, 2, "calf"], [2, None, "ox"]],
    ),
    "t_weighings": (
        [("weighed_horse", "int"), ("weighed_on", "date"), ("kilos", "int")],
        [[100, "2026-01-31", 410], [100, "2026-02-28", 415], [101, "2026-02-28", 600]],
    ),
}

WINDOW = {"from": "2026-01", "to": "2026-03"}
MONTHS = {"grain": "month", "clock": "foaled_at", **WINDOW}
CALLS: dict[str, dict[str, Any]] = {
    "a_measure": {"metrics": ["stabling"]},
    "a_window": {"metrics": ["riding"], "time": WINDOW},
    "a_dimension": {"metrics": ["riding"], "by": ["nation"]},
    "an_entity": {"metrics": ["riding"], "by": ["stable"]},
    "an_attribute": {"metrics": ["riding"], "by": ["stable.county"]},
    "the_package_s_way": {"metrics": ["retired"], "by": ["stable.county"]},
    "a_way_it_writes": {"metrics": ["retired"], "by": ["saddle.stable.county"]},
    "a_role": {"metrics": ["stabling"], "by": ["trainer.nation"]},
    "a_dated_lookup": {"metrics": ["riding"], "by": ["rider.badge"], "time": {"grain": "month"}},
    "a_dated_lookup_with_no_time": {"metrics": ["riding"], "by": ["rider.badge"]},
    "a_lookup_at_each_row_s_date": {"metrics": ["retired"], "by": ["rider.badge"]},
    "a_measure_of_an_entity": {"metrics": ["mounted"], "by": ["breed"]},
    "a_measure_of_an_entity_reached_two_ways": {"metrics": ["lodged"], "by": ["breed"]},
    "a_way_with_no_default": {"metrics": ["mass"], "by": ["horse.rider.stable.county"]},
    "many_members": {"metrics": ["stabling"], "by": ["any(rider).nation"]},
    "many_members_by_time": {
        "metrics": ["stabling"],
        "by": ["any(rider).nation"],
        "time": {"grain": "year"},
        "order": ["any(rider).nation desc"],
    },
    "many_members_shown": {
        "metrics": ["stabling", {"part": "share(stabling across any(rider).nation)"}],
        "by": ["any(rider).nation"],
        "show": ["part", "any(rider).nation"],
        "limit": 1,
    },
    "many_members_twice_over": {"metrics": ["stabling"], "by": ["any(rider).any(horse).breed"]},
    "a_metric": {"metrics": ["purse_each"], "time": MONTHS},
    "a_metric_of_two_tables": {"metrics": ["mounts_per_rider"], "time": MONTHS},
    "a_composed_metric": {"metrics": [{"made": "winnings / racing"}], "time": MONTHS},
    "a_change": {
        "metrics": ["winnings", {"made": "previous(winnings, 1 month)"}],
        "time": MONTHS,
        "having": ["winnings > 0"],
    },
    "a_running_total": {"metrics": [{"made": "running(racing)"}], "time": MONTHS},
    "a_mean_per_entity": {"metrics": [{"made": "avg(retired per rider)"}]},
    "a_count_of_an_entity": {"metrics": ["retired", {"made": "count_distinct(rider)"}]},
    "a_filter": {"metrics": ["riding"], "where": ["stable.county = 'kent'"]},
    "a_filter_of_members": {"metrics": ["riding"], "for": ["rider with retired >= 1"]},
    "a_snapshot": {"metrics": ["mass"], "by": ["horse"]},
    "a_snapshot_by_time": {"metrics": ["mass"], "time": {"grain": "month"}},
    "a_pinned_date": {"metrics": ["retired"], "time": {"grain": "month"}},
    "two_tables": {"metrics": ["riding", "retired"], "by": ["rider.nation"]},
    "a_sort_by_another_measure": {
        "metrics": ["riding"],
        "by": ["nation"],
        "order": ["juniors desc"],
    },
    "a_listing": {"by": ["rider.nation", "stable.county"]},
    "a_listing_through_a_role": {"by": ["stable.county", "trainer.nation"]},
    "a_listing_of_a_dated_table": {"by": ["rider.badge"]},
}


@pytest.fixture(scope="module")
def yard(tmp_path_factory, duckdb_built):
    return duckdb_built(
        tmp_path_factory.mktemp("yard"),
        graph=GRAPH,
        models=MODELS,
        tables=TABLES,
        metrics=METRICS,
        name="yard",
    )


BOTH = pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])


def _view(*names: str, hidden_as: Any = "not_permitted") -> CallerView:
    return CallerView(hidden_names=frozenset(names), hidden_as=hidden_as)


def _named(text: str) -> set[str]:
    """Every name a text holds: each word, and each pair of a chain (`stable.county`)."""
    chains = re.findall(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", text)
    steps = [chain.split(".") for chain in chains]
    return {word for chain in steps for word in chain} | {
        f"{one}.{two}" for chain in steps for one, two in zip(chain, chain[1:], strict=False)
    }


@pytest.fixture(scope="module")
def open_replies(yard):
    """What each call says with no view: its typed reply and its text."""
    replies = {}
    for label, call in CALLS.items():
        reply = query(yard.package, call, connection=yard.connection)
        assert reply.verdict in ("defined", "composed"), (label, reply.message)
        replies[label] = _named(reply.model_dump_json(by_alias=True) + render_text(reply))
    return replies


@BOTH
@pytest.mark.parametrize("label", CALLS)
def test_an_answer_names_nothing_hidden_the_call_did_not_write(
    yard, open_replies, tmp_path, label, hidden_as
):
    """Every name is hidden in turn. The call is run and exported under each one its open reply
    holds, and planned under the others, which no run of it reads."""
    call, con = CALLS[label], yard.connection
    wrote = _named(json.dumps(call))
    answered = 0
    for name in sorted(defined_names(yard.package._loaded)):
        view = _view(name, hidden_as=hidden_as)
        reply = query(yard.package, call, caller_view=view, dry_run=True)
        if reply.verdict not in ("defined", "composed"):
            continue
        answered += 1
        said = [reply.model_dump_json(by_alias=True), render_text(reply)]
        hidden = hidden_names(yard.package._loaded, view)
        if not hidden.isdisjoint(open_replies[label]):
            run = query(yard.package, call, caller_view=view, connection=con)
            file = tmp_path / "answer.csv"
            report = export(yard.package, call, file, caller_view=view, connection=con)
            assert run.verdict == report.verdict == reply.verdict
            assert run.rows is not None
            said += [run.model_dump_json(by_alias=True), render_text(run)]
            said += [report.model_dump_json(by_alias=True), file.read_text()]
        for text in said:
            assert (hidden - wrote).isdisjoint(_named(text)), name
    assert answered


def test_the_open_replies_do_name_them(yard, open_replies):
    """What the test above looks for is there to be found when nothing is hidden."""
    names = defined_names(yard.package._loaded)
    found = {
        label: (said & names) - _named(json.dumps(CALLS[label]))
        for label, said in open_replies.items()
    }
    assert "stable" in found["many_members"]
    assert "purse_each" in found["a_composed_metric"]
    assert "rider" in found["the_package_s_way"]
    assert "grade" in found["a_sort_by_another_measure"]
    assert "weighed_on" in found["a_snapshot"]
    assert "raced_at" in found["a_lookup_at_each_row_s_date"]
    assert "rider" in found["a_measure_of_an_entity"]
    assert "saddle" in found["a_measure_of_an_entity_reached_two_ways"]


# ---------------------------------------------------------------- the column any() makes
SHORT, LONG = "any(rider).nation", "stable.any(rider).nation"
MEMBERS: dict[str, Any] = {"metrics": ["stabling"], "by": [SHORT]}


@BOTH
def test_a_column_is_named_as_written_when_its_long_form_names_a_hidden_step(
    yard, tmp_path, hidden_as
):
    view, con = _view("stable", hidden_as=hidden_as), yard.connection
    open_reply = query(yard.package, MEMBERS, connection=con)
    reply = query(yard.package, MEMBERS, caller_view=view, connection=con)
    assert [c.name for c in open_reply.columns] == [LONG, "stabling"]
    assert [c.name for c in reply.columns] == [SHORT, "stabling"]
    assert reply.rows == open_reply.rows
    assert reply.computed == f"stabling by {SHORT}"
    assert reply.order == [f"{SHORT} asc"]
    assert SHORT in reply.column_summaries
    file = tmp_path / "members.csv"
    report = export(yard.package, MEMBERS, file, caller_view=view, connection=con)
    assert [c.name for c in report.columns] == [SHORT, "stabling"]
    assert file.read_text().splitlines()[0].replace('"', "") == f"{SHORT},stabling"


@BOTH
def test_the_call_takes_the_name_the_reply_gives(yard, hidden_as):
    view, con = _view("stable", hidden_as=hidden_as), yard.connection
    for more in (
        {"order": [f"{SHORT} desc"]},
        {"show": ["stabling", SHORT]},
        {"metrics": ["stabling", {"part": f"share(stabling across {SHORT})"}]},
    ):
        reply = query(yard.package, {**MEMBERS, **more}, caller_view=view, connection=con)
        assert reply.verdict in ("defined", "composed")
        assert reply.rows == query(yard.package, {**MEMBERS, **more}, connection=con).rows


@pytest.mark.parametrize(
    "more",
    [
        {"by": [LONG]},
        {"order": [f"{LONG} desc"]},
        {"show": [LONG, "stabling"]},
        {"metrics": ["stabling", {"part": f"share(stabling across {LONG})"}]},
    ],
    ids=json.dumps,
)
def test_the_long_form_is_a_hidden_name_the_call_wrote(yard, more):
    call = {**MEMBERS, **more}
    reply = query(yard.package, call, caller_view=_view("stable"), dry_run=True)
    assert (reply.verdict, reply.reason) == ("not_available", "not_permitted")
    assert reply.message == f"{LONG} is not available to you."
    # and with the setting, a name nobody defined
    view = _view("stable", hidden_as="not_defined")
    replies = [
        query(yard.package, json.loads(text), caller_view=view, dry_run=True)
        for text in (json.dumps(call), json.dumps(call).replace("stable.any", "zq_unused.any"))
    ]
    # the closest names go by the spelling of the name written
    said = [r.model_dump(mode="json", exclude={"seconds", "time", "closest"}) for r in replies]
    assert said[0] == json.loads(json.dumps(said[1]).replace("zq_unused", "stable"))
    assert said[0]["reason"] != "not_permitted"


@BOTH
def test_a_column_written_twice_is_refused_as_it_is_with_no_view(yard, hidden_as):
    call = {**MEMBERS, "by": [SHORT, SHORT]}
    open_reply = query(yard.package, call, dry_run=True)
    reply = query(
        yard.package, call, caller_view=_view("stable", hidden_as=hidden_as), dry_run=True
    )
    assert reply.verdict == open_reply.verdict == "invalid_request"
    assert reply.errors == open_reply.errors


@BOTH
@pytest.mark.parametrize("hidden", ["breed", "trainer", "purse_each", "horse"])
def test_a_view_that_hides_no_step_of_the_way_keeps_the_long_form(yard, hidden, hidden_as):
    view = _view(hidden, hidden_as=hidden_as)
    open_reply = query(yard.package, MEMBERS, connection=yard.connection)
    reply = query(yard.package, MEMBERS, caller_view=view, connection=yard.connection)
    assert reply.sql == open_reply.sql
    assert reply.columns == open_reply.columns
    assert reply.order == [f"{LONG} asc"]


# ---------------------------------------------------------------- the metric a composed column is
@BOTH
def test_a_composed_column_is_the_same_as_a_metric_the_caller_may_use(yard, hidden_as):
    call = CALLS["a_composed_metric"]

    def same(*names: str) -> str | None:
        view = _view(*names, hidden_as=hidden_as)
        reply = query(yard.package, call, caller_view=view, dry_run=True)
        assert reply.verdict == "composed"
        assert ("same as the metric" in render_text(reply)) == (
            reply.composed_columns[0].same_as_metric is not None
        )
        return reply.composed_columns[0].same_as_metric

    assert same() == "purse_each"
    assert same("purse_each") == "purse_twin"
    assert same("purse_twin") == "purse_each"
    assert same("purse_each", "purse_twin") is None
