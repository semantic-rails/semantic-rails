"""A reply under a caller's view depends only on what the view shows.

Data and calls are drawn at random from a seed, and asked in three ways:

- **Hidden rows.** Two databases hold the same shown rows, and one of them holds rows the view hides
  too. Every reply is the same from both: verdict, rows, messages, errors, checks, SQL, what
  `values` lists, what `export` writes, and each statement an executor is sent.
- **No hidden row.** Where the view hides no row, it changes no answer.
- **Hidden names.** A name gets one reply however the view spells it, and one verdict with either
  `hidden_as`. An answer that hides a name has the rows it has without the view.

A desk (`Desk`) sets the sizes, the zone, the condition and whether some shown row holds a value
the package cannot compute. The hidden rows hold the values at the ends of each column: blank, zero,
negative, the largest number, text that is no number, the first and the last day, a key no table has.

The seed is fixed. `SR_REPLY_SEEDS=20` asks the first 20 seeds:

    SR_REPLY_SEEDS=20 uv run pytest tests/query/test_caller_view_replies.py
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, export, query, render_text, values

SEEDS = range(int(os.environ.get("SR_REPLY_SEEDS", "1")))
NOW = "2026-03-01T00:00:00Z"
LARGEST = 9223372036854775807

GRAPH = """\
entities: [area, account, ticket, office]
links:
  account -> area: accounts
  ticket -> account: tickets
"""
MODELS = {
    "areas": """\
table: areas
shared: true
derived:
  grade_number: cast(grade, 'integer')
keys:
  area_id: primary area
dimensions: [title, grade, grade_number]
""",
    "accounts": """\
table: accounts
derived:
  code_number: cast(code, 'integer')
  size_twice: size * 2
  size_log: ln(size)
  per_size: 100 / size
  renewed: date_add('month', 1, joined)
  sized: if(size > 10, 'big', 'small')
keys:
  account_id: primary account
  area_id: foreign area
clocks: [joined]
dimensions: [company, region, code, size, active, code_number, size_twice, size_log, per_size,
             renewed, sized]
measures:
  accounts: count()
  sizes: sum(size)
  codes: sum(cast(code, 'integer'))
  coded: count() where code_number > 3
  widest_root: max(sqrt(size))
  widest: max(size_twice)
""",
    "account_plans": """\
table: account_plans
derived:
  plan_number: cast(plan, 'integer')
keys:
  account_id: unique account
valid: [valid_from, valid_to]
dimensions: [plan, plan_number]
""",
    "tickets": """\
table: tickets
derived:
  note_number: cast(note, 'integer')
  raised_week: date_trunc('week', raised_at)
keys:
  ticket_id: primary ticket
  account_id: foreign account
clocks: [raised_at, closed_at]
dimensions: [subject, note, minutes, note_number, raised_week]
measures:
  tickets: count() by raised_at
  time_spent: sum(minutes) by raised_at
  notes: sum(cast(note, 'integer')) by raised_at
  noted: count() where note_number > 1 by raised_at
  holders: count_distinct(account) by raised_at
  open_days: avg(date_diff('day', raised_at, closed_at)) by raised_at
  closed: count() by closed_at
""",
    "offices": """\
table: offices
shared: true
keys:
  office_id: primary office
  owner_id: foreign account as owner
dimensions: [city]
measures:
  offices: count()
""",
    "balances": """\
table: balances
keys:
  account_id: foreign account
clocks: [balance_day, loaded_day]
snapshot: {of: account, every: balance_day}
dimensions: [book]
measures:
  balance: last(amount) as usd
