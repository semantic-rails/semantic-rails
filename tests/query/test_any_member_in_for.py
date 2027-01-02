"""`for: ["shop with any(tag).label = 'vip'"]`: whether an entity has a member that passes a test.

The package is a small directory of shops. Shops have tags through a bridge, `shop_tags`, whose
last row holds no tag; clerks each work in one shop; `leases` is a bridge that keeps versions;
`tag_levels` keeps versions of a tag's level; `reviews` says in the loads table which days it
holds; `visits` has two clocks and `stock` is kept for every
day. Person 1 owns shops 1 to 3 and person 2 owns shops 4 and 5. Each expected answer is worked out by hand from the rows below, or read with plain SQL.

Shops and their tags: 1 has vip and new; 2 has new and old; 3 has old; 4 has a row with a blank
tag; 5 has no row. Every shop has two sales of 1, one in January and one in February, so a total is
twice the number of shops kept.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from semantic_rails import CallerView, RowCondition, load_package, query, render_text

NOW = "2026-04-10T00:00:00Z"
GRAPH = """\
entities: [review, shop, tag, clerk, hall, sale, visit, family, item, person]
links:
  shop <-> tag: shop_tags
  clerk -> shop: clerks
  shop <-> hall: leases
  sale -> shop: sales
  visit -> shop: visits
  tag -> family: tags
  review -> shop: reviews
  item <-> shop: stock
"""
MODELS = {
    "shops": """\
table: shops
shared: true
keys: {shop_id: primary shop, person_id: foreign person as owner}
dimensions: [city]
measures: {shops: count()}
""",
    "tags": """\
table: tags
keys: {tag_id: primary tag, family_id: foreign family}
dimensions: [label, weight, note]
""",
    "families": """\
table: families
keys: {family_id: primary family}
dimensions: [title]
""",
    "shop_tags": """\
table: shop_tags
keys: {shop_id: foreign shop, tag_id: foreign tag}
dimensions: [source]
measures: {tag_rows: count()}
""",
    "tag_levels": """\
table: tag_levels
keys: {tag_id: unique tag}
valid: [valid_from, valid_to]
dimensions: [level]
""",
    "clerks": """\
table: clerks
shared: true
keys: {clerk_id: primary clerk, shop_id: foreign shop}
clocks: [hired_on]
dimensions: [country, role]
measures: {clerks: count()}
""",
    "halls": """\
table: halls
keys: {hall_id: primary hall}
dimensions: [size]
""",
    "leases": """\
table: leases
keys: {shop_id: foreign shop, hall_id: foreign hall}
valid: [valid_from, valid_to]
dimensions: [terms]
""",
    "sales": """\
table: sales
shared: true
keys: {sale_id: primary sale, shop_id: foreign shop}
clocks: [sold_on]
measures: {sales: count(), units: sum(quantity)}
""",
    "visits": """\
table: visits
keys: {visit_id: primary visit, shop_id: foreign shop}
clocks: [began_on, ended_on]
dimensions: [reason]
""",
    "reviews": """\
table: reviews
keys: {review_id: primary review, shop_id: foreign shop}
clocks: [reviewed_on]
dimensions: [stars]
measures: {reviews: count()}
""",
    "stock": """\
