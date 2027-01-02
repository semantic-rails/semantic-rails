"""Seeded calls held to plain SQL: groups with no rows, the least and the greatest value of a
dimension, and members in `for`, alone and together, by month and under a caller's view.

Each seed fills a small shop with random rows: shops with no sale, a tag given twice, blank keys,
keys that no table lists and blanks in every column. The calls are drawn from the same seed, so
every run asks the same ones. The right answer is the SQL of `Asked.sql`, written from
docs/QUERY_CALL.md. It reads each value by a subquery of its own and asks for a member with EXISTS.
It joins no tables to each other, so it cannot count a row twice.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import product

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query

SEEDS = range(6)
CALLS = 12  # for each seed
GRAPH = """\
entities: [shop, tag, clerk, sale]
links: {shop <-> tag: shop_tags, clerk -> shop: clerks, sale -> shop: sales}
"""
MODELS = {
    "shops": """\
table: shops
shared: true
keys: {shop_id: primary shop}
dimensions: [city, size, open]
""",
    "tags": """\
table: tags
shared: true
keys: {tag_id: primary tag}
dimensions: [label, weight]
""",
    "shop_tags": """\
table: shop_tags
shared: true
keys: {shop_id: foreign shop, tag_id: foreign tag}
""",
    "clerks": """\
table: clerks
shared: true
keys: {clerk_id: primary clerk, shop_id: foreign shop}
dimensions: [role]
""",
    "sales": """\
table: sales
shared: true
keys: {sale_id: primary sale, shop_id: foreign shop}
clocks: [sold_on]
dimensions: [channel]
measures:
  sales: count()
  units: sum(quantity)
  unit_price: avg(price)
  known_units: {is: sum(quantity), empty: blank}
  web_sales: count() where channel = 'web'
  paid_units: sum(quantity) where price > 0