""",
}
METRICS = """\
per_holder: tickets / holders
usual: avg(tickets per account)
lately: rolling(tickets, 7 days)
so_far: running(time_spent)
change: tickets - previous(tickets)
part: share(tickets)
turned: conversion(tickets, closed per account, within 20 days)
"""

# ---------------------------------------------------------------- the rows
# Of each column its kind, the values the shown rows hold and those the hidden ones do.
Column = tuple[str, list[Any], list[Any]]
DAYS = [f"2026-0{month}-{day:02d}" for month in (1, 2) for day in (2, 9, 20, 28)]
ENDS = ["0001-01-01", "1899-12-30", "2026-01-09", "9999-12-31"]
TIMES = [f"{day} {hour}" for day in DAYS for hour in ("10:00:00", "23:30:00")]
END_TIMES = [f"{day} {hour}" for day in ENDS for hour in ("00:00:00", "23:59:59")]
NO_NUMBER = ["n/a", "", "1e400", "99999999999999999999", "8"]
COLUMNS: dict[str, dict[str, Column]] = {
    "areas": {
        "title": ("text", ["north", "south"], ["omega", ""]),
        "grade": ("text", ["1", "2", "3"], NO_NUMBER),
    },
    "accounts": {
        "area_id": ("int?", [1, 2, None], [1, 900, 555, None]),
        "company": ("text?", ["Alfa", "Beta", "Gamma", "Delta"], ["Omega", "Sigma", "", None]),
        "code": ("text?", ["1", "2", "7", "12"], [*NO_NUMBER, None]),
        "size": ("bigint?", [4, 12, 30, 57, None], [0, -5, LARGEST, -LARGEST, None]),
        "active": ("bool?", [True, False], [True, None]),
        "joined": ("date", DAYS, ENDS),
    },
    "account_plans": {
        "valid_from": ("timestamp", ["2025-01-01 00:00:00"], ["0001-01-01 00:00:00"]),
        "valid_to": ("timestamp?", [None, "2100-01-01 00:00:00"], [None, "9999-12-31 00:00:00"]),
        "plan": ("text", ["1", "2", "3"], NO_NUMBER),
    },
    "tickets": {
        "raised_at": ("timestamp", TIMES, END_TIMES),
        "closed_at": ("timestamp?", [*TIMES, None], [*END_TIMES, None]),
        "subject": ("text?", ["login", "bill", "reset"], ["move", "", None]),
        "note": ("text", ["1", "2", "5"], NO_NUMBER),
        "minutes": ("bigint", [5, 10, 40], [0, -7, LARGEST]),
    },
    "offices": {"city": ("text", ["Oslo", "Lima"], ["Rome"])},
    "balances": {
        "balance_day": ("date", DAYS, ENDS),
        "loaded_day": ("date", DAYS, ENDS),
        "book": ("text", ["a", "b"], ["move"]),
        "amount": ("money", ["10.00", "22.50"], ["0.00", "-9.00", "99999999.99"]),
    },
}
KEYS = {
    "areas": ["area_id"],
    "accounts": ["account_id", "region"],
    "account_plans": ["account_id"],
    "tickets": ["ticket_id", "account_id"],
    "offices": ["office_id", "owner_id"],
    "balances": ["account_id"],
}
KINDS = {name: column[0] for table in COLUMNS.values() for name, column in table.items()}
# What a shown row holds that the package cannot compute with.
STOPS = {
    ("accounts", "code"): ["n/a"],
    ("accounts", "size"): [0, -5, LARGEST],
    ("areas", "grade"): ["?"],
    ("account_plans", "plan"): ["none"],
    ("tickets", "note"): ["x"],
}


# The columns computed from those; `code` is always one of them.
STOPPED = [*["code_number"] * 5, "size_twice", "size_log", "note_number", "plan_number"]


@dataclass(frozen=True)
class Desk:
    accounts: int
    tickets: int
    hidden: int
    zone: str = "UTC"
    region: Any = "EU"
    by_area: bool = False  # a second condition, on the area an account is in
    stops: bool = False


DESKS = [
    Desk(8, 30, 6, region=["APAC", "EU"], by_area=True),
    Desk(12, 40, 600, zone="Europe/Oslo", stops=True),
    Desk(700, 6, 600, region=["APAC", "EU"], stops=True),
    Desk(3000, 900, 40, stops=True),
]


def _desks(seed: int) -> list[Desk]:
    """The desks above for the first seed, and any for another."""
    pick = random.Random(f"desks {seed}")
    drawn = [
        Desk(
            accounts=pick.choice([5, 40, 700, 3000]),
            tickets=pick.choice([1, 6, 60, 900, 4000]),
            hidden=pick.choice([1, 6, 600, 3000]),
            zone=pick.choice(["UTC", "UTC", "Europe/Oslo", "America/New_York"]),
            region=pick.choice(["EU", ["APAC", "EU"]]),
            by_area=pick.random() < 0.3,
            stops=pick.random() < 0.6,
        )
        for _ in DESKS
    ]
    return drawn if seed else DESKS


def _rows(pick: random.Random, desk: Desk, hidden: bool) -> dict[str, list[tuple[Any, ...]]]:
    """The rows a view of `desk` shows, or rows it hides."""

    def row(table: str, *keys: Any, **given: Any) -> tuple[Any, ...]:
        drawn = {name: pick.choice(c[2 if hidden else 1]) for name, c in COLUMNS[table].items()}
        return (*keys, *(drawn | given).values())

    shown = range(1, desk.accounts + 1)
    if not hidden:
        placed = {"area_id": 1} if desk.by_area else {}  # a condition hides who has none
        found = {
            "areas": [row("areas", key) for key in (1, 2)],
            "accounts": [row("accounts", key, "EU", **placed) for key in shown],
            "account_plans": [row("account_plans", key) for key in shown if key % 5],
            "tickets": [
                row("tickets", 1 + i, 1 + i * 7 % desk.accounts) for i in range(desk.tickets)
            ],
            "offices": [row("offices", 1 + i, pick.choice([1, 2, 90001])) for i in range(6)],
            "balances": [row("balances", pick.choice(shown[:20])) for _ in range(30)],
        }
        if desk.stops:
            first, *others = STOPS
            for i, (table, name) in enumerate([first, pick.choice(others)]):
                place = [*KEYS[table], *COLUMNS[table]].index(name)
                at = i % len(found[table])
                row_kept = found[table][at]
                value = pick.choice(STOPS[table, name])
                found[table][at] = (*row_kept[:place], value, *row_kept[place + 1 :])
        return found
    keys = range(90001, 90001 + desk.hidden)
    found = {
        "areas": [row("areas", 900, title="omega")] if desk.by_area else [],
        # one key stands twice
        "accounts": [
            row("accounts", key, "US", **({} if key % 2 or not desk.by_area else {"area_id": 900}))
            for key in (*keys, 90001)
        ],
        "account_plans": [row("account_plans", key) for key in keys],
        # of a hidden account, of one no table has, and of none
        "tickets": [
            row("tickets", 90000 + i, 555555 if i % 9 == 1 else None if i % 9 == 2 else keys[i])
            for i in range(desk.hidden)
        ],
        "offices": [],
        "balances": [row("balances", key) for key in keys],
    }
    return found


def _tables(*parts: dict[str, list[tuple[Any, ...]]]) -> dict[str, Any]:
    keys = {"region": "text", "account_id": "int?"}
    return {
        table: (
            [
                *((k, keys.get(k, "int")) for k in KEYS[table]),
                *((n, c[0]) for n, c in more.items()),
            ],
            [row for part in parts for row in part[table]],
        )
        for table, more in COLUMNS.items()
    }


class Executor:
    """A host's own way to the warehouse; `sent` keeps each statement it is given."""

    supports_parameters = True

    def __init__(self, database: Any) -> None:
        self.database = database
        self.sent: list[str] = []

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.sent.append(f"{sql} {list(params)}")
        cursor = self.database.execute(sql, list(params))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


