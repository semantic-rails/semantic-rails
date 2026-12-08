"""The grammar: `classify_measure` infers a measure's class and what it allows.

The rules held:
- The six classes, inferred from the line; a `where` or a `by` never changes the class;
  `may_be_added_up` per class (event count and additive flow both true; snapshot across groups only;
  intensive, distinct, non-additive neither).
- The operations each class allows ("at least one allowed form"); a conversion operand is an event
  count on a table with a `primary` key line (`has_primary_key` decides only whether `conversion` is
  in `allows` for an event count).
- `allow:` narrows only; an entry the class does not allow is `allow_cannot_widen` (a name the class
  allows nowhere, row level or inside `per`; `allow: [sum]` on a snapshot measure loads and means
  `sum(m per <entity>)` only); leaving `sum` out of a `sum(...)` measure's `allow` makes it
  non-additive, which is then checked against the non-additive row; `allow: []` leaves nothing.
- On a snapshot table a measure is `last`, `first` or `count_distinct`; `sum` is `snapshot_sum`
  whatever `allow:` says, a statistic `snapshot_bare_statistic`, `count()` `snapshot_count`;
  `last`/`first` elsewhere `last_needs_snapshot`.
- Pigeon's classes."""

from __future__ import annotations

from decimal import Decimal

import pytest

from semantic_rails.grammar import (
    ChainStep,
    Comparison,
    Governance,
    GrammarError,
    Lit,
    MeasureLine,
    Reference,
    classify_measure,
)


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


def m(function, argument=None, p=None, where=None, by=None, unit=None) -> MeasureLine:
    return MeasureLine(function, argument, p, where, by, unit)


STATS = {"avg", "min", "max", "median", "percentile"}
SUMMING_TIME = {"ytd", "qtd", "mtd", "running", "rolling"}
# Read row by row: an operation is in `allows` when at least one of its forms is allowed for the
# class
EVENT_COUNT = frozenset({"sum"} | STATS | {"previous"} | SUMMING_TIME | {"share"})
ADDITIVE_FLOW = EVENT_COUNT
POINT_LIKE = frozenset(STATS | {"previous"})  # intensive, distinct, non-additive

COUNT = m("count")
SUM = m("sum", ref("cost_usd"), unit="usd")
LAST = m("last", ref("balance_usd"), unit="usd")
FIRST = m("first", ref("balance_usd"))
DISTINCT = m("count_distinct", ref("account"))
AVG = m("avg", ref("latency_ms"))


# ---------------------------------------------------------------- Pigeon
def test_pigeon_emails_sent_is_the_event_count_the_reference_draws():
    # event_count = Governance("event_count", <13 operations>, True, True); emails_sent allows every
    # operation but conversion (email_sends has no primary key line)
    assert classify_measure(COUNT, on_snapshot=False, has_primary_key=False) == Governance(
        "event_count", EVENT_COUNT, True, True
    )


@pytest.mark.parametrize(
    "name, line, on_snapshot, has_primary_key, measure_class",
    [
        ("accounts", COUNT, False, True, "event_count"),
        ("users", COUNT, False, True, "event_count"),
        ("emails_sent", COUNT, False, False, "event_count"),
        (
            "emails_delivered",
            m("count", where=Comparison(ref("status"), "=", Lit("text", "delivered"))),
            False,
            False,
            "event_count",
        ),
        ("sms_sent", COUNT, False, False, "event_count"),
        ("sms_cost", SUM, False, False, "additive_flow"),
        ("credit_balance", LAST, True, False, "snapshot"),
        ("sending_accounts", DISTINCT, False, False, "distinct"),
    ],
)
def test_each_pigeon_measure_has_the_class_the_reference_gives_it(
    name, line, on_snapshot, has_primary_key, measure_class
):
    got = classify_measure(line, on_snapshot=on_snapshot, has_primary_key=has_primary_key)
    assert got.measure_class == measure_class, name


