"""A count of a dated table: each of its rows is one version over time.

A measure of a table with `valid:` (not a snapshot table) counts every version of its rows. A
reference that reads the table's own entity back from those rows (`customer.level` counted from
the table of customer levels, or a chain the rows hold, `customer.store.city`) would read each
row's own version, not the entity at the moment the reply states. Such a call is refused, naming
that moment and the name that reads what each counted row holds, as the listing of the same rows
is; the name each row holds answers. A reference that reads the entity through another table is
read as for any other measure.
"""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from semantic_rails import CallerView, catalog, load_package, query

COUNTED = (
    "{entry} would be read from each counted row's own version, not {moment}; write {held} for "
    "what each counted row holds."
)
COUNTED_ALONE = (
    "{entry} would be read from each counted row's own version, not {moment}; ask {measure} in a "
    "call of its own and write {held} for what each counted row holds."
)

# a second dated model of customers over the same table: its column read as of now
LEVEL_CHECKS = """\
table: customer_levels
derived:
  checked_level: level
keys:
  customer_id: unique customer
valid: [valid_from, valid_to]
dimensions: [checked_level]
"""


def _levels(shop: Any, folder: Any, clocks: str = "") -> Any:
    """The shop with a count of its dated table of customer levels, the table's `clocks:` line
    when given, and a second dated model of customers over the same table."""
    shutil.copytree(shop.folder, folder)
    path = folder / "models" / "customer_levels.yml"
    text = path.read_text(encoding="utf-8")
    if clocks:
        text = text.replace(
            "valid: [valid_from, valid_to]\n", f"valid: [valid_from, valid_to]\n{clocks}"
        )
    path.write_text(text + "measures:\n  level_rows: count()\n", encoding="utf-8")
    (folder / "models" / "level_checks.yml").write_text(LEVEL_CHECKS, encoding="utf-8")
    return load_package(folder)


def _refused(result: Any, entry: str, message: str, means: str) -> None:
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        entry,
    ), result.message
    assert result.message == message
    assert [(i.send, i.means) for i in result.instead] == [(None, means)]
    assert result.rows is None


def _hand(connection: dict[str, Any], sql: str) -> list[list[Any]]:
    """The rows of a statement written by hand, read from the same DuckDB file."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(connection["path"])
    try:
        return [list(row) for row in con.execute(sql).fetchall()]
    finally:
        con.close()


# each reads customer.level back from the counted rows: alone, beside a read of another dated
# table, in where, in an inline composition, and in a for entry's own measure
READ_BACK = {
    "by": {"metrics": ["level_rows"], "by": ["customer.level"]},
    "beside_another_dated_table": {
        "metrics": ["level_rows"],
        "by": ["customer.level"],
        "where": ["customer.checked_level is not null"],
    },
    "where": {
        "metrics": ["level_rows"],
        "by": ["customer.checked_level"],
        "where": ["customer.level = 'gold'"],
    },
    "composition": {
        "metrics": [{"gold_rows": "level_rows where customer.level = 'gold'"}],
        "by": ["customer.checked_level"],
    },
    "for": {
        "metrics": ["customers"],
        "for": ["customer with (level_rows where customer.level = 'gold') > 0"],
    },
}


@pytest.mark.parametrize("call", READ_BACK.values(), ids=READ_BACK)
def test_a_count_of_a_dated_table_does_not_read_its_entity_back_from_its_own_rows(
    shop, tmp_path, call
):
    """Beside another dated table the count used to answer with each version's own level while
    saying it read the level as of now; alone it was refused saying it read no dated table."""
    levels = _levels(shop, tmp_path / "levels")
    result = query(levels, call, connection=shop.connection)
    _refused(
        result,
        "customer.level",
        COUNTED.format(entry="customer.level", moment="as of now", held="level"),
        "write level, read from each counted row",
    )


def test_the_column_each_counted_row_holds_answers(shop, tmp_path):
    """`level` is each counted row's own level; the second dated model is read as of now."""
    levels = _levels(shop, tmp_path / "levels")
    call = {
        "metrics": ["level_rows"],
        "by": ["level"],
        "where": ["customer.checked_level is not null"],
        "time": {"now": "2026-07-01T00:00:00Z"},
    }
    result = query(levels, call, connection=shop.connection)
    assert result.verdict == "defined", result.message
    hand = (
        "SELECT l.level, COUNT(*) FROM shop.customer_levels l JOIN shop.customer_levels c "
        "ON c.customer_id = l.customer_id AND (c.valid_from IS NULL OR c.valid_from <= "
        "TIMESTAMP '2026-07-01 00:00:00') AND (c.valid_to IS NULL OR c.valid_to > "
        "TIMESTAMP '2026-07-01 00:00:00') WHERE c.level IS NOT NULL GROUP BY 1 ORDER BY 1"
    )
    assert result.rows == [["bronze", 2], ["gold", 1], ["silver", 3]]
    assert result.rows == _hand(shop.connection, hand)
    assert result.time is not None
    assert [(m.reads, m.moment) for m in result.time.measures[0].moments] == [
        ("customer.checked_level", "now")
    ]