@dataclass(frozen=True)
class World:
    desk: Desk
    seed: int
    package: Any
    # Of the shown rows only, and of the hidden ones too: a connection, and a copy held open.
    connections: list[dict[str, Any]]
    copies: list[Any]

    def view(self, **more: Any) -> CallerView:
        region = self.desk.region
        test = "region = :region" if isinstance(region, str) else "region in (:region)"
        conditions = {"account": RowCondition(where=test, params={"region": region})}
        if self.desk.by_area:
            conditions["area"] = RowCondition(where="title != :title", params={"title": "omega"})
        return CallerView(row_conditions=conditions, **more)


@pytest.fixture(
    scope="module",
    params=[(seed, desk) for seed in SEEDS for desk in _desks(seed)],
    ids=lambda p: f"{p[0]}-{p[1].accounts}-{p[1].tickets}-{p[1].hidden}",
)
def world(request, tmp_path_factory, duckdb_built):
    duckdb = pytest.importorskip("duckdb")
    seed, desk = request.param
    pick = random.Random(f"rows {seed} {desk}")
    shown, hidden = _rows(pick, desk, False), _rows(pick, desk, True)
    root = tmp_path_factory.mktemp("desk")
    built = [
        duckdb_built(
            root / name,
            graph=GRAPH,
            models=MODELS,
            tables=_tables(*parts),
            metrics=METRICS,
            name="desk",
            timezone=desk.zone,
        )
        for name, parts in (("shown", [shown]), ("all", [shown, hidden]))
    ]
    connections = [one.connection for one in built]
    copies = []
    for i, connection in enumerate(connections):
        copied = shutil.copy(connection["path"], root / f"copy_{i}.duckdb")
        copies.append(duckdb.connect(str(copied), read_only=True))
    yield World(desk, seed, built[0].package, connections, copies)
    for copy in copies:
        copy.close()


