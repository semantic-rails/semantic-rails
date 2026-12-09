"""Declared relationships on nullable, duplicated and versioned lookup keys."""

import pytest

from semantic_rails import check_package, profile

GRAPH = """entities: [reader, list, permit, desk]
links:
  reader <-> list: subscriptions
"""
MODELS = {
    # No model holds a desk, so its key has no member table and nothing is reported for it.
    "readers": "table: readers\nkeys:\n  zone + reader_id: primary reader\n  zone: foreign desk\n",
    "lists": "table: lists\nkeys:\n  id: primary list\n",
    "subscriptions": """table: subscriptions
keys: {reader_id + zone: foreign reader, list_id: foreign list}
""",
    "applications": "table: applications\nkeys:\n  permit_number: foreign permit\n",
    "permits": "table: permits\nkeys: {number: unique permit}\nvalid: [starts_on, ends_on]\n",
}
CHANGE = "2000-01-01"
TABLES = {
    "readers": ([("zone", "int"), ("reader_id", "int")], [(7, n) for n in (1, 2, 3, 4, 4)]),
    "lists": ([("id", "int")], [(10,), (20,), (30,), (40,), (90,), (90,)]),
    "subscriptions": (
        [("reader_id", "int?"), ("list_id", "int?"), ("zone", "int?")],
        [(1, group, 7) for group in (10, 10, 20, 40)]
        + [(2, 20, 7), (3, 30, 7)]
        + [(1, 10, 8), (1, 10, None), (4, 10, 7), (2, None, 7)],
    ),
    "applications": ([("permit_number", "int?")], [(1,), (1,), (2,), (3,), (None,)]),
    "permits": (
        [("number", "int"), ("starts_on", "date?"), ("ends_on", "date?")],
        [(1, None, CHANGE), (1, CHANGE, None), (2, None, CHANGE)]
        + [(3, None, None)] * 2
        + [(9, None, CHANGE)] * 2,
    ),
}


OUTCOMES = ("null_source", "zero_matches", "one_match", "multiple_matches")


@pytest.fixture(scope="module")
def package(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)


def test_verifier_relationships_live(verifier_warehouse, package):
    connection = verifier_warehouse.connection
    only = ["key_unique", "key_orphans", "link_orphans", "valid_overlaps"]
    items = check_package(package, connection=connection, only=only).live.items
    for item in items:
        assert item.status not in ("failed", "stopped", "not_measured"), (
            item.subject,
            item.warehouse_error,
        )
    links = [item for item in items if item.check == "link_orphans"]
    for item, expected in zip(links, [(1, 1, 7, 1), (1, 0, 9, 0)], strict=True):
        assert tuple(item.counts[k] for k in OUTCOMES) == expected
        assert sum(expected) == item.counts["rows"] == item.read.rows
    assert tuple(
        links[0].counts[k] for k in ("orphan_keys", "targets_reached", "most_rows_per_target")
    ) == (1, 4, 4)
    assert links[0].counts["bridge"] == {
        "rows": 10,
        "both_resolved": 6,
        "left": {"entities": 3, "overlapping_entities": 1, "groups": 4, "overlapping_groups": 3},
        "right": {"entities": 4, "overlapping_entities": 1, "groups": 3, "overlapping_groups": 2},
    }
    by_subject = {(item.check, item.subject.file): item for item in items}
    permit = by_subject["key_orphans", "models/applications.yml"]
    assert tuple(permit.counts[k] for k in OUTCOMES) == (1, 1, 2, 1)
    overlap = by_subject["valid_overlaps", "models/permits.yml"]
    assert overlap.status == "fail" and overlap.counts["entities_with_overlap"] == 2
    unused = by_subject["key_unique", "models/lists.yml"]
    assert unused.status == "fail" and unused.counts["repeated_keys"] == 1
    assert tuple(unused.counts[k] for k in OUTCOMES) == (0, 0, 4, 2)

    report = check_package(
        package, connection=connection, only=["link_orphans"], max_rows=3, counts_only=True
    )
    for item in report.live.items:
        assert item.read.whole is False and item.read.sampled_rows == 3
        assert sum(item.counts[k] for k in OUTCOMES) == 3
    first = report.live.items[0]
    assert first.counts["bridge"]["rows"] == 3
    assert first.counts["bridge"]["both_resolved"] <= first.counts["one_match"]
    assert first.read.statements == 2  # count for the bound and one shared set of source rows


@pytest.mark.usefixtures("package")
def test_verifier_missing_bridge_live(verifier_warehouse):
    missing = dict(MODELS, lists="table: absent_lists\nkeys:\n  id: primary list\n")
    package = verifier_warehouse.build(graph=GRAPH, models=missing, tables={})
    connection = verifier_warehouse.connection
    first, second = check_package(package, connection=connection, only=["link_orphans"]).live.items
    assert first.counts["bridge"] is None and first.counts["multiple_matches"] == 1
    assert second.status == "not_measured" and second.reason == "missing_column"
    assert second.counts["one_match"] is None


def test_verifier_declared_profile_live(verifier_warehouse, package):
    connection = verifier_warehouse.connection
    schema = verifier_warehouse.schema
    run = verifier_warehouse.run
    if verifier_warehouse.name == "clickhouse":
        # MergeTree has no enforced UNIQUE constraints.
        result = profile(package, "subscriptions", connection=connection)
        assert result.status == "ok" and result.read.rows == 10
        assert all(g.matches is None for g in result.grain_checks)
        return
    run(f"CREATE TABLE {schema}.locations (aisle INTEGER, shelf INTEGER, UNIQUE (aisle, shelf))")
    run(
        f"INSERT INTO {schema}.locations VALUES (1, 2), (1, NULL), (1, NULL), (NULL, 2), (NULL, NULL)"
    )
    result = profile(package, "locations", connection=connection, counts_only=True)
    assert result.status == "ok", result.warehouse_error
    [grain] = result.grain_checks
    assert grain.declared and grain.columns == ["aisle", "shelf"]
    assert grain.matches == dict(null_source=4, zero_matches=0, one_match=1, multiple_matches=0)
    assert sum(grain.matches.values()) == result.read.rows
    sampled = profile(package, "locations", connection=connection, max_rows=2)
    assert not sampled.read.whole and not sampled.grain_checks