# ---------------------------------------------------------------- the classes
@pytest.mark.parametrize(
    "line, on_snapshot, measure_class",
    [
        (COUNT, False, "event_count"),
        (SUM, False, "additive_flow"),
        (
            m("sum", ref("cost_usd"), where=Comparison(ref("status"), "=", Lit("text", "x"))),
            False,
            "additive_flow",
        ),
        (LAST, True, "snapshot"),
        (FIRST, True, "snapshot"),
        (AVG, False, "intensive"),
        (m("min", ref("latency_ms")), False, "intensive"),
        (m("max", ref("latency_ms")), False, "intensive"),
        (m("median", ref("latency_ms")), False, "intensive"),
        (m("percentile", ref("latency_ms"), p=Decimal("0.9")), False, "intensive"),
        (DISTINCT, False, "distinct"),
        (m("count_distinct", ref("campaign", "account")), False, "distinct"),
        (m("count_distinct", ref("country")), False, "distinct"),
        (DISTINCT, True, "distinct"),  # count_distinct is a snapshot table's third form
    ],
)
def test_the_class_is_inferred_from_the_line(line, on_snapshot, measure_class):
    assert (
        classify_measure(line, on_snapshot=on_snapshot, has_primary_key=False).measure_class
        == measure_class
    )


@pytest.mark.parametrize(
    "plain, suffixed",
    [
        (COUNT, m("count", where=Comparison(ref("status"), "=", Lit("text", "delivered")))),
        (COUNT, m("count", by=ref("paid_at"))),
        (SUM, m("sum", ref("cost_usd"), by=ref("paid_at"), unit="usd")),
        (
            DISTINCT,
            m(
                "count_distinct",
                ref("account"),
                where=Comparison(ref("status"), "=", Lit("text", "x")),
            ),
        ),
    ],
)
def test_a_where_or_a_by_never_changes_the_class_or_what_it_allows(plain, suffixed):
    # "A where or a by never changes the class"
    assert classify_measure(suffixed, on_snapshot=False, has_primary_key=False) == classify_measure(
        plain, on_snapshot=False, has_primary_key=False
    )


@pytest.mark.parametrize(
    "line, on_snapshot, allow, across_groups, across_periods",
    [
        (COUNT, False, None, True, True),
        (SUM, False, None, True, True),
        (LAST, True, None, True, False),
        (AVG, False, None, False, False),
        (DISTINCT, False, None, False, False),
        (m("sum", ref("wau")), False, ["avg", "max", "previous"], False, False),
    ],
)
def test_may_be_added_up_follows_the_class(line, on_snapshot, allow, across_groups, across_periods):
    # The last bullet
    got = classify_measure(line, on_snapshot=on_snapshot, has_primary_key=False, allow=allow)
    assert (got.across_groups, got.across_periods) == (across_groups, across_periods)


# ---------------------------------------------------------------- what each class allows
@pytest.mark.parametrize(
    "line, on_snapshot, has_primary_key, allows",
    [
        (COUNT, False, False, EVENT_COUNT),
        (COUNT, False, True, EVENT_COUNT | {"conversion"}),
        (SUM, False, False, ADDITIVE_FLOW),
        (SUM, False, True, ADDITIVE_FLOW),
        (AVG, False, False, POINT_LIKE),
        (AVG, False, True, POINT_LIKE),
        (DISTINCT, False, False, POINT_LIKE),
        (DISTINCT, False, True, POINT_LIKE),
    ],
)
def test_without_allow_a_measure_allows_every_operation_its_class_allows(
    line, on_snapshot, has_primary_key, allows
):
    got = classify_measure(line, on_snapshot=on_snapshot, has_primary_key=has_primary_key)
    assert got.allows == allows


def test_a_snapshot_allows_the_statistics_and_previous_and_no_summing_time_function_or_share():
    # The snapshot row
    allows = classify_measure(LAST, on_snapshot=True, has_primary_key=False).allows
    assert allows >= POINT_LIKE
    assert not allows & (SUMMING_TIME | {"share", "conversion"})


def test_a_snapshot_allows_sum_because_sum_m_per_entity_is_allowed():
    # A class's list holds an operation it allows anywhere; on a snapshot sum(m per <entity>) is
    # allowed, so sum is in allows
    allows = classify_measure(LAST, on_snapshot=True, has_primary_key=False).allows
    assert allows == POINT_LIKE | {"sum"}