# ---------------------------------------------------------------- the calls
ACCOUNT = ["company", "region", "code", "size", "active", "sized"]
ACCOUNT_COMPUTED = ["code_number", "size_twice", "size_log", "per_size", "renewed"]
PLAN = "account.plan_number"  # of the plan that held on the row's day
AREA = ["area.title", "area.grade"]


def _of(prefix: str, names: list[str]) -> list[str]:
    return [f"{prefix}.{name}" for name in names]


@dataclass(frozen=True)
class Subject:
    """What a call counts, and the names it may group and filter by."""

    metrics: list[str]
    stored: list[str]
    computed: list[str]
    any_of: str = ""
    dated: bool = True


SUBJECTS = [
    Subject(
        ["accounts", "sizes", "codes", "coded", "widest_root", "widest"],
        [*ACCOUNT, "account.plan", *AREA],
        [*ACCOUNT_COMPUTED, PLAN, "area.grade_number"],
        any_of="any(ticket).",
    ),
    Subject(
        ["tickets", "tickets", "time_spent", "notes", "noted", "holders", "open_days", "closed"]
        + ["per_holder", "usual", "lately", "so_far", "change", "part", "turned"],
        ["subject", "note", "minutes", "raised_week", "account.plan"]
        + _of("account", ACCOUNT + AREA),
        ["note_number", PLAN, *_of("account", [*ACCOUNT_COMPUTED, "area.grade_number"])],
    ),
    Subject(
        ["offices"],
        ["city", *_of("owner", ACCOUNT)],
        _of("owner", ACCOUNT_COMPUTED),
        dated=False,
    ),
    Subject(["balance"], ["book", *_of("account", ACCOUNT)], _of("account", ACCOUNT_COMPUTED)),
]
NUMBERS = {
    *["size", "minutes", "code_number", "size_twice", "size_log", "per_size"],
    *["plan_number", "note_number", "grade_number"],
}
TIMED = {"renewed", "raised_week"}
OTHER = [
    *["5", "0.5", "7.00000000000000000000000001", "99999999999999999999999", "true", "2026-01"],
    *["'7'", "'n/a'", "'2024-02-30'", "'99999999999999999999999'", "null"],
]


def _literal(pick: random.Random, name: str) -> str:
    """One of the column's own type, or now and then of any."""
    column = name.rsplit(".", 1)[-1]
    if pick.random() < 0.12:
        return pick.choice(OTHER)
    if column in NUMBERS:
        return pick.choice(["3", "0", "12", "50", "-5", "0.5", str(LARGEST)])
    if column in TIMED:
        return pick.choice(["'2026-01-31'", "'2026-02-02'", "'0001-01-01'"])
    if column == "active":
        return pick.choice(["true", "false"])
    held = next((t[column] for t in COLUMNS.values() if column in t), ("", ["big"], ["small"]))
    return f"'{pick.choice([v for v in [*held[1], *held[2]] if v is not None])}'"


def _condition(pick: random.Random, names: list[str]) -> str:
    name = pick.choice(names)
    literal = _literal(pick, name)
    if literal == "null":
        return f"{name} is {pick.choice(['', 'not '])}null"
    kind = pick.random()
    if kind < 0.12:
        return f"{name} in ({literal}, {_literal(pick, name).replace('null', '0')})"
    if kind < 0.2:
        return f"not {name} {pick.choice(['=', '<', '>='])} {literal}"
    if kind < 0.25:
        return f"{name} {pick.choice(['=', '<'])} {pick.choice(names)}"
    if kind < 0.3:
        return f"({name} = {literal} or {_condition(pick, names)})"
    return f"{name} {pick.choice(['=', '!=', '<', '>', '<=', '>='])} {literal}"


# Texts only the hidden rows hold.
FEW = {"company": "Omega", "subject": "move", "code": "n/a", "note": "n/a", "book": "move"}