""",
}
CITIES, SIZES, OPEN = ["Lund", "Oslo", "lund", None], [1, 3, 5, None], [True, False, None]
LABELS, WEIGHTS = ["vip", "VIP", "new", None], [1, 5, 9, None]
ROLES, CHANNELS = ["lead", "temp", None], ["web", "shop", "Web", None]
FIRST = dt.date(2025, 12, 28)  # of 95 days: to the end of March

# In the SQL below `s` is a sale, `{shop}` a shop's key, and each table stands in the schema `shop`.
OF_SHOP = "(SELECT o.{} FROM shop.shops o WHERE o.shop_id = s.shop_id)"
# the condition a measure has of its own
OWN = {"web_sales": "s.channel = 'web'", "paid_units": "s.price > 0"}
# a measure, or a formula over the sales that any of the call's measures counts: what it reads
MEASURES = {
    "sales": "count(*)",
    "units": "CASE WHEN count(*) = 0 THEN 0 ELSE sum(s.quantity) END",
    "unit_price": "avg(s.price)",
    "known_units": "sum(s.quantity)",
    "web_sales": f"count(*) FILTER (WHERE {OWN['web_sales']})",
    "paid_units": f"CASE WHEN count(*) FILTER (WHERE {OWN['paid_units']}) = 0 THEN 0"
    f" ELSE sum(s.quantity) FILTER (WHERE {OWN['paid_units']}) END",
}
FORMULAS = {
    "min(channel)": "min(s.channel)",
    "max(channel)": "max(s.channel)",
    "max(shop.size)": f"max({OF_SHOP.format('size')})",
    "min(shop.open)": f"min({OF_SHOP.format('open')})",
    "count_distinct(shop.city)": f"count(DISTINCT {OF_SHOP.format('city')})",
}
GROUPS = {"shop": "s.shop_id", "shop.city": OF_SHOP.format("city")}
# a condition: its test of a sale `s` and of the shop `o` that the sale names
WHERE = {
    "channel = 'web'": "COALESCE(s.channel = 'web', FALSE)",
    "channel != 'web'": "COALESCE(s.channel <> 'web', TRUE)",
    "shop.size > 2": "COALESCE(o.size > 2, FALSE)",
    "not (shop.city = 'Lund')": "NOT COALESCE(o.city = 'Lund', FALSE)",
    "shop.open = true or channel is null": "(COALESCE(o.open, FALSE) OR s.channel IS NULL)",
}
# a `for` entry: whether a shop passes it; `{tags}` are the tag rows that the caller may see
VIP = "j.tag_id IN (SELECT t.tag_id FROM shop.tags t WHERE t.label = 'vip')"
WEB = "(SELECT count(*) FROM shop.sales c WHERE c.shop_id = {shop} AND c.channel = 'web')"
FOR = {
    "shop with any(tag)": "EXISTS (SELECT 1 {tags})",
    "shop with any(tag).label = 'vip'": f"EXISTS (SELECT 1 {{tags}} AND {VIP})",
    "shop with not any(tag).label = 'vip'": f"NOT EXISTS (SELECT 1 {{tags}} AND {VIP})",
    "shop with not any(clerk where role = 'lead')": (
        "NOT EXISTS (SELECT 1 FROM shop.clerks c WHERE c.shop_id = {shop} AND c.role = 'lead')"
    ),
    "shop with any(sale).channel = 'web' over all time": f"{WEB} > 0",
    "shop with (sales where channel = 'web') < 1 over all time": f"{WEB} < 1",
    "shop with sales > 1 over all time": (
        "(SELECT count(*) FROM shop.sales c WHERE c.shop_id = {shop}) > 1"
    ),
}
# a caller's view: the condition on an entity, its value, and the members that pass it
VIEWS = {
    "light tags": ("tag", "weight < :it", 5, "SELECT t.tag_id FROM shop.tags t WHERE t.weight < 5"),
    "open shops": ("shop", "open = :it", True, "SELECT v.shop_id FROM shop.shops v WHERE v.open"),
}


@dataclass(frozen=True)
class Asked:
    metrics: list[str]
    by: str | None
    where: list[str]
    for_: list[str]
    window: bool
    by_month: bool
    include_empty: bool
    view: str | None

    def call(self):
        named = [m if m in MEASURES else {f"x{i}": m} for i, m in enumerate(self.metrics)]
        call = {"metrics": named, "where": self.where, "for": self.for_, "limit": 1000}
        if self.by:
            call |= {"by": [self.by], "include_empty": self.include_empty}
        time = {"now": "2026-04-10T00:00:00Z"}
        if self.window:
            time |= {"from": "2026-01", "to": "2026-03"}
        if self.by_month:
            time |= {"grain": "month", "fill": "zero"}
        return call | {"time": time}

    def caller_view(self):
        if self.view is None:
            return None
        entity, where, value, _ = VIEWS[self.view]
        return CallerView(row_conditions={entity: RowCondition(where=where, params={"it": value})})

    def _kept(self):
        """What a row `s` with a shop's key must pass, be it a sale or the shop itself."""
        tests = ["s.shop_id IS NOT NULL"] if self.for_ else []
        if self.view == "open shops":
            tests.append(f"s.shop_id IN ({VIEWS[self.view][3]})")
        tags = "FROM shop.shop_tags j WHERE j.shop_id = s.shop_id AND j.tag_id IS NOT NULL"
        if self.view == "light tags":
            tags += f" AND j.tag_id IN ({VIEWS[self.view][3]})"
        tests += [FOR[entry].format(shop="s.shop_id", tags=tags) for entry in self.for_]
        # a row whose shop no table lists passes no condition on the shop, `not` and `!=` included
        for test in (WHERE[condition] for condition in self.where):
            shop = f"EXISTS (SELECT 1 FROM shop.shops o WHERE o.shop_id = s.shop_id AND {test})"
            tests.append(shop if "o." in test else test)
        return tests

    def sql(self):
        period = "date_trunc('month', s.sold_on)" if self.by_month else "NULL::DATE"
        group = GROUPS[self.by] if self.by else "NULL"
        sold = [
            " OR ".join(OWN.get(metric, "TRUE") for metric in self.metrics if metric in MEASURES)
        ]
        if self.by_month:
            sold.append("s.sold_on IS NOT NULL")
        if self.window:
            sold.append("s.sold_on BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'")
        # a shop is listed if it passes what reads the shop alone
        of_shop = replace(self, where=[c for c in self.where if "s." not in WHERE[c]])
        # the periods run from the window's first, or the first with a row, to the last sale's
        first = "DATE '2026-01-01'" if self.window else "(SELECT min(p) FROM sold)"
        until = "least(last, DATE '2026-03-01')" if self.window else "last"
        seen = replace(self, where=[], for_=[])
        parts = {
            "sold": f"SELECT s.*, {period} AS p, {group} AS g FROM shop.sales s"
            f" WHERE {_all(sold + self._kept())}",
            "members": f"SELECT DISTINCT {group} AS g FROM shop.shops s"
            f" WHERE {_all(of_shop._kept())}",
            "through": "SELECT date_trunc('month', max(s.sold_on)) AS last FROM shop.sales s"
            f" WHERE {_all(seen._kept())}",
            "months": f"SELECT unnest(generate_series({first}, {until}, INTERVAL 1 MONTH)) AS p"
            " FROM through WHERE last IS NOT NULL",
        }
        months = "months" if self.by_month else "(SELECT NULL::DATE AS p)"
        listed = ["SELECT DISTINCT p, g FROM sold"]
        if not self.by:  # with no group every month is listed, and with no month there is one row
            listed.append(f"SELECT p, NULL FROM {months}")
        elif self.by_month:
            listed.append("SELECT p, g FROM months CROSS JOIN (SELECT DISTINCT g FROM sold)")
        if self.by and self.include_empty:
            listed.append(f"SELECT p, g FROM {months} CROSS JOIN members")
        parts["listed"] = " UNION ".join(listed)
        here = "s.p IS NOT DISTINCT FROM l.p AND s.g IS NOT DISTINCT FROM l.g"
        shown = ["l.p"] * self.by_month + ["l.g"] * bool(self.by)
        values = [(MEASURES | FORMULAS)[metric] for metric in self.metrics]
        shown += [f"(SELECT {value} FROM sold s WHERE {here})" for value in values]
        return (
            f"WITH {', '.join(f'{name} AS ({text})' for name, text in parts.items())}"
            f" SELECT {', '.join(shown)} FROM listed l ORDER BY l.p NULLS LAST, l.g NULLS LAST"
        )