@pytest.mark.parametrize(
    "line, on_snapshot", [(SUM, False), (LAST, True), (AVG, False), (DISTINCT, False)]
)
def test_conversion_is_allowed_only_for_an_event_count_whatever_the_primary_key(line, on_snapshot):
    # "Every other class leaves conversion out whatever it is"
    for has_primary_key in (False, True):
        got = classify_measure(line, on_snapshot=on_snapshot, has_primary_key=has_primary_key)
        assert "conversion" not in got.allows


def test_has_primary_key_decides_only_conversion_for_an_event_count():
    without = classify_measure(COUNT, on_snapshot=False, has_primary_key=False)
    with_key = classify_measure(COUNT, on_snapshot=False, has_primary_key=True)
    assert with_key.allows - without.allows == {"conversion"}
    assert (with_key.measure_class, with_key.across_groups, with_key.across_periods) == (
        without.measure_class,
        without.across_groups,
        without.across_periods,
    )


# ---------------------------------------------------------------- allow: narrows only
def test_allow_keeps_only_the_listed_operations_of_the_class():
    # The latency example
    got = classify_measure(
        AVG,
        on_snapshot=False,
        has_primary_key=False,
        allow=["avg", "max", "percentile", "previous"],
    )
    assert got == Governance(
        "intensive", frozenset({"avg", "max", "percentile", "previous"}), False, False
    )


def test_a_sum_whose_allow_leaves_out_sum_is_non_additive():
    # The weekly_actives sketch: {is: sum(wau), allow: [avg, max, previous]}
    got = classify_measure(
        m("sum", ref("wau")),
        on_snapshot=False,
        has_primary_key=True,
        allow=["avg", "max", "previous"],
    )
    assert got == Governance("non_additive", frozenset({"avg", "max", "previous"}), False, False)


def test_a_sum_whose_allow_lists_sum_stays_an_additive_flow():
    got = classify_measure(SUM, on_snapshot=False, has_primary_key=False, allow=["sum", "avg"])
    assert got == Governance("additive_flow", frozenset({"sum", "avg"}), True, True)


@pytest.mark.parametrize(
    "line, on_snapshot, measure_class",
    [
        (SUM, False, "non_additive"),
        (COUNT, False, "event_count"),
        (AVG, False, "intensive"),
        (DISTINCT, False, "distinct"),
        (LAST, True, "snapshot"),
    ],
)
def test_an_empty_allow_leaves_no_operation(line, on_snapshot, measure_class):
    # "allow: [] leaves only the measure as defined, and arithmetic over it"
    got = classify_measure(line, on_snapshot=on_snapshot, has_primary_key=False, allow=[])
    assert got.measure_class == measure_class
    assert got.allows == frozenset()


@pytest.mark.parametrize(
    "line, on_snapshot, has_primary_key, allow",
    [
        (COUNT, False, True, ["sum", "running"]),
        (COUNT, False, False, ["avg", "share", "previous"]),
        (SUM, False, False, ["sum", "rolling"]),
        (SUM, False, False, ["avg", "previous"]),
        (AVG, False, False, ["median"]),
        (DISTINCT, False, False, ["avg", "previous"]),
        (LAST, True, False, ["avg", "previous"]),
        (m("sum", ref("wau")), False, True, ["max"]),
    ],
)
def test_allows_is_never_larger_with_allow_than_without(line, on_snapshot, has_primary_key, allow):
    narrowed = classify_measure(
        line, on_snapshot=on_snapshot, has_primary_key=has_primary_key, allow=allow
    )
    full = classify_measure(line, on_snapshot=on_snapshot, has_primary_key=has_primary_key)
    assert narrowed.allows <= full.allows
    assert narrowed.allows <= frozenset(allow)