def _passed_by_few(pick: random.Random, subject: Subject) -> str:
    """A condition on a text that few of the shown rows pass, or none."""
    own = [name for name in subject.stored if name in FEW]
    looked_up = [name for name in subject.stored if name.rsplit(".", 1)[-1] in FEW]
    name = pick.choice(own if own and pick.random() < 0.8 else looked_up)
    word = FEW[name.rsplit(".", 1)[-1]]
    kind = pick.choice(["=", "starts_with", "starts_with", "contains", "contains"])
    return f"{name} {kind} '{word if kind == '=' else word[:2].lower()}'"


def _time(pick: random.Random) -> dict[str, Any]:
    time: dict[str, Any] = {"now": NOW}
    if pick.random() < 0.4:
        time |= {"from": "2026-01", "to": pick.choice(["2026-01", "2026-02"])}
    if pick.random() < 0.35:
        time["grain"] = pick.choice(["day", "week", "month"])
        if pick.random() < 0.3:
            time["fill"] = "zero"
    return time


# What is beside a condition few rows pass, dealt in turn: a computed value, or a text and a literal
# of another type. Every other call has any conditions.
BESIDE = ["computed", "", "literal", "computed", ""]


def draw(pick: random.Random, beside: str = "") -> dict[str, Any]:
    """A call: conditions in one of the places a call takes them, then what else it may ask."""
    subject = pick.choice([*SUBJECTS, SUBJECTS[1], SUBJECTS[1]])
    names = [*subject.stored, *subject.computed]
    tests = [_condition(pick, names) for _ in range(pick.choice([1, 1, 2]))]
    if beside:
        if beside == "computed":
            column = pick.choice(STOPPED)
            named = next((n for n in subject.computed if n.endswith(column)), subject.computed[0])
            literal = _literal(pick, named).replace("null", "0")
        else:
            named = pick.choice([n for n in subject.stored if n.rsplit(".", 1)[-1] in FEW])
            literal = pick.choice(["5", "0.5", "true"])
        other = f"{named} {pick.choice(['=', '!=', '<', '>='])} {literal}"
        tests = [_passed_by_few(pick, subject), other]
        pick.shuffle(tests)
    metric = pick.choice(subject.metrics[:1] if beside else subject.metrics)
    call: dict[str, Any] = {
        "metrics": [metric],
        "time": _time(pick) if subject.dated else {"now": NOW},
    }
    if metric in ("lately", "so_far", "change"):  # which step over periods
        call["time"]["grain"] = "day"
    if metric == "balance" and pick.random() < 0.9:  # of the two its table has
        call["time"]["clock"] = "balance_day"
    place = pick.choice([*["where"] * 4, "metric", "having", "for", "group"])
    if place == "for" and not subject.dated:
        place = "where"
    if place == "where":
        call["where"] = tests if pick.random() < 0.7 else [" and ".join(tests)]
    elif place == "metric":
        call["metrics"].insert(0, {"some": f"{subject.metrics[0]} where {' and '.join(tests)}"})
        if pick.random() < 0.3:
            call["metrics"].append({"rate": f"some / {subject.metrics[0]}"})
    elif place == "having":
        name = pick.choice(subject.computed)
        call |= {"by": [name], "where": tests[:1], "having": [_condition(pick, [name])]}
    elif place == "for":
        passed = _passed_by_few(pick, SUBJECTS[1])
        asked = pick.choice([passed, f"{passed} and {_condition(pick, SUBJECTS[1].computed)}"])
        inner = pick.choice([f"(tickets where {asked}) > 0", "time_spent > 20", "tickets > 1"])
        call["for"] = [f"account with {inner}"]
    else:
        call |= {"by": [pick.choice(subject.computed)], "where": tests[:1]}
    if "by" not in call and pick.random() < 0.4:
        call["by"] = [pick.choice(names)]
        if subject.any_of and pick.random() < 0.5:
            call["by"] = [subject.any_of + pick.choice(["subject", "note_number", "minutes"])]
    if "by" in call and pick.random() < 0.2:
        call["order"] = [f"{call['by'][0]} desc"]
    if pick.random() < 0.1:
        call["limit"] = 2
    if "by" in call and pick.random() < 0.12:  # a listing
        for part in ("metrics", "for", "having", "time"):
            call.pop(part, None)
    return call


