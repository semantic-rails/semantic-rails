"""local_summaries: what is read from an answer's rows, and what is left to the warehouse."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from semantic_rails._local_summaries import local_summaries

DAY = dt.date(2026, 1, 5)
NOON = dt.datetime(2026, 1, 5, 12)


def summaries(*columns, keys=1, warehouse="duckdb"):
    """The summaries of an answer given by its columns."""
    rows = list(zip(*columns, strict=True))
    return local_summaries(warehouse, rows, keys, len(columns))


def test_a_group_and_a_value_are_summarized_over_their_known_values():
    tiers, amounts = ["gold", None, "new"], [Decimal("10.50"), Decimal("1.25"), None]
    assert summaries(tiers, amounts) == {
        "c0_values": 2,
        "c1_median": 5.875,
        "c1_min": Decimal("1.25"),
        "c1_max": Decimal("10.50"),
    }


@pytest.mark.parametrize(
    ("values", "found"),
    [
        ([3, 1, 2], {"c0_values": 3, "c0_min": 1, "c0_max": 3}),
        ([DAY, None], {"c0_values": 1, "c0_min": DAY, "c0_max": DAY}),
        ([NOON, None], {"c0_values": 1, "c0_min": NOON, "c0_max": NOON}),
        ([True, False, None], {"c0_values": 2}),
        (["é", "E", "e"], {"c0_values": 3}),  # one key's groups are different already
        ([uuid.UUID(int=1), uuid.UUID(int=2)], {"c0_values": 2}),
    ],
)
def test_a_single_key_by_type(values, found):
    assert summaries(values) == found


def test_several_keys_count_their_different_values():
    found = summaries(["a", "a", "b"], [1, 2, 2], [DAY, DAY, None], keys=3)
    assert (found["c0_values"], found["c1_values"], found["c2_values"]) == (2, 2, 1)


@pytest.mark.parametrize("warehouse", ["duckdb", "ducklake", "postgres", "clickhouse"])
@pytest.mark.parametrize("minutes", [50, 60], ids=["an earlier clock", "the same clock"])
def test_times_of_one_zone_are_ordered_by_their_moment(warehouse, minutes):
    # New York's clocks go back at 06:00 UTC: 01:40 comes before 01:30, and 01:40 comes twice.
    first = dt.datetime(2026, 11, 1, 5, 40, tzinfo=dt.UTC)
    moments = [first, first + dt.timedelta(minutes=minutes)]
    shown = [moment.astimezone(ZoneInfo("America/New_York")) for moment in moments]
    for times in (shown, shown[::-1]):
        found = summaries(["a", "b"], times, warehouse=warehouse)
        assert [found[key].astimezone(dt.UTC) for key in ("c1_min", "c1_max")] == moments


@pytest.mark.parametrize(
    "texts",
    [["new", "New"], ["é", "e"], ["a b", "ab"], ["a-b", "ab"], ["x01", "x1"], ["", " "]],
)
def test_several_keys_leave_texts_a_collation_could_hold_equal_to_the_warehouse(texts):
    assert summaries(texts, [1, 1], keys=2) is None


@pytest.mark.parametrize(
    "values",
    [
        [None, None],  # the statement reads the column's type
        [1.0, float("nan")],
        [1.0, float("inf")],
        [0.0, -0.0],
        [Decimal("NaN"), Decimal(1)],
        [Decimal("1.0"), Decimal("1.00")],
        [dt.date.max, DAY],
        [1, Decimal(1)],
        [[1], [2]],
        [dt.time(1), dt.time(2)],
        [b"a", b"b"],
    ],
)
@pytest.mark.parametrize("keys", [1, 2])
def test_a_column_warehouses_read_in_their_own_way_is_left_to_the_warehouse(values, keys):
    assert summaries(["a", "b"], values, keys=keys) is None


def test_a_timestamp_among_several_keys_is_left_to_the_warehouse():
    # the driver cuts nanoseconds, so two of the warehouse's values may read as one
    assert summaries(["a", "b"], [NOON, NOON], keys=2) is None


def test_a_group_repeated_under_one_key_is_counted_once():  # a listing with distinct: false
    assert summaries(["a", "a", "b"])["c0_values"] == 2
    assert summaries(["a", "a", "A"]) is None


@pytest.mark.parametrize(
    ("values", "median"),
    [
        ([1, 2], 1.5),
        ([2**51, 2**51], float(2**51)),
        ([2**51 + 1, 1], None),
        ([0.1, 0.1, 7.5], 0.1),
        ([Decimal("0.10"), Decimal("0.30"), Decimal("0.20")], 0.2),
        ([Decimal("99999999999999999.99"), Decimal("1.00")], None),
        ([1e308, 1.7e308], None),  # one formula overflows
    ],
)
def test_a_median_is_read_only_when_every_formula_agrees(values, median):
    found = summaries(list(range(len(values))), values)
    assert found is None if median is None else found["c1_median"] == median
    assert found is None or type(found["c1_median"]) is float


def test_clickhouse_reads_only_the_median_of_whole_numbers():
    assert summaries(["a"], [2], warehouse="clickhouse")["c1_median"] == 2.0
    for value in (2.5, Decimal("2.50")):
        assert summaries(["a"], [value], warehouse="clickhouse") is None


@pytest.mark.parametrize(
    "warehouse", ["snowflake", "bigquery", "databricks", "athena", "motherduck"]
)
def test_a_warehouse_the_values_were_never_compared_on_runs_the_statement(warehouse):
    assert summaries(["a"], [2], warehouse=warehouse) is None


def test_an_answer_with_no_row_is_left_to_the_warehouse():
    assert local_summaries("duckdb", [], 1, 2) is None