@pytest.mark.parametrize(
    "line, on_snapshot, allow",
    [
        (AVG, False, ["sum"]),  # intensive: every sum form is forbidden
        (AVG, False, ["running"]),
        (AVG, False, ["share"]),
        (DISTINCT, False, ["running"]),
        (DISTINCT, False, ["sum"]),
        (DISTINCT, False, ["share"]),
        (LAST, True, ["running"]),
        (LAST, True, ["ytd"]),
        (LAST, True, ["share"]),
        (SUM, False, ["sum", "conversion"]),  # an additive flow is not a conversion operand
    ],
)
def test_an_allow_entry_the_class_does_not_allow_is_allow_cannot_widen(line, on_snapshot, allow):
    with pytest.raises(GrammarError) as caught:
        classify_measure(line, on_snapshot=on_snapshot, has_primary_key=False, allow=allow)
    assert caught.value.code == "allow_cannot_widen"
    assert caught.value.fix.strip()


@pytest.mark.parametrize("operation", ["running", "rolling", "ytd", "qtd", "mtd", "share"])
def test_a_sum_leaving_out_sum_and_listing_a_summing_operation_is_allow_cannot_widen(operation):
    # Checked against the non-additive row; fix: add sum or remove the name
    with pytest.raises(GrammarError) as caught:
        classify_measure(
            m("sum", ref("wau")), on_snapshot=False, has_primary_key=True, allow=["avg", operation]
        )
    assert caught.value.code == "allow_cannot_widen"
    assert caught.value.fix.strip()


def test_allow_sum_on_a_snapshot_measure_loads_and_keeps_only_sum():
    # Allow: [sum] on a snapshot measure is not a widening; it narrows the measure to sum (as sum(m
    # per <entity>) only) and the class stays snapshot
    got = classify_measure(LAST, on_snapshot=True, has_primary_key=False, allow=["sum"])
    assert (got.measure_class, got.allows) == ("snapshot", frozenset({"sum"}))


def test_allow_sum_on_a_count_distinct_measure_is_allow_cannot_widen():
    # allow_cannot_widen is for a name the class allows nowhere, such as sum on a count_distinct
    # measure (row-level and per-entity sum both forbidden)
    with pytest.raises(GrammarError) as caught:
        classify_measure(DISTINCT, on_snapshot=False, has_primary_key=False, allow=["sum"])
    assert caught.value.code == "allow_cannot_widen"
    assert caught.value.fix.strip()


# ---------------------------------------------------------------- snapshot tables
@pytest.mark.parametrize("allow", [None, ["avg"], ["sum"]])
def test_a_sum_on_a_snapshot_table_is_snapshot_sum_whatever_allow_says(allow):
    with pytest.raises(GrammarError) as caught:
        classify_measure(
            m("sum", ref("balance_usd")), on_snapshot=True, has_primary_key=False, allow=allow
        )
    assert caught.value.code == "snapshot_sum"
    assert "last(balance_usd)" in caught.value.fix


@pytest.mark.parametrize(
    "line",
    [
        m("avg", ref("balance_usd")),
        m("min", ref("balance_usd")),
        m("max", ref("balance_usd")),
        m("median", ref("balance_usd")),
        m("percentile", ref("balance_usd"), p=Decimal("0.5")),
    ],
    ids=["avg", "min", "max", "median", "percentile"],
)
def test_a_bare_statistic_on_a_snapshot_table_is_snapshot_bare_statistic(line):
    # Fix names last(col), first(col), and the two per forms
    with pytest.raises(GrammarError) as caught:
        classify_measure(line, on_snapshot=True, has_primary_key=False)
    assert caught.value.code == "snapshot_bare_statistic"
    assert "last(" in caught.value.fix and "first(" in caught.value.fix


def test_count_on_a_snapshot_table_is_snapshot_count_whose_fix_names_count_distinct():
    # A model line count() on the snapshot table
    with pytest.raises(GrammarError) as caught:
        classify_measure(COUNT, on_snapshot=True, has_primary_key=False)
    assert caught.value.code == "snapshot_count"
    assert "count_distinct(" in caught.value.fix


@pytest.mark.parametrize("line", [LAST, FIRST], ids=["last", "first"])
def test_last_or_first_off_a_snapshot_table_is_last_needs_snapshot(line):
    # Fix names the snapshot: key
    with pytest.raises(GrammarError) as caught:
        classify_measure(line, on_snapshot=False, has_primary_key=True)
    assert caught.value.code == "last_needs_snapshot"
    assert "snapshot" in caught.value.fix