# ---------------------------------------------------------------- the replies
def _plain(told: str, timed: bool = True) -> str:
    """Without the clock's own readings; a listing takes no moment, and reads it from the clock."""
    told = re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:[0-9.]+Z", "NOW", told)
    return told if timed else re.sub(r"20\d\d-\d\d-\d\d \d\d:\d\d:[0-9.]+", "NOW", told)


def told_by(result: Any, timed: bool = True) -> str:
    """Everything a caller is told."""
    told = result.model_dump(mode="json", by_alias=True, exclude={"seconds"})
    if told.get("time"):
        told["time"].pop("now", None)
    text = render_text(result, include=["definitions", "sql"])
    return _plain(json.dumps(told, sort_keys=True) + text, timed)


def _asked(
    world: World, call: dict[str, Any], view: CallerView | None, way: str, folder: Any
) -> list[tuple[str, str]]:
    """The verdict and the reply from each database, asked one way."""
    found = []
    for i, connection in enumerate(world.connections):
        if way == "export":
            path = folder / f"{i}.csv"
            path.unlink(missing_ok=True)
            given = export(world.package, call, path, connection=connection, caller_view=view)
            wrote = path.read_text() if path.exists() else "no file"
            told = _plain(json.dumps(given.model_dump(mode="json", exclude={"seconds"})))
            found.append((given.verdict, told.replace(str(path), "FILE") + wrote))
            continue
        executor = Executor(world.copies[i])
        by = executor if way == "executor" else connection
        result, timed = query(world.package, call, connection=by, caller_view=view), "time" in call
        sent = _plain("\n".join(executor.sent), timed)
        found.append((result.verdict, told_by(result, timed) + sent))
    return found


HIDEABLE = ["account.company", "subject", "account.code_number", "area", "raised_at", "codes"]


def _some_view(pick: random.Random, world: World) -> CallerView:
    """The view of the desk, now and then with a hidden name, or with no SQL shown."""
    hidden = {pick.choice(HIDEABLE)} if pick.random() < 0.15 else set()
    return world.view(
        hidden_names=frozenset(hidden),
        hidden_as=pick.choice(["not_permitted", "not_defined"]),
        sees_sql=pick.random() < 0.7,
    )


def rows_hidden(world: World, folder: Any, count: int) -> Iterator[tuple[Any, list[Any]]]:
    """Each call, and its reply from the database with the shown rows and from the other."""
    pick = random.Random(f"calls {world.seed} {world.desk}")
    for i in range(count):
        call, view = draw(pick, BESIDE[i % len(BESIDE)]), _some_view(pick, world)
        way = pick.choice([*["executor"] * 5, "connection", "export"])
        yield (way, call), _asked(world, call, view, way, folder)


def values_listed(world: World, count: int) -> Iterator[tuple[Any, list[Any]]]:
    pick = random.Random(f"values {world.seed} {world.desk}")
    for name in pick.sample([*SUBJECTS[1].stored, *SUBJECTS[1].computed], count):
        search, view = pick.choice([None, None, "7", "om", "a"]), _some_view(pick, world)
        listed = [
            values(world.package, name, search=search, connection=connection, caller_view=view)
            for connection in world.connections
        ]
        yield (name, search), [one.model_dump_json(exclude={"seconds"}) for one in listed]


def no_row_hidden(world: World, count: int) -> Iterator[tuple[Any, list[Any]]]:
    """Each call of the shown rows only, and its answer with the view and without it."""
    pick = random.Random(f"no hidden row {world.seed} {world.desk}")
    for _ in range(count):
        call = draw(pick)
        given = [
            query(world.package, call, connection=Executor(world.copies[0]), caller_view=view)
            for view in (world.view(), None)
        ]
        if given[0].verdict != "invalid_request":  # a literal of another type than its column's
            yield call, [(g.verdict, g.rows, g.rows_total, g.not_measured) for g in given]


def test_a_reply_depends_only_on_the_rows_shown(world, tmp_path):
    verdicts: Counter[str] = Counter()
    for asked, (shown, both) in rows_hidden(world, tmp_path, 20):
        assert shown == both, asked
        verdicts[shown[0]] += 1
    # another seed than the first may draw few calls that have an answer
    assert verdicts["defined"] + verdicts["composed"] > (0 if world.seed else 4), verdicts