def _all(tests):
    return " AND ".join(f"({test})" for test in tests) or "TRUE"


def _tables(draw):
    """A primary key is never blank and never twice. Every other column may hold anything."""

    def some(most):
        return sorted(draw.sample(range(1, most + 1), draw.randint(1, most)))

    def key(most):
        return draw.choice([None, None, *range(1, most + 1)])

    def day():
        return None if draw.random() < 0.1 else FIRST + dt.timedelta(days=draw.randrange(95))

    def number():
        return draw.choice([None, 0, 2, 5])

    return {
        "shops": (
            [("shop_id", "int"), ("city", "text?"), ("size", "int?"), ("open", "bool?")],
            [(n, draw.choice(CITIES), draw.choice(SIZES), draw.choice(OPEN)) for n in some(6)],
        ),
        "tags": (
            [("tag_id", "int"), ("label", "text?"), ("weight", "int?")],
            [(n, draw.choice(LABELS), draw.choice(WEIGHTS)) for n in some(4)],
        ),
        "shop_tags": (
            [("shop_id", "int?"), ("tag_id", "int?")],
            [(key(7), key(5)) for _ in range(draw.randint(0, 9))],
        ),
        "clerks": (
            [("clerk_id", "int"), ("shop_id", "int?"), ("role", "text?")],
            [(n, key(7), draw.choice(ROLES)) for n in some(7)],
        ),
        "sales": (
            [
                ("sale_id", "int"),
                ("shop_id", "int?"),
                ("sold_on", "date?"),
                ("channel", "text?"),
                ("quantity", "int?"),
                ("price", "int?"),
            ],
            [(n, key(7), day(), draw.choice(CHANNELS), number(), number()) for n in some(20)],
        ),
    }


def _asked(draw):
    measures = draw.choice(
        [draw.sample(sorted(MEASURES), 1), draw.sample(sorted(MEASURES), 2), [*OWN]]
    )
    return Asked(
        metrics=measures + draw.sample(sorted(FORMULAS), draw.randint(0, 2)),
        by=draw.choice([None, "shop", "shop", "shop.city", "shop.city"]),
        where=draw.sample(sorted(WHERE), draw.choice([0, 0, 1, 2])),
        for_=draw.sample(sorted(FOR), draw.choice([0, 1, 1, 2])),
        window=draw.random() < 0.5,
        by_month=draw.random() < 0.5,
        include_empty=draw.random() < 0.7,
        view=draw.choice([None, None, *VIEWS]),
    )


def _plain(value):
    if isinstance(value, dt.date):
        return value.isoformat()[:10]
    return round(float(value), 6) if isinstance(value, float | Decimal) else value


@pytest.mark.parametrize("seed", SEEDS)
def test_the_answer_is_what_plain_sql_finds(seed, duckdb_built, tmp_path):
    draw = random.Random(seed)
    shop = duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables=_tables(draw))
    calls = [_asked(draw) for _ in range(CALLS)]
    with duckdb.connect(shop.connection["path"], read_only=True) as con:
        right = [con.execute(asked.sql()).fetchall() for asked in calls]
    for asked, rows in zip(calls, right, strict=True):
        reply = query(
            shop.package,
            asked.call(),
            connection=shop.connection,
            caller_view=asked.caller_view(),
        )
        assert reply.rows is not None, (asked, reply.message, reply.errors)
        found = [[_plain(value) for value in row] for row in reply.rows]
        assert found == [[_plain(value) for value in row] for row in rows], asked


def test_the_seeds_ask_for_everything():
    """Every metric, condition, entry and view is drawn beside groups with no rows."""
    calls = []
    for seed in SEEDS:
        draw = random.Random(seed)
        _tables(draw)
        calls += [_asked(draw) for _ in range(CALLS)]
    filled = [asked for asked in calls if asked.by and asked.include_empty]
    assert {metric for asked in filled for metric in asked.metrics} == {*MEASURES, *FORMULAS}
    assert {condition for asked in filled for condition in asked.where} == set(WHERE)
    assert {entry for asked in filled for entry in asked.for_} == set(FOR)
    assert {asked.view for asked in filled} == {None, *VIEWS}
    assert {(asked.window, asked.by_month) for asked in filled} == set(
        product([True, False], repeat=2)
    )
