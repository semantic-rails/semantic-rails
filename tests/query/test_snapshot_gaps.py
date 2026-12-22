"""`snapshot_gaps`: every count and example against a count of the same rows in plain Python, and
on a table whose members and dates are too many to pair."""

from __future__ import annotations

import datetime as dt
import random
from collections import Counter, defaultdict

import pytest

from semantic_rails import check_package

GRAPH = "entities: [bin]\n"
MODEL = """\
table: {table}
keys: {{bin_id: foreign bin}}
clocks: [counted_on]
snapshot: {{of: bin, every: counted_on}}
measures:
  {table}_bins: count_distinct(bin)
"""
COLUMNS = [("bin_id", "text?"), ("counted_on", "date?")]
FIRST = dt.date(2026, 1, 28)


def expected(rows):
    """The counts and the examples of `rows`, pair by pair."""
    held = {row for row in rows if None not in row}
    dates = sorted({day for _, day in held})
    days_of = defaultdict(set)
    for member, day in held:
        days_of[member].add(day)
    due = {k: [d for d in dates if min(days) <= d <= max(days)] for k, days in days_of.items()}
    missing = [(d, k) for k, days in due.items() for d in days if d not in days_of[k]]
    on_date = Counter(d for d, _ in missing)
    closing = {(d.year, d.month): d for d in dates}  # the dates are in order: the last one stays
    total = sum(map(len, due.values()))
    counts = {
        "expected_pairs": total,
        "missing_pairs": len(missing),
        "gap_rate": len(missing) / total if total else 0.0,
        "entities_with_gaps": len({k for _, k in missing}),
        "dates_held": len(dates),
        "days_between_first_and_last": (dates[-1] - dates[0]).days if dates else None,
        "closing_days": [
            {
                "date": last.isoformat(),
                "missing": sum(
                    last not in days and any((d.year, d.month) == month for d in days)
                    for days in days_of.values()
                ),
            }
            for month, last in sorted(closing.items())
        ],
    }
    first = sorted(missing, key=lambda pair: (-on_date[pair[0]], *pair))[:3]
    return counts, [(k, d.isoformat()) for d, k in first]


def tables():
    """Each table by name: the shapes the counts treat apart, then tables drawn at random."""
    days = [FIRST + dt.timedelta(days=n) for n in range(8)]
    full = [(member, day) for member in "ab" for day in days]
    found = {
        "no_rows": [],
        "one_member_one_date": [("a", FIRST)],
        "no_gaps": full,
        "only_blanks": [(None, FIRST), ("a", None)],
        "only_first_and_last": [(m, d) for m in "ab" for d in (days[0], days[-1])]
        + [("c", d) for d in days[1:-1]],
        "one_gap_beside_repeats_and_blanks": [r for r in full if r != ("b", days[3])]
        + [("b", days[2])] * 3
        + [("b", None), (None, days[3])],
    }
    draw = random.Random(20260128)
    for n in range(40):
        dates = [FIRST + dt.timedelta(days=draw.choice([1, 1, 9]) * i) for i in range(12)]
        share = draw.choice([0.2, 0.6, 0.9])
        members = "abcdefghijkl"[: draw.randint(1, 12)]
        rows = [(m, d) for m in members for d in dates if draw.random() < share]
        rows += [draw.choice(rows) for _ in range(draw.randint(0, 4)) if rows]
        rows += [("a", None), (None, dates[0])][: draw.randint(0, 2)]
        found[f"drawn_{n}"] = rows
    return found


def gaps(package, connection, **options):
    return check_package(
        package, only=["snapshot_gaps"], connection=connection, **options
    ).live.items


@pytest.fixture(scope="module")
def bins(verifier_warehouse):
    rows = tables()
    return verifier_warehouse.build(
        graph=GRAPH,
        models={name: MODEL.format(table=name) for name in rows},
        tables={name: (COLUMNS, held) for name, held in rows.items()},
    )


def test_every_count_and_example_is_that_of_the_rows(verifier_warehouse, bins):
    items = gaps(bins, verifier_warehouse.connection)
    found = {item.subject.file.removeprefix("models/").removesuffix(".yml"): item for item in items}
    assert found.keys() == tables().keys()
    for name, rows in tables().items():
        item, (counts, examples) = found[name], expected(rows)
        assert item.status == ("warn" if counts["missing_pairs"] else "ok"), (
            name,
            item.warehouse_error,
        )
        assert item.counts == counts | {"gap_setting": "none"}, name
        assert [(e.key, str(e.date)) for e in item.examples] == examples, name


def test_counts_only_shows_the_same_counts_and_no_example(verifier_warehouse, bins):
    whole = gaps(bins, verifier_warehouse.connection)
    for item, bare in zip(
        whole, gaps(bins, verifier_warehouse.connection, counts_only=True), strict=True
    ):
        assert (bare.counts, bare.examples) == (item.counts, [])


def test_a_member_is_never_paired_with_every_date(duckdb_built, tmp_path):
    """10,000 members, each counted 100 times at a second of its own: about a million different
    times, so ten billion pairs. The counts are made of the rows alone, in a small memory."""
    import duckdb

    built = duckdb_built(
        tmp_path,
        graph="entities: [bin]\n",
        models={
            "counted": """\
table: counted
keys: {bin_id: foreign bin}
clocks: [counted_at]
snapshot: {of: bin, every: counted_at}
measures: {bins: count_distinct(bin)}
"""
        },
        tables={"counted": ([("bin_id", "int"), ("counted_at", "timestamp")], [])},
    )
    with duckdb.connect(built.connection["path"]) as writer:
        writer.execute(
            "INSERT INTO shop.counted SELECT m, TIMESTAMP '2026-01-01' + to_seconds(m + 10000 * n) "
            "FROM range(10000) t(m), range(100) u(n)"
        )
    (item,) = gaps(built.package, {**built.connection, "memory_limit": "256MB"}, full=True)
    assert item.status == "warn", (item.message, item.warehouse_error)
    # member m is seen at m, m + 10000, ... m + 990000, among a million seconds with a row each
    assert item.counts["expected_pairs"] == 10_000 * 990_001
    assert item.counts["missing_pairs"] == 10_000 * (990_001 - 100)
    assert item.counts["entities_with_gaps"] == 10_000
    # every member's span holds the seconds from the last member's first to the first one's last
    assert [e.key for e in item.examples] == [0, 1, 2]