def test_values_depend_only_on_the_rows_shown(world):
    for asked, (shown, both) in values_listed(world, 5):
        assert shown == both, asked


def test_a_view_that_hides_no_row_changes_no_answer(world):
    """A call may be refused under a view, and may fail where some value cannot be computed, since
    each value is computed first. An answer is the same."""
    answered = 0
    for call, (viewed, plain) in no_row_hidden(world, 12):
        refused = viewed[0] == "not_available" or (world.desk.stops and viewed[0] == "failed")
        assert viewed == plain or refused, call
        answered += viewed[1] is not None
    assert answered > 3 or world.desk.stops


# ---------------------------------------------------------------- hidden names
# Each name, and the ways a view may write it.
SPELLED = [
    ("subject", "ticket.subject"),
    ("minutes", "ticket.minutes"),
    ("note", "ticket.note"),
    ("note_number", "ticket.note_number"),
    ("company", "account.company"),
    ("code", "account.code"),
    ("size", "account.size"),
    ("active", "account.active"),
]
CLOCKS = ["balance_day", "loaded_day", "raised_at", "closed_at", "joined"]


def _naming(pick: random.Random, name: str) -> dict[str, Any]:
    """A call that has something to do with `name`, a column or a clock."""
    clocked = {"balance_day": "balance", "loaded_day": "balance", "joined": "accounts"}
    if name in CLOCKS:
        call: dict[str, Any] = {"metrics": [clocked.get(name, pick.choice(["tickets", "closed"]))]}
        call["time"] = {"now": NOW} | pick.choice([{}, {}, {"grain": "month"}, {"from": "2026-01"}])
        if pick.random() < 0.3:
            call["time"]["clock"] = pick.choice(CLOCKS)
        return call
    call = draw(pick)
    if pick.random() < 0.7:
        test = _condition(pick, [name])
        metric = "tickets" if name in COLUMNS["tickets"] or name == "note_number" else "accounts"
        call = {"metrics": [metric], "time": {"now": NOW}} | pick.choice(
            [{"by": [name]}, {"where": [test]}, {"metrics": [{"some": f"{metric} where {test}"}]}]
        )
    elif pick.random() < 0.5:  # a measure whose own line reads a column
        call = {"metrics": [pick.choice(["codes", "widest_root", "widest", "notes", "noted"])]}
    return call


def names_spelled(world: World, count: int) -> Iterator[tuple[Any, list[str]]]:
    """Each call, and its reply for each way the view may write the name it hides."""
    pick = random.Random(f"names {world.seed} {world.desk}")
    for _ in range(count):
        spellings, hidden_as = pick.choice(SPELLED), pick.choice(["not_permitted", "not_defined"])
        call = _naming(pick, spellings[0])
        views = [
            CallerView(hidden_names=frozenset({name}), hidden_as=hidden_as) for name in spellings
        ]
        yield (
            (spellings, hidden_as, call),
            [told_by(query(world.package, call, caller_view=v, dry_run=True)) for v in views],
        )


def names_hidden(world: World, count: int) -> Iterator[tuple[Any, list[Any]]]:
    """Each call, and its results with a name hidden in either way and with none."""
    pick = random.Random(f"hidden {world.seed} {world.desk}")
    for _ in range(count):
        name = pick.choice([*CLOCKS, *CLOCKS, *(pick.choice(way) for way in SPELLED)])
        call = _naming(pick, name.rsplit(".", 1)[-1])
        views = [
            CallerView(hidden_names=frozenset({name}), hidden_as=way)
            for way in ("not_permitted", "not_defined")
        ]
        yield (
            (name, call),
            [
                query(world.package, call, connection=Executor(world.copies[0]), caller_view=v)
                for v in (*views, None)
            ],
        )


def test_a_name_has_one_reply_however_the_view_spells_it(world):
    for asked, (one, other) in names_spelled(world, 40):
        assert one == other, asked


def test_an_answer_that_hides_a_name_has_the_rows_it_has_without_the_view(world):
    for asked, (hidden, undefined, plain) in names_hidden(world, 40):
        if asked[0] not in json.dumps(asked[1]):  # a name not defined cannot be asked for
            assert hidden.verdict == undefined.verdict, asked
        if hidden.rows is not None and plain.rows is not None:
            assert hidden.rows == undefined.rows == plain.rows, asked