def test_a_count_of_a_dated_table_reads_its_entity_through_another_table_as_before(shop, tmp_path):
    levels = _levels(shop, tmp_path / "levels")
    tiers = query(
        levels,
        {"metrics": ["level_rows"], "by": ["customer.tier", "level"]},
        connection=shop.connection,
    )
    assert tiers.verdict == "defined", tiers.message
    assert tiers.rows == [
        ["basic", "bronze", 1],
        ["basic", "silver", 1],
        ["gold", "bronze", 1],
        ["gold", "gold", 1],
        ["gold", "silver", 2],
    ]
    assert tiers.time is not None
    assert tiers.time.measures[0].moments == []
    keys = query(
        levels,
        {
            "metrics": ["level_rows"],
            "by": ["customer"],
            "where": ["customer.checked_level is not null"],
        },
        connection=shop.connection,
    )
    assert keys.verdict == "defined", keys.message
    assert keys.rows == [[10, 2], [11, 1], [12, 2], [14, 1]]


def test_a_grain_on_a_dated_table_with_no_clock_is_refused_as_before(shop, tmp_path):
    levels = _levels(shop, tmp_path / "levels")
    call = {"metrics": ["level_rows"], "by": ["customer.level"], "time": {"grain": "month"}}
    result = query(levels, call, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    assert result.message == "level_rows has no clock to group by"


def test_a_grain_names_each_periods_closing_day(shop, tmp_path):
    levels = _levels(shop, tmp_path / "levels", clocks="clocks: [valid_from]\n")
    call = {"metrics": ["level_rows"], "by": ["customer.level"], "time": {"grain": "month"}}
    _refused(
        query(levels, call, connection=shop.connection),
        "customer.level",
        COUNTED.format(
            entry="customer.level", moment="as of each period's closing day", held="level"
        ),
        "write level, read from each counted row",
    )
    held = {
        "metrics": ["level_rows"],
        "by": ["level"],
        "where": ["customer.checked_level is not null"],
        "time": {"grain": "year", "now": "2026-07-01T00:00:00Z"},
    }
    result = query(levels, held, connection=shop.connection)
    assert result.verdict == "defined", result.message
    assert [[str(row[0])[:10], *row[1:]] for row in result.rows] == [
        ["2025-01-01", "bronze", 2],
        ["2025-01-01", "silver", 2],
        ["2026-01-01", "gold", 1],
        ["2026-01-01", "silver", 1],
    ]


def test_a_count_and_a_listing_of_the_same_rows_refuse_alike(shop, tmp_path):
    levels = _levels(shop, tmp_path / "levels")
    listing = query(levels, {"by": ["level", "customer.level"]}, connection=shop.connection)
    count = query(
        levels,
        {"metrics": ["level_rows"], "by": ["level", "customer.level"]},
        connection=shop.connection,
    )
    for result in (listing, count):
        assert (result.verdict, result.reason, result.subject) == (
            "not_available",
            "unsupported",
            "customer.level",
        )
    assert listing.message.replace("listed", "counted") == count.message


def test_the_catalog_does_not_offer_the_entity_read_back(shop, tmp_path):
    levels = _levels(shop, tmp_path / "levels")
    [entry] = catalog(levels, name="level_rows").entries
    assert "level" in entry.dimensions
    assert "customer.checked_level" in entry.dimensions
    assert "customer.level" not in entry.dimensions


def test_beside_a_measure_of_another_table_the_count_is_asked_in_a_call_of_its_own(shop, tmp_path):
    """`level` is not a name `customers` reads, so the advice asks level_rows on its own."""
    levels = _levels(shop, tmp_path / "levels")
    call = {"metrics": ["customers", "level_rows"], "by": ["customer.level"]}
    _refused(
        query(levels, call, connection=shop.connection),
        "customer.level",
        COUNTED_ALONE.format(
            entry="customer.level", moment="as of now", measure="level_rows", held="level"
        ),
        "ask level_rows in a call of its own, and write level",
    )
    alone = query(levels, {"metrics": ["level_rows"], "by": ["level"]}, connection=shop.connection)
    assert alone.verdict == "defined", alone.message
    assert alone.rows == [["bronze", 2], ["gold", 1], ["silver", 3]]


def test_a_dated_table_with_several_clocks_is_refused_not_asked_which_clock(shop, tmp_path):
    """The refusal does not depend on the clock, so the call is not asked which clock first."""
    levels = _levels(shop, tmp_path / "levels", clocks="clocks: [valid_from, valid_to]\n")
    call = {
        "metrics": ["level_rows"],
        "by": ["customer.level"],
        "where": ["customer.checked_level is not null"],
    }
    _refused(
        query(levels, call, connection=shop.connection),
        "customer.level",
        COUNTED.format(entry="customer.level", moment="as of now", held="level"),
        "write level, read from each counted row",
    )


# a moment as (kind, clock)
MOMENTS = {
    "now": ("now", None),
    "period_closing_day": ("period_closing_day", None),
    "row_time": ("row_time", "ordered_at"),
    "member_time": ("member_time", "joined_at"),
}


@pytest.mark.parametrize(("kind", "clock"), MOMENTS.values(), ids=MOMENTS)
def test_a_refusal_words_a_moment_as_a_reply_does(kind, clock):
    """The refusal's moment and the reply's are worded in two modules; the words are the same.
    This test reads the two engine modules that word them, beyond the public interface."""
    from semantic_rails._answer import _moment_text
    from semantic_rails.routing import MomentRead, moment_text

    moment = MomentRead("customer.level", kind, clock)
    assert moment_text(moment) == _moment_text(moment)


# A dated table of customers that holds a link to store and the role referrer. Customer 10 moved
# from store 1 to store 2 in February 2026, and changed referrer and level with it.
GRAPH = "entities: [customer, store]\nlinks:\n  customer -> store: customer_levels\n"

LEVELS_MODEL = """\
table: customer_levels
keys:
  customer_id: unique customer
  store_id: foreign store
  referrer_id: foreign customer as referrer
valid: [valid_from, valid_to]
{clocks}dimensions: [level, note]
measures:
  level_rows: count()
"""

MODELS = {
    "customers": "table: customers\nkeys:\n  customer_id: primary customer\n"
    "dimensions: [segment]\nmeasures:\n  customers: count()\n",
    "stores": "table: stores\nkeys:\n  store_id: primary store\n"
    "dimensions: [city]\nmeasures:\n  stores: count()\n",
    "customer_levels": LEVELS_MODEL.format(clocks=""),
    "level_checks": LEVEL_CHECKS,
}

METRICS = "gold_rows: level_rows where customer.level = 'gold'\n"

TABLES = {
    "customers": (
        [("customer_id", "int"), ("segment", "text")],
        [(10, "retail"), (11, "retail"), (12, "wholesale")],
    ),
    "stores": ([("store_id", "int"), ("city", "text")], [(1, "Oslo"), (2, "Lima")]),
    "customer_levels": (
        [
            ("customer_id", "int"),
            ("store_id", "int"),
            ("referrer_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("recorded_at", "timestamp"),
            ("checked_at", "timestamp"),
            ("level", "text"),
            ("note", "text"),
        ],
        [
            (
                10,
                1,
                11,
                "2025-01-01 00:00:00",
                "2026-02-01 00:00:00",
                "2025-01-02 00:00:00",
                "2025-01-03 00:00:00",
                "silver",
                "a",
            ),
            (
                10,
                2,
                12,
                "2026-02-01 00:00:00",
                None,
                "2026-02-02 00:00:00",
                "2026-02-03 00:00:00",
                "gold",
                "b",
            ),
            (
                11,
                1,
                10,
                "2025-01-01 00:00:00",
                None,
                "2025-01-02 00:00:00",
                "2025-01-03 00:00:00",
                "silver",
                "c",
            ),
            (
                12,
                2,
                10,
                "2025-01-01 00:00:00",
                None,
                "2025-01-02 00:00:00",
                "2025-01-03 00:00:00",
                "bronze",
                "d",
            ),
        ],
    ),
}

NOW = {"now": "2026-07-01T00:00:00Z"}
# the second dated read: customer 11 is the one customer checked silver as of now
SILVER = "customer.checked_level = 'silver'"

# an entry read back from the counted rows, the name each row holds, the rows of a count by that
# name, and those of the same count where the customer is checked silver as of now
HELD = {
    "past_a_link": ("customer.store.city", "store.city", [["Lima", 2], ["Oslo", 2]], [["Oslo", 1]]),
    "an_entity_past_a_link": ("customer.store", "store", [[1, 2], [2, 2]], [[1, 1]]),
    "past_a_role": (
        "customer.referrer.segment",
        "referrer.segment",
        [["retail", 3], ["wholesale", 1]],
        [["retail", 1]],
    ),
}


def _built(duckdb_built: Any, folder: Any, clocks: str = "") -> Any:
    models = {**MODELS, "customer_levels": LEVELS_MODEL.format(clocks=clocks)}
    return duckdb_built(
        folder, graph=GRAPH, models=models, tables=TABLES, metrics=METRICS, name="levels"
    )


@pytest.mark.parametrize(("entry", "held", "rows", "silver"), HELD.values(), ids=HELD)
def test_a_chain_the_counted_rows_hold_is_refused_and_its_held_name_answers(
    tmp_path, duckdb_built, entry, held, rows, silver
):
    built = _built(duckdb_built, tmp_path)
    message = COUNTED.format(entry=entry, moment="as of now", held=held)
    means = f"write {held}, read from each counted row"
    for call in (
        {"metrics": ["level_rows"], "by": [entry]},
        {"metrics": ["level_rows"], "by": [entry], "where": [SILVER], "time": NOW},
        {"metrics": ["level_rows"], "where": [f"{entry} is not null"]},
    ):
        _refused(query(built.package, call, connection=built.connection), entry, message, means)
    alone = query(
        built.package, {"metrics": ["level_rows"], "by": [held]}, connection=built.connection
    )
    assert alone.verdict == "defined", alone.message
    assert alone.rows == rows
    beside = query(
        built.package,
        {"metrics": ["level_rows"], "by": [held], "where": [SILVER], "time": NOW},
        connection=built.connection,
    )
    assert beside.verdict == "defined", beside.message
    assert beside.rows == silver


# with one clock, what the reply would state for each entry: a chain past the link is dated by
# each row's clock, the customer's own attributes as of now
WITH_A_CLOCK = {
    "past_a_link": ("customer.store.city", "store.city", "as of each row's valid_from"),
    "an_entity_past_a_link": ("customer.store", "store", "as of each row's valid_from"),
    "past_a_role": ("customer.referrer.segment", "referrer.segment", "as of now"),
    "an_attribute": ("customer.level", "level", "as of now"),
}


@pytest.mark.parametrize(("entry", "held", "moment"), WITH_A_CLOCK.values(), ids=WITH_A_CLOCK)
def test_the_refusal_names_the_moment_the_reply_would_state(
    tmp_path, duckdb_built, entry, held, moment
):
    built = _built(duckdb_built, tmp_path, clocks="clocks: [valid_from]\n")
    call = {"metrics": ["level_rows"], "by": [entry], "where": [SILVER]}
    _refused(
        query(built.package, call, connection=built.connection),
        entry,
        COUNTED.format(entry=entry, moment=moment, held=held),
        f"write {held}, read from each counted row",
    )
    answered = query(
        built.package, {"metrics": ["level_rows"], "by": [held]}, connection=built.connection
    )
    assert answered.verdict == "defined", answered.message


def test_a_listing_names_the_moment_it_would_state_as_a_count_does(tmp_path, duckdb_built):
    built = _built(duckdb_built, tmp_path, clocks="clocks: [valid_from]\n")
    listing = query(
        built.package, {"by": ["note", "customer.store.city"]}, connection=built.connection
    )
    count = query(
        built.package,
        {"metrics": ["level_rows"], "by": ["note", "customer.store.city"]},
        connection=built.connection,
    )
    assert listing.message == (
        "customer.store.city would be read from each listed row's own version, not as of each "
        "row's valid_from; write store.city for what each listed row holds."
    )
    assert listing.message.replace("listed", "counted") == count.message


def test_with_several_clocks_the_refusal_names_each_clock_a_call_could_name(tmp_path, duckdb_built):
    built = _built(duckdb_built, tmp_path, clocks="clocks: [recorded_at, checked_at]\n")
    call: dict[str, Any] = {"metrics": ["level_rows"], "by": ["customer.store.city"]}
    for time, moment in (
        ({}, "as of each row's recorded_at or checked_at"),
        ({"time": {"clock": "checked_at"}}, "as of each row's checked_at"),
    ):
        _refused(
            query(built.package, {**call, **time}, connection=built.connection),
            "customer.store.city",
            COUNTED.format(entry="customer.store.city", moment=moment, held="store.city"),
            "write store.city, read from each counted row",
        )
    named = {"metrics": ["level_rows"], "by": ["store.city"], "time": {"clock": "checked_at"}}
    answered = query(built.package, named, connection=built.connection)
    assert answered.verdict == "defined", answered.message
    assert answered.rows == [["Lima", 2], ["Oslo", 2]]


def test_a_composed_count_and_a_per_read_back_are_refused_and_their_held_names_answer(
    tmp_path, duckdb_built
):
    built = _built(duckdb_built, tmp_path)
    message = COUNTED.format(entry="customer.store", moment="as of now", held="store")
    means = "write store, read from each counted row"
    for refused, followed, rows in (
        (
            {"metrics": ["level_rows", {"seen": "count_distinct(customer.store)"}]},
            {"metrics": ["level_rows", {"seen": "count_distinct(store)"}]},
            [[4, 2]],
        ),
        (
            {"metrics": [{"per_store": "avg(level_rows per customer.store)"}]},
            {"metrics": [{"per_store": "avg(level_rows per store)"}]},
            [[2]],
        ),
    ):
        _refused(
            query(built.package, refused, connection=built.connection),
            "customer.store",
            message,
            means,
        )
        result = query(built.package, followed, connection=built.connection)
        assert result.verdict in ("defined", "composed"), result.message
        assert result.rows == rows


def test_a_package_metric_that_reads_the_entity_back_names_its_definition(tmp_path, duckdb_built):
    """The caller cannot rewrite a definition: the refusal says which one reads the name, and
    the definition written with the held name answers."""
    built = _built(duckdb_built, tmp_path)
    for call in ({"metrics": ["gold_rows"]}, {"metrics": ["gold_rows"], "by": ["level"]}):
        _refused(
            query(built.package, call, connection=built.connection),
            "customer.level",
            "customer.level would be read from each counted row's own version, not as of now; "
            "gold_rows reads it in its definition, and only its author can write level there "
            "for what each counted row holds.",
            "the author of gold_rows writes level in its definition",
        )
    path = built.folder / "metrics" / "levels.yml"
    path.write_text("gold_rows: level_rows where level = 'gold'\n", encoding="utf-8")
    result = query(
        load_package(built.folder), {"metrics": ["gold_rows"]}, connection=built.connection
    )
    assert result.verdict == "defined", result.message
    assert result.rows == [[1]]


# The same package with a clock on customers (each customer counted in the month it joined), a
# measure whose own argument reads the entity back, and an internal count of the dated table with
# an internal distinct count, each read by a public metric.
DEFINED_LEVELS = LEVELS_MODEL.format(clocks="") + (
    "  level_stores: count_distinct(customer.store)\n"
    "  hidden_rows:\n    is: count()\n    internal: true\n"
    "  hidden_stores:\n    is: count_distinct(customer.store)\n    internal: true\n"
)

DEFINED_MODELS = {
    **MODELS,
    "customers": MODELS["customers"].replace("dimensions:", "clocks: [joined_at]\ndimensions:"),
    "customer_levels": DEFINED_LEVELS,
}

DEFINED_TABLES = {
    **TABLES,
    "customers": (
        [("customer_id", "int"), ("segment", "text"), ("joined_at", "timestamp")],
        [
            (10, "retail", "2025-03-05 00:00:00"),
            (11, "retail", "2025-06-01 00:00:00"),
            (12, "wholesale", "2026-01-10 00:00:00"),
        ],
    ),
}

DEFINED_METRICS = (
    METRICS
    + "rows_per_customer: hidden_rows / customers\n"
    + "retail_stores: hidden_stores where customer.segment = 'retail'\n"
)


def _defined(duckdb_built: Any, folder: Any) -> Any:
    return duckdb_built(
        folder,
        graph=GRAPH,
        models=DEFINED_MODELS,
        tables=DEFINED_TABLES,
        metrics=DEFINED_METRICS,
        name="levels",
    )


# a for entry whose measure is counted over a scope of its own is not grouped by the call's grain,
# so the table's want of a clock does not refuse it: the entry read back, the call's time, the
# moment the reply would state, and the name each counted row holds
SCOPED = "customer with (level_rows where {} and customer.checked_level is not null) > 0 {}"
OVER_A_SCOPE = {
    "over_all_time_by_month": (
        "customer.level = 'gold'",
        "over all time",
        {"grain": "month"},
        "as of each period's closing day",
    ),
    "past_a_link_over_all_time_by_year": (
        "customer.store.city = 'Oslo'",
        "over all time",
        {"grain": "year"},
        "as of now",
    ),
    "over_window": (
        "customer.level = 'gold'",
        "over window",
        {"grain": "month", "from": "2025-01", "to": "2026-12"},
        "as of each period's closing day",
    ),
    "over_a_period": (
        "customer.level = 'gold'",
        "over 2026",
        {"grain": "month"},
        "as of each period's closing day",
    ),
}


@pytest.mark.parametrize(
    ("test", "scope", "time", "moment"), OVER_A_SCOPE.values(), ids=OVER_A_SCOPE
)
def test_a_for_entry_counted_over_a_scope_of_its_own_does_not_read_its_entity_back(
    tmp_path, duckdb_built, test, scope, time, moment
):
    built = _defined(duckdb_built, tmp_path)
    entry, _, _ = test.partition(" ")
    held = entry.partition(".")[2]
    call = {"metrics": ["customers"], "for": [SCOPED.format(test, scope)], "time": time}
    _refused(
        query(built.package, call, connection=built.connection),
        entry,
        COUNTED.format(entry=entry, moment=moment, held=held),
        f"write {held}, read from each counted row",
    )


def test_the_name_a_for_entrys_counted_rows_hold_answers_over_a_scope_of_its_own(
    tmp_path, duckdb_built
):
    """Customer 10, who joined in March 2025, holds a gold version; customers 10 and 11, both
    joined in 2025, hold a version in Oslo."""
    built = _defined(duckdb_built, tmp_path)
    for test, time, rows in (
        ("level = 'gold'", {"grain": "month"}, [["2025-03-01", 1]]),
        ("store.city = 'Oslo'", {"grain": "year"}, [["2025-01-01", 2]]),
    ):
        call = {
            "metrics": ["customers"],
            "for": [SCOPED.format(test, "over all time")],
            "time": time,
        }
        result = query(built.package, call, connection=built.connection)
        assert result.verdict == "defined", result.message
        assert [[str(row[0])[:10], *row[1:]] for row in result.rows] == rows


def test_a_for_entry_counted_in_each_period_with_no_clock_is_refused_as_before(
    tmp_path, duckdb_built
):
    built = _defined(duckdb_built, tmp_path)
    call = {
        "metrics": ["customers"],
        "for": [SCOPED.format("customer.level = 'gold'", "").rstrip()],
        "time": {"grain": "month"},
    }
    result = query(built.package, call, connection=built.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "level_rows",
    )
    assert result.message == "level_rows has no clock to group by"


def test_a_package_measure_that_reads_the_entity_back_names_its_definition(tmp_path, duckdb_built):
    """The call holds no `customer.store` to rewrite: the measure's own argument reads it."""
    built = _defined(duckdb_built, tmp_path)
    for call in (
        {"metrics": ["level_stores"]},
        {"metrics": ["level_stores"], "where": [SILVER], "time": NOW},
    ):
        _refused(
            query(built.package, call, connection=built.connection),
            "customer.store",
            "customer.store would be read from each counted row's own version, not as of now; "
            "level_stores reads it in its definition, and only its author can write store there "
            "for what each counted row holds.",
            "the author of level_stores writes store in its definition",
        )
    path = built.folder / "models" / "customer_levels.yml"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace(
            "level_stores: count_distinct(customer.store)", "level_stores: count_distinct(store)"
        ),
        encoding="utf-8",
    )
    result = query(
        load_package(built.folder), {"metrics": ["level_stores"]}, connection=built.connection
    )
    assert result.verdict == "defined", result.message
    assert result.rows == [[2]]


def test_an_internal_definition_that_reads_the_entity_back_is_not_named(tmp_path, duckdb_built):
    built = _defined(duckdb_built, tmp_path)
    result = query(built.package, {"metrics": ["retail_stores"]}, connection=built.connection)
    _refused(
        result,
        "customer.store",
        "customer.store would be read from each counted row's own version, not as of now; "
        "a definition the call uses reads it, and only its author can write store there for "
        "what each counted row holds.",
        "its author writes store in that definition",
    )
    assert "hidden_stores" not in result.model_dump_json()


@pytest.mark.parametrize("entry", ["customer.note", "customer.store.city"])
def test_an_internal_measure_beside_another_tables_is_not_named_nor_asked_alone(
    tmp_path, duckdb_built, entry
):
    """No call may name an internal measure, so none can ask it in a call of its own, and the
    name each counted row holds is not one the other table's measure reads."""
    built = _defined(duckdb_built, tmp_path)
    call = {"metrics": ["rows_per_customer"], "by": [entry]}
    result = query(built.package, call, connection=built.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        entry,
    )
    assert result.message == (
        f"{entry} would be read from each counted row's own version, not as of now; the measure "
        "that counts those rows is read beside a measure of another table and cannot be asked in "
        "a call of its own."
    )
    assert result.instead == []
    assert "hidden_rows" not in result.model_dump_json()


def test_under_a_view_the_subject_does_not_name_a_hidden_name_a_definition_reads(
    tmp_path, duckdb_built
):
    built = _defined(duckdb_built, tmp_path)
    view = CallerView.model_validate({"hidden_names": ["store"]})
    for call in (
        {"metrics": ["level_stores"]},
        {"metrics": ["level_stores"], "by": ["customer.segment"]},
    ):
        result = query(built.package, call, connection=built.connection, caller_view=view)
        assert (result.verdict, result.reason, result.subject) == (
            "not_available",
            "unsupported",
            None,
        )
        assert result.message == (
            "the call cannot be answered as written; catalog() lists the names you may use"
        )
        assert "store" not in result.model_dump_json(include={"subject", "message", "instead"})


# a snapshot table with valid: read on each period's closing day; not refused by the rule above
SNAPSHOT_MODELS = {
    "customers": MODELS["customers"],
    "level_checks": LEVEL_CHECKS.replace("customer_levels", "level_days"),
    "level_days": """\
table: level_days
keys:
  customer_id: unique customer
valid: [valid_from, valid_to]
clocks: [snap_day]
snapshot: {of: customer, every: snap_day}
dimensions: [level]
measures:
  day_rows: count_distinct(customer)
""",
}

SNAPSHOT_TABLES = {
    "customers": TABLES["customers"],
    "level_days": (
        [
            ("customer_id", "int"),
            ("snap_day", "date"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("level", "text"),
        ],
        [
            (10, "2026-01-31", "2025-01-01 00:00:00", "2026-02-01 00:00:00", "silver"),
            (10, "2026-02-28", "2026-02-01 00:00:00", None, "gold"),
            (11, "2026-01-31", "2025-01-01 00:00:00", None, "silver"),
        ],
    ),
}


def test_a_snapshot_table_with_valid_is_read_as_before(tmp_path, duckdb_built):
    built = duckdb_built(
        tmp_path,
        graph="entities: [customer]\n",
        models=SNAPSHOT_MODELS,
        tables=SNAPSHOT_TABLES,
        name="days",
    )
    alone = query(
        built.package,
        {"metrics": ["day_rows"], "by": ["customer.level"], "time": {"grain": "month"}},
        connection=built.connection,
    )
    assert (alone.verdict, alone.reason, alone.message) == (
        "not_available",
        "unsupported",
        "customer reads no dated table",
    )
    beside = query(
        built.package,
        {
            "metrics": ["day_rows"],
            "by": ["customer.level"],
            "where": ["customer.checked_level is not null"],
            "time": {"grain": "month"},
        },
        connection=built.connection,
    )
    assert beside.verdict == "defined", beside.message
    assert [[str(row[0])[:10], *row[1:]] for row in beside.rows] == [
        ["2026-01-01", "silver", 2],
        ["2026-02-01", "gold", 1],
    ]


# live: the same package on PostgreSQL and ClickHouse


@pytest.fixture(scope="module")
def live(live_warehouse):
    package = live_warehouse.build(
        graph=GRAPH, models=MODELS, tables=TABLES, metrics=METRICS, name="levels"
    )
    return package, live_warehouse.connection


# the attribute the counted rows supply: beside the second dated read it used to answer with each
# version's own level
LIVE_HELD = {
    "an_attribute": (
        "customer.level",
        "level",
        [["bronze", 1], ["gold", 1], ["silver", 2]],
        [["silver", 1]],
    ),
    **HELD,
}


@pytest.mark.parametrize(("entry", "held", "rows", "silver"), LIVE_HELD.values(), ids=LIVE_HELD)
def test_a_live_warehouse_refuses_a_count_that_reads_its_dated_entity_back(
    live, plain, entry, held, rows, silver
):
    package, connection = live
    for call in (
        {"metrics": ["level_rows"], "by": [entry]},
        {"metrics": ["level_rows"], "by": [entry], "where": [SILVER], "time": NOW},
    ):
        _refused(
            query(package, call, connection=connection),
            entry,
            COUNTED.format(entry=entry, moment="as of now", held=held),
            f"write {held}, read from each counted row",
        )
    alone = query(package, {"metrics": ["level_rows"], "by": [held]}, connection=connection)
    assert alone.verdict == "defined", alone.message
    assert plain(alone.rows) == rows
    beside = query(
        package,
        {"metrics": ["level_rows"], "by": [held], "where": [SILVER], "time": NOW},
        connection=connection,
    )
    assert beside.verdict == "defined", beside.message
    assert plain(beside.rows) == silver