table: stock
keys: {item_id: foreign item, shop_id: foreign shop}
clocks: [counted_on]
snapshot: {of: item, every: counted_on}
measures: {on_hand: last(quantity)}
""",
}
TABLES = {
    "shops": (
        [("shop_id", "int"), ("person_id", "int"), ("city", "text")],
        [(1, 1, "Lund"), (2, 1, "Lund"), (3, 1, "Oslo"), (4, 2, "Oslo"), (5, 2, "Turku")],
    ),
    "tags": (
        [
            ("tag_id", "int"),
            ("family_id", "int"),
            ("label", "text"),
            ("weight", "int"),
            ("note", "text?"),
        ],
        [(1, 1, "vip", 9, "Top 10"), (2, 2, "new", 5, None), (3, 2, "old", 1, "Top 90")],
    ),
    "families": ([("family_id", "int"), ("title", "text")], [(1, "rank"), (2, "age")]),
    "shop_tags": (
        [("shop_id", "int"), ("tag_id", "int?"), ("source", "text")],
        [
            (1, 1, "hand"),
            (1, 2, "rule"),
            (2, 2, "hand"),
            (2, 3, "rule"),
            (3, 3, "hand"),
            (4, None, "hand"),
        ],
    ),
    "tag_levels": (
        [
            ("tag_id", "int"),
            ("level", "text"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
        ],
        [
            (1, "low", "2025-01-01 00:00:00", "2026-01-01 00:00:00"),
            (1, "high", "2026-01-01 00:00:00", None),
            (3, "high", "2025-01-01 00:00:00", "2026-01-01 00:00:00"),
            (3, "low", "2026-01-01 00:00:00", None),
        ],
    ),
    "clerks": (
        [
            ("clerk_id", "int"),
            ("shop_id", "int"),
            ("hired_on", "date"),
            ("country", "text"),
            ("role", "text"),
        ],
        [
            (1, 1, "2025-05-01", "SE", "lead"),
            (2, 1, "2026-01-10", "NO", "till"),
            (3, 2, "2026-02-10", "SE", "till"),
            (4, 3, "2026-01-20", "FI", "lead"),
        ],
    ),
    "halls": ([("hall_id", "int"), ("size", "int")], [(1, 100), (2, 20)]),
    "leases": (
        [
            ("shop_id", "int"),
            ("hall_id", "int"),
            ("terms", "text"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
        ],
        [
            (1, 1, "long", "2025-01-01 00:00:00", "2026-01-01 00:00:00"),
            (1, 2, "short", "2026-01-01 00:00:00", None),
            (2, 1, "long", "2025-01-01 00:00:00", None),
            (3, 1, "long", "2027-01-01 00:00:00", None),
        ],
    ),
    "sales": (
        [("sale_id", "int"), ("shop_id", "int"), ("sold_on", "date"), ("quantity", "int")],
        [
            (shop * 10 + month, shop, f"2026-0{month}-05", 1)
            for shop in (1, 2, 3, 4, 5)
            for month in (1, 2)
        ],
    ),
    "visits": (
        [
            ("visit_id", "int"),
            ("shop_id", "int"),
            ("began_on", "date"),
            ("ended_on", "date"),
            ("reason", "text"),
        ],
        [(1, 1, "2026-01-02", "2026-02-02", "audit")],
    ),
    "reviews": (
        [("review_id", "int"), ("shop_id", "int"), ("reviewed_on", "date"), ("stars", "int")],
        [(1, 1, "2026-01-08", 5), (2, 2, "2026-02-08", 2)],
    ),
    "table_loads": (
        [("table_name", "text"), ("loaded_from", "date?"), ("loaded_through", "date?")],
        [("reviews", "2026-01-01", "2026-03-10")],
    ),
    "stock": (
        [("item_id", "int"), ("shop_id", "int"), ("counted_on", "date"), ("quantity", "int")],
        [(1, 1, "2026-01-02", 5)],
    ),
}


LOADS = (
    "loads: {table: table_loads, name: table_name, from: loaded_from, through: loaded_through}\n"
)


@pytest.fixture(scope="module")
def built(verifier_warehouse):
    folder = Path(verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES).root)
    for name, more in (("models/reviews.yml", "as_of: loads\n"), ("package.yml", LOADS)):
        file = folder / name
        file.write_text(file.read_text(encoding="utf-8") + more, encoding="utf-8")
    return SimpleNamespace(
        package=load_package(folder),
        connection=verifier_warehouse.connection,
        warehouse=verifier_warehouse,
    )


@pytest.fixture
def loads(built):
    table = f"{built.warehouse.schema}.table_loads"

    def write(*entries):
        built.warehouse.run(f"TRUNCATE TABLE {table}")
        for first, through in entries:
            built.warehouse.run(f"INSERT INTO {table} VALUES ('reviews', '{first}', '{through}')")

    yield write
    write(("2026-01-01", "2026-03-10"))


def _ask(built, *entries, view=None, **call):
    call = {"metrics": ["units"], "for": list(entries), **call}
    time = {"now": NOW, **call.pop("time", {})}
    options = {} if view is None else {"caller_view": view}
    return query(built.package, {**call, "time": time}, connection=built.connection, **options)


def _shops(built, *entries, **call):
    """The shops the entries keep, each of whose two sales are counted once."""
    result = _ask(built, *entries, by=["shop"], **call)
    assert result.verdict == "defined", result.message
    rows = dict(result.rows)
    call.pop("include_empty", None)
    ((total,),) = _ask(built, *entries, **call).rows
    assert total == sum(rows.values())
    return rows


def _kept(built, *entries, **call):
    rows = _shops(built, *entries, **call)
    assert set(rows.values()) <= {2}  # a parent with two passing members counts once
    return sorted(rows)


@pytest.mark.parametrize(
    ("test", "kept"),
    [
        ("any(tag).label = 'vip'", [1]),
        ("any(tag).label != 'vip'", [1, 2, 3]),  # a tag that is not vip, not "no tag is vip"
        ("not any(tag).label = 'vip'", [2, 3, 4, 5]),  # no tag at all is no vip tag
        ("any(tag).label in ('vip', 'old')", [1, 2, 3]),
        ("any(tag).label not in ('vip', 'old')", [1, 2]),
        ("any(tag).weight >= 5", [1, 2]),
        ("any(tag).weight < 5", [2, 3]),
        ("any(tag).label contains 'I'", [1]),
        ("any(tag).label starts_with 'n'", [1, 2]),
        ("any(tag).label ends_with 'd'", [2, 3]),
        ("any(tag).note is null", [1, 2]),
        ("any(tag).note is not null", [1, 2, 3]),
        ("not any(tag).note is null", [3, 4, 5]),
    ],
)
def test_each_test_of_a_member_through_a_bridge(built, test, kept):
    assert _kept(built, f"shop with {test}") == kept


@pytest.mark.parametrize(
    ("test", "kept"),
    [
        ("any(tag)", [1, 2, 3]),  # the row of shop 4 holds no tag
        ("not any(tag)", [4, 5]),
        ("any(tag where label = 'vip')", [1]),
        ("not any(tag where label = 'vip')", [2, 3, 4, 5]),
        ("any(tag where tag.label = 'vip')", [1]),
        ("any(tag where label = 'new' and weight > 4)", [1, 2]),
        ("any(tag where label = 'new' and weight > 5)", []),  # vip weighs 9, and is another tag
        ("any(tag where label = 'vip' or weight = 1)", [1, 2, 3]),
        ("not any(tag where label = 'vip' or weight = 1)", [4, 5]),
        ("any(tag where not label = 'new')", [1, 2, 3]),
        ("any(tag where family.title = 'rank')", [1]),  # past the member
        ("any(tag).family.title = 'age'", [1, 2, 3]),
        ("any(tag where source = 'rule' and label = 'old')", [2]),  # a column of the bridge
        ("any(tag).source = 'rule'", [1, 2]),
    ],
)
def test_one_member_passes_the_whole_condition(built, test, kept):
    assert _kept(built, f"shop with {test}") == kept


def test_two_entries_may_be_passed_by_two_members(built):
    both = ["shop with any(tag).label = 'new'", "shop with any(tag).label = 'old'"]
    assert _kept(built, *both) == [2]
    assert _kept(built, both[0], "shop with not any(tag).label = 'old'") == [1]


def test_a_child_table_gives_what_its_count_measure_gives(built):
    for scope in ("", " over window", " over all time", " over 2026-02"):
        for where, zero in (("country = 'SE'", "= 0"), ("country = 'SE' and role = 'lead'", "> 0")):
            word = "not " if zero == "= 0" else ""
            time = {"from": "2026-01", "to": "2026-02"}
            new = _shops(built, f"shop with {word}any(clerk where {where}){scope}", time=time)
            old = _shops(built, f"shop with (clerks where {where}) {zero}{scope}", time=time)
            assert new == old


def test_a_member_dated_by_a_clock_is_read_in_the_window_unless_the_entry_says_otherwise(built):
    # shop 1's Swedish clerk was hired in 2025, shop 2's in February 2026
    swedish = "shop with any(clerk).country = 'SE'"
    window = {"from": "2026-01", "to": "2026-02"}
    assert _kept(built, swedish, time=window) == [2]
    assert _kept(built, f"{swedish} over all time", time=window) == [1, 2]
    assert _kept(built, swedish) == [1, 2]
    result = _ask(built, swedish, time={**window, "grain": "month"})
    assert [[str(day), units] for day, units in result.rows] == [["2026-02-01", 1]]
    assert result.for_[0].scope == "period"


@pytest.mark.parametrize(("member", "count"), [("review", "reviews"), ("clerk", "clerks")])
def test_members_counted_over_the_window_mark_the_end_of_their_days(built, member, count):
    # reviews are loaded through 2026-03-10; the last clerk was hired on 2026-02-10, and the last
    # sale was on 2026-02-05
    def marked(entry, last="2026-03", **time):
        result = _ask(built, entry, time={"from": "2026-01", "to": last, **time})
        return [(p.why, p.measures) for p in result.time.partial_periods]

    for scope in ("", " over window"):
        for word, zero in (("", "> 0"), ("not ", "= 0")):
            tested = marked(f"shop with {word}any({member}){scope}")
            assert tested == [("data_not_through", ["units", f"any({member})"])]
            # as the same cohort does when a count of those rows picks it
            counted = marked(f"shop with {count} {zero}{scope}")
            assert counted == [("data_not_through", ["units", count])]
    # days of the entry's own, or every day, say nothing of the window
    for scope in (" over 2026-01", " over all time"):
        assert marked(f"shop with any({member}){scope}") == [("data_not_through", ["units"])]
    assert marked(f"shop with any({member})", last="2026-02-05") == []
    by_month = marked(f"shop with {count} > 0", grain="month")
    assert marked(f"shop with any({member})", grain="month") == by_month


def test_a_window_after_the_days_of_the_members_says_so(built):
    window = {"from": "2026-03-20", "to": "2026-03-31"}
    text = render_text(_ask(built, "shop with any(review)", time=window))
    assert "The window lies after the coverage date (2026-03-10) for any(review)." in text


def test_a_clock_of_the_members_own_table_is_tested_by_its_name(built):
    assert _kept(built, "shop with any(clerk).hired_on >= 2026-02-01") == [2]
    assert _kept(built, "shop with any(clerk where hired_on = 2026-01)") == [1, 3]


def test_a_bridge_that_keeps_versions_is_read_as_of_now(built):
    # shop 1 left hall 1 when 2026 began, and shop 3 takes it in 2027
    assert _kept(built, "shop with any(hall)") == [1, 2]
    assert _kept(built, "shop with any(hall).size > 50") == [2]
    assert _kept(built, "shop with not any(hall).size > 50") == [1, 3, 4, 5]
    assert _kept(built, "shop with any(hall where terms = 'short')") == [1]
    earlier = {"now": "2025-06-01T00:00:00Z"}
    assert _kept(built, "shop with any(hall).size > 50", time=earlier) == [1, 2]
    result = _ask(built, "shop with any(hall)", time={"from": "2026-01", "to": "2026-02"})
    moments = {m.measure: [x.text for x in m.moments] for m in result.time.measures}
    assert moments["any(hall)"] == ["as of now"]
    assert result.for_[0].scope == "all_time"


def test_an_attribute_that_keeps_versions_is_read_as_of_now(built):
    # tag 1 is high since 2026 began, tag 3 was high until then
    assert _kept(built, "shop with any(tag).level = 'high'") == [1]
    earlier = {"now": "2025-06-01T00:00:00Z"}
    assert _kept(built, "shop with any(tag).level = 'high'", time=earlier) == [2, 3]


def test_an_entry_over_a_period_needs_a_clock(built):
    for entry in ("shop with any(tag) over window", "shop with any(hall) over 2026-01"):
        result = _ask(built, entry)
        assert (result.verdict, result.reason) == ("not_available", "unsupported")
        assert result.instead[0].means == "leave out over in the for entry"


def test_members_dated_by_two_clocks_are_asked_about(built):
    audit = "shop with any(visit).reason = 'audit'"
    asked = _ask(built, audit)
    assert asked.verdict == "more_than_one_meaning"
    assert [option.send for option in asked.options] == [
        {"time": {"clock": "began_on"}},
        {"time": {"clock": "ended_on"}},
    ]
    february = {"from": "2026-02", "to": "2026-02"}
    assert _shops(built, audit, time={"clock": "ended_on", **february}) == {1: 1}
    assert _shops(built, audit, time={"clock": "began_on", **february}) == {}


def test_a_role_with_many_members(built):
    # person 1 owns shops 1 to 3, and of them only shop 3 is in Oslo
    assert _kept(built, "owner with any(shop).city = 'Oslo'") == [1, 2, 3, 4, 5]
    assert _kept(built, "owner with any(shop).city = 'Lund'") == [1, 2, 3]


def test_the_same_members_of_two_entities(built):
    lund = "owner with any(shop).city = 'Lund'"
    assert _kept(built, lund, "shop with any(tag).label = 'new'") == [1, 2]


@pytest.mark.parametrize(
    ("entry", "reason", "says"),
    [
        ("shop with any(nope)", "not_defined", "nope is not an entity."),
        ("shop with any(owner)", "unsupported", "any() names an entity, never a role."),
        ("shop with any(shop)", "unsupported", "each shop is one."),
        ("sale with any(shop).city = 'Lund'", "unsupported", "each sale has one shop."),
        ("shop with any(tag).nope = 1", "not_defined", "tag has no attribute nope."),
        ("shop with any(item)", "unsupported", "kept for every day"),
        ("shop with any(person)", "no_route", "which person belongs to which shop"),
        ("tag with any(clerk)", "no_route", "Nothing declared reaches tag"),
    ],
)
def test_what_cannot_be_read_is_refused(built, entry, reason, says):
    result = _ask(built, entry)
    assert (result.verdict, result.reason) == ("not_available", reason)
    assert says in result.message


@pytest.mark.parametrize(
    ("entry", "problem", "fix"),
    [
        ("shop with any(tags)", "tags names a table.", "write the entity or role"),
        ("shop with any(tag).label = 1", "tag.label is a text column", "write tag.label = '1'"),
        (
            "shop with any(tag).label = 'a' and any(tag).weight = 1",
            "tests one member",
            "shop with any(tag where tag.label = 'a' and tag.weight = 1) when the same member",
        ),
        (
            "shop with any(tag).label = 'a' and any(clerk).role = 'b'",
            "tests one member",
            "one entry for each member tested",
        ),
        ("shop with any(tag where units > 1)", "units is a measure", "in for"),
    ],
)
def test_an_entry_that_does_not_read_says_what_to_write(built, entry, problem, fix):
    result = _ask(built, entry)
    assert result.verdict == "invalid_request"
    assert result.errors[0].at == "for[0]"
    assert problem in result.errors[0].problem and fix in result.errors[0].fix


def test_the_reply_says_what_was_tested(built):
    entry = "shop with not any(tag where label = 'vip')"
    result = _ask(built, entry)
    (found,) = result.for_
    assert (found.entry, found.entity, found.measure) == (entry, "shop", "any(tag)")
    assert (found.measure_where, found.comparison) == ("tag.label = 'vip'", "= 0")
    assert ([p.entities for p in found.passing], found.of) == ([4], 5)
    links = [d.name for d in result.definitions_used if d.kind == "link"]
    assert "shop <-> tag" in links
    assert f"For: {entry}, counted over all time." in render_text(result)


# ---------------------------------------------------------------- beside the rest of a call
def test_every_measure_and_the_listing_are_filtered_and_none_is_multiplied(built):
    entry = "shop with any(tag).label in ('vip', 'new')"
    result = _ask(built, entry, metrics=["units", "clerks", "shops"], by=["shop"])
    assert result.rows == [[1, 2, 2, 1], [2, 2, 1, 1]]
    listing = {"by": ["shop"], "for": [entry]}
    assert query(built.package, listing, connection=built.connection).rows == [[1], [2]]
    by_tag = _ask(built, "shop with any(tag).label = 'vip'", by=["any(tag).label"])
    assert by_tag.rows == [["new", 2], ["vip", 2]]


def test_shops_with_no_sales_are_listed_when_they_pass(built):
    march = {"from": "2026-03", "to": "2026-03"}
    entry = "shop with not any(tag).label = 'new'"
    assert _shops(built, entry, include_empty=True, time=march) == {3: 0, 4: 0, 5: 0}


# ---------------------------------------------------------------- the caller's view
def _under(**conditions):
    return CallerView(
        row_conditions={
            entity: RowCondition(where=f"{column} {op} :value", params={"value": value})
            for entity, (column, op, value) in conditions.items()
        }
    )


def test_a_member_the_caller_may_not_see_is_no_member(built):
    heavy = _under(tag=("weight", ">", 4))  # the tag old is not visible
    assert _kept(built, "shop with any(tag)", view=heavy) == [1, 2]
    assert _kept(built, "shop with not any(tag)", view=heavy) == [3, 4, 5]
    assert _kept(built, "shop with any(tag).label = 'old'", view=heavy) == []
    norwegian = _under(clerk=("country", "=", "NO"))
    assert _kept(built, "shop with any(clerk)", view=norwegian) == [1]


def test_a_parent_the_caller_may_not_see_is_not_counted(built):
    oslo = _under(shop=("city", "=", "Oslo"))
    entry = "shop with not any(tag).label = 'vip'"
    assert _kept(built, entry, view=oslo) == [3, 4]
    (found,) = _ask(built, entry, view=oslo).for_
    assert ([p.entities for p in found.passing], found.of) == ([2], 2)


def test_a_bridge_that_does_not_reach_the_callers_condition_is_refused(built):
    result = _ask(built, "shop with any(tag)", view=_under(clerk=("country", "=", "NO")))
    assert result.reason == "not_permitted"
    assert result.not_permitted.names == ["any(tag)"]


@pytest.mark.parametrize(
    ("hidden", "entry"),
    [
        ("tag", "shop with any(tag)"),
        ("tag", "shop with not any(tag where source = 'hand')"),
        ("tag.label", "shop with any(tag).label = 'vip'"),
        ("tag.label", "shop with any(tag where label = 'vip')"),
        ("label", "shop with any(tag where label = 'vip')"),
        ("source", "shop with any(tag).source = 'hand'"),
        ("hired_on", "shop with any(clerk).hired_on = 2026-01"),
        ("family", "shop with any(tag).family.title = 'age'"),
    ],
)
def test_a_hidden_name_is_refused_wherever_the_entry_writes_it(built, hidden, entry):
    refused = _ask(built, entry, view=CallerView(hidden_names=[hidden]))
    assert refused.reason == "not_permitted"
    unknown = CallerView(hidden_names=[hidden], hidden_as="not_defined")
    result = _ask(built, entry, view=unknown)
    assert (result.verdict, result.reason) == ("not_available", "not_defined")


def test_a_hidden_clock_does_not_date_the_members(built):
    view = CallerView(hidden_names=["hired_on"])
    window = {"from": "2026-01", "to": "2026-02"}
    assert _ask(built, "shop with any(clerk)", view=view, time=window).reason == "not_permitted"


# ---------------------------------------------------------------- days not known to be loaded
def test_members_whose_loaded_days_are_not_known_give_no_zero(built, loads):
    window = {"from": "2026-01", "to": "2026-02"}
    good, none = "shop with any(review).stars = 5", "shop with any(review).stars = 1"
    assert _kept(built, good, time=window) == [1]
    known = _ask(built, none, metrics=["sales"], time=window)
    assert known.rows == [[0]] and not known.not_measured
    assert [p.entities for p in known.for_[0].passing] == [0]
    loads()  # no line says which days the reviews table holds
    for entry in (none, "shop with (reviews where stars = 1) > 0"):  # as a count measure reads
        lost = _ask(built, entry, metrics=["sales"], time=window)
        assert lost.rows == [[None]]
        assert ("coverage", "unusable_dates") in [(n.check, n.reason) for n in lost.not_measured]
        assert lost.for_[0].passing is None
