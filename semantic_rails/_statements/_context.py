"""What every part of the statement builder shares: the call, the package, the warehouse's dialect,
names, and time.

The builder reads only the loaded package, the routed call, the caller's bound view and the moment
taken as now. It opens no connection and reads no clock.
"""

from __future__ import annotations

import calendar
import datetime as dt
import itertools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from semantic_rails.dialects import (
    BigQueryDialect,
    ClickHouseDialect,
    DatabricksDialect,
    DuckDbDialect,
    PostgresDialect,
    SnowflakeDialect,
    SqlDialect,
    dialect_for_warehouse,
)
from semantic_rails.grammar import (
    Arithmetic,
    CallNode,
    DistinctCount,
    Extremum,
    GrammarError,
    Lit,
    MetricLine,
    NameRef,
    Negative,
    Period,
    Reference,
    Statistic,
    TimeFunction,
    _walk,
    parse,
)
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlExpr,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    boolean_chain,
    relation_names,
)

if TYPE_CHECKING:
    from semantic_rails.call import ParsedCall
    from semantic_rails.package_model import LoadedPackage, ModelDef
    from semantic_rails.routing import Reading, RoutedCall, RoutedMeasure
    from semantic_rails.seam import BoundView


# The days ClickHouse's Date32 and DateTime64 hold.
_CLICKHOUSE_FIRST_DAY = dt.date(1900, 1, 1)
_CLICKHOUSE_DAY_AFTER_LAST = dt.date(2300, 1, 1)
_CLICKHOUSE_DAYS = "ClickHouse holds days from 1900-01-01 to 2299-12-31"


class ReplayTimestamp(SqlCast):
    """A UTC timestamp expression whose peers must also be read in UTC coordinates."""

    @staticmethod
    def together(dialect: SqlDialect, values: list[SqlExpr]) -> list[SqlExpr]:
        """Read timestamp operands beside now() in UTC, including native zoned instants."""
        clock = next((v for v in values if isinstance(v, ReplayTimestamp)), None)
        if clock is None:
            return values

        def utc(value: SqlExpr) -> SqlExpr:
            if isinstance(value, ReplayTimestamp):
                return value
            if isinstance(dialect, DatabricksDialect | SnowflakeDialect):
                return ReplayTimestamp(dialect.replay_peer(value), clock.type_name)
            if clock.type_name == "DATETIME":  # BigQuery's TIMESTAMP is an instant
                aware = SqlBinary(SqlCall("TYPEOF", [value]), "=", SqlLiteral("TIMESTAMP"))
                instant = SqlCall("DATETIME", [SqlCast(value, "TIMESTAMP"), SqlLiteral("UTC")])
            else:
                kind = SqlCast(SqlCall("PG_TYPEOF", [value]), "VARCHAR")
                aware = SqlBinary(kind, "=", SqlLiteral("timestamp with time zone"))
                instant = SqlCall("TIMEZONE", [SqlLiteral("UTC"), SqlCast(value, "TIMESTAMPTZ")])
            wall = SqlCase([SqlCaseWhen(aware, instant)], SqlCast(value, clock.type_name))
            return ReplayTimestamp(wall, clock.type_name)

        return [utc(value) for value in values]

    @staticmethod
    def result(value: SqlExpr, like: SqlExpr | None) -> SqlExpr:
        return (
            ReplayTimestamp(value, like.type_name) if isinstance(like, ReplayTimestamp) else value
        )


class ViewTest(SqlBinary):
    """A test of the caller's view on a counted row, one entry of the WHERE that reads the row."""

    @classmethod
    def of(cls, tests: list[SqlExpr]) -> SqlExpr:
        joined = boolean_chain("AND", tests)
        assert isinstance(joined, SqlBinary)
        return cls(joined.left, joined.op, joined.right)


class SessionTime(SqlCast):
    """A clock as its wall time in the session's zone, which in a UTC package is UTC, on a
    warehouse whose clocks of different types do not meet in one statement as they are.

    Snowflake shows a TIMESTAMP_LTZ in the session's zone and reads a plain timestamp or a date in
    it, so a TIMESTAMP_TZ gives the session's day and not that of its own offset, and a plain
    timestamp or a date is itself (docs.snowflake.com/en/sql-reference/data-types-datetime,
    docs.snowflake.com/en/user-guide/date-time-examples).

    BigQuery has no type that both a DATETIME and a TIMESTAMP become, so it refuses the two in one
    comparison or one column of a UNION ALL, and DATETIME_ADD takes no TIMESTAMP
    (docs.cloud.google.com/bigquery/docs/reference/standard-sql/conversion_rules,
    .../datetime_functions). Cast to DATETIME, a TIMESTAMP is shown in the session's zone, a
    DATETIME is itself and a DATE is its midnight."""

    @classmethod
    def of(cls, dialect: SqlDialect, clock: SqlExpr) -> SqlExpr:
        """The clock so read on Snowflake and BigQuery, and as it is on any other warehouse."""
        if isinstance(dialect, SnowflakeDialect):
            return cls(SqlCast(clock, "TIMESTAMP_LTZ"), "TIMESTAMP_NTZ")
        if isinstance(dialect, BigQueryDialect):
            return cls(clock, "DATETIME")
        return clock

    @staticmethod
    def stored(expr: SqlExpr) -> SqlExpr:
        """The clock (or the first one of a table) as the table holds it, to compare with a day or
        a moment in quotes. The warehouse reads that text in the session's zone and as the type of
        the column, so the answer is the same, and the bare column still limits the partitions
        read. BigQuery reads no text with a time of day as a DATE, so a dated table read at now
        keeps the cast (``Source.covers``)."""
        if isinstance(expr, SessionTime) and expr.type_name == "DATETIME":
            return expr.expr
        if isinstance(expr, SessionTime) and isinstance(expr.expr, SqlCast):
            return expr.expr.expr
        if isinstance(expr, SqlCall) and expr.name == "MIN" and len(expr.args) == 1:
            return SqlCall("MIN", [SessionTime.stored(expr.args[0])])
        return expr


class Unsupported(Exception):
    """A shape the builder cannot build: the call is refused ``not_available``, ``unsupported``."""

    def __init__(self, subject: str | None, message: str) -> None:
        super().__init__(message)
        self.subject = subject
        self.message = message


# A model may be named like a word some warehouse reserves (a model's name is held to the name
# rule only: ``user``, ``order``, ``system_user``). No word of SQL holds a digit, so the alias
# of a table read is its model's name with a number, ``accounts_1``: never read as a word, on any
# warehouse, whatever its list of words.


@dataclass(frozen=True)
class _ClickHouse(ClickHouseDialect):
    """ClickHouse as the builder writes it: a clock is cast to a type that holds a blank, since a
    blank clock is left out and counted, never an error, and ClickHouse's
    ``TIMESTAMP`` holds none. ``ClickHouseDialect`` itself still writes ``TIMESTAMP``."""

    def timestamp_type_name(self) -> str:
        return "Nullable(DateTime64(6))"


# The calendar of the grains, in days for day and week, in months for the rest.
_MONTHS = {"month": 1, "quarter": 3, "year": 12}


@dataclass(frozen=True)
class Window:
    """The days a statement reads, both ends included; None on a side that is open. ``opens`` is
    the day the call itself needs when a total over all time opens the start."""

    start: dt.date | None
    end: dt.date | None
    opens: dt.date | None = None


# A computed measure name, or (model, column[, quoted]). An empty model names a known result family.
ComparisonOperand = str | tuple[str, str] | tuple[str, str, bool]


@dataclass
class Ctx:
    """One build: what the call asks, the package it reads, and the names used so far."""

    package: LoadedPackage
    routed: RoutedCall
    now: dt.datetime
    view: BoundView | None
    dialect: SqlDialect = field(init=False)
    numeric_inputs: dict[ComparisonOperand, None] = field(default_factory=dict, init=False)
    window_forms: dict[int, tuple[Any, str]] = field(default_factory=dict, init=False)
    comparisons: dict[tuple[ComparisonOperand, ComparisonOperand], None] = field(
        default_factory=dict, init=False
    )
    # Each condition lowered, with what a name in it reads (`_comparison.literal_uses`).
    conditions: list[tuple[Any, Callable[[Reference], ComparisonOperand | None]]] = field(
        default_factory=list, init=False
    )
    # What `_computed` reads the finished statements by: the model of each table alias. What it leaves for the type check: the columns the short list relies on, and
    # the reads that give their types, each with the columns it lists.
    aliases: dict[str, str] = field(default_factory=dict, init=False)
    # A wall time of the package's zone, by its id, with what tells its moment (`utc_of`): the
    # clock it was read from, or the column of an earlier step that holds the moment (True).
    walls: dict[int, tuple[SqlExpr, SqlExpr, bool]] = field(default_factory=dict, init=False)
    read_at: dict[tuple[str, str], Any] = field(default_factory=dict, init=False)
    relied_on: set[Any] = field(default_factory=set, init=False)
    typed_by: list[tuple[SqlSelect, list[tuple[str, str]]]] = field(
        default_factory=list, init=False
    )
    # Every name the statement being built has, in lower case.
    _taken: set[str] = field(default_factory=set, init=False)
    # Schema, table and output names that a generated CTE or table alias must not shadow.
    _read_names: frozenset[str] = field(default=frozenset(), init=False)

    def __post_init__(self) -> None:
        dialect = dialect_for_warehouse(self.package.warehouse)
        self.dialect = _ClickHouse() if isinstance(dialect, ClickHouseDialect) else dialect
        parts = set(self.package.schema.split("."))
        for model in self.package.models.values():
            parts.update(model.table.split("."))
        self._read_names = frozenset(p.lower() for p in parts)

    @property
    def call(self) -> ParsedCall:
        return self.routed.call

    @property
    def fill_zero(self) -> bool:
        time = self.call.time
        return ((time.fill if time else None) or self.package.empty_periods) == "zero"

    # ------------------------------------------------------------ names
    def reserve_columns(self, names: Sequence[str]) -> None:
        """Keep result names distinct, including from generated table aliases.
        ClickHouse resolves aliases throughout the SELECT, even inside aggregate arguments."""
        seen: set[str] = set()
        for name in names:
            if name.lower() in seen:
                raise Unsupported(name, f"two result columns are named {name}; name each once")
            seen.add(name.lower())
        self._read_names |= seen

    def fresh(self) -> Ctx:
        """This build, with every name free again: each statement names its own. A statement over
        a finished query first holds that query's names (``hold``)."""
        self._taken.clear()
        return self

    def hold(self, query: Any) -> None:
        """Keep the names a finished query has, for a statement built around it to give none of
        them again: a warehouse refuses one statement with two CTEs of a name."""
        self._taken |= relation_names(query)

    def name(self, stem: str) -> str:
        """A name no other CTE or alias of this statement has: ``stem``, then ``stem_2`` and on.
        The builder's own stems are its own words, none a word of SQL, and never the name of a
        schema, a database or a table the statement reads, which it would hide (ClickHouse
        reads ``periods.time_entries`` as the CTE ``periods``)."""
        return self._first_free(stem if n == 1 else f"{stem}_{n}" for n in itertools.count(1))

    def alias(self, model: str) -> str:
        """The alias of a model's table: its name and a number, ``accounts_1``, then
        ``accounts_2``; with the number it is never a word of SQL, whatever the model is named,
        nor a schema's or a table's name the statement reads."""
        found = self._first_free(f"{model}_{n}" for n in itertools.count(1))
        self.aliases[found] = model
        return found

    def _first_free(self, names: Iterable[str]) -> str:
        """Tested by the whole name and not counted by its stem: the second ``known_tags`` and the
        first of a model named ``tags_2`` are one name."""
        used = (self._taken, self._read_names)
        found = next(name for name in names if not any(name.lower() in held for held in used))
        self._taken.add(found.lower())
        return found

    # ------------------------------------------------------------ the package
    def model(self, name: str) -> ModelDef:
        return self.package.models[name]

    def table(self, model: str, alias: str) -> SqlTableRef:
        """The model's rows under their alias, including any lookup projection."""
        defn = self.model(model)
        table = defn.table if "." in defn.table else f"{self.package.schema}.{defn.table}"
        quoted_distinct = tuple(
            column
            for column in defn.distinct
            if any(
                isinstance(node, Reference)
                and len(node.steps) == 1
                and node.steps[0].quoted
                and node.steps[0].name == column
                for derived in defn.derived.values()
                for node in _walk(derived.value)
            )
        )
        return SqlTableRef(table, alias, defn.distinct, quoted_distinct=quoted_distinct)

    def entity_key(self, model: str, entity: str) -> tuple[str, ...] | None:
        """The columns that hold ``entity``'s key as the row's own: its primary or unique key."""
        for key in self.model(model).keys:
            if key.entity == entity and key.kind in {"primary", "unique"} and key.role is None:
                return key.columns
        return None

    def primary_line(self, entity: str) -> tuple[str, ...] | None:
        """The columns of ``entity``'s primary line, as written; None when no model holds it as
        primary. Every other line of the entity pairs with it (``paired``)."""
        found = self.package.graph.entities.get(entity)
        if found is None or found.primary_model is None:
            return None
        return self.entity_key(found.primary_model, entity)

    def foreign_key(self, model: str, entity: str) -> tuple[str, ...] | None:
        """The columns of ``model`` that carry ``entity``'s key as a plain foreign key."""
        for key in self.model(model).keys:
            if key.entity == entity and key.kind == "foreign" and key.role is None:
                return key.columns
        return None

    def measure(self, name: str) -> RoutedMeasure:
        for measure in self.routed.measures:
            if measure.name == name:
                return measure
        raise Unsupported(name, f"{name} is not read by this call")

    # ------------------------------------------------------------ time
    @property
    def zone(self) -> str:
        return self.package.timezone

    def now_local(self) -> dt.datetime:
        """Now, as a wall time in the package's time zone."""
        now = self.now if self.now.tzinfo else self.now.replace(tzinfo=dt.UTC)
        return now.astimezone(ZoneInfo(self.zone)).replace(tzinfo=None)

    def local(self, clock: SqlExpr) -> SqlExpr:
        """A clock read as a wall time in the package's time zone, the zone in which days and
        periods are taken: a plain timestamp is stored in UTC and moved to
        the zone; an instant (a timestamp with a time zone) is shown in the zone; a date has no
        time of day and is its own day in every zone.

        The clock's type is read where the statement runs (the package does not say it), so each
        kind takes its own way (``SqlDialect.wall_time``). The
        ``valid_from`` and ``valid_to`` of a dated table, and every moment it is read at, are
        read by the same rule. On ClickHouse it is done in every zone, UTC too, so a ``Date``
        column compares with a moment that has a time of day. On Snowflake and BigQuery a UTC
        package reads its clocks in the session's zone (``SessionTime``), with no test of the
        type; elsewhere a UTC package reads a clock as it is."""
        dialect = self.dialect
        if isinstance(dialect, ClickHouseDialect):
            return dialect.wall_time(clock, self.zone)
        if self.zone == "UTC":
            return clock if isinstance(clock, ReplayTimestamp) else SessionTime.of(dialect, clock)
        is_now = isinstance(clock, ReplayTimestamp)  # a plain timestamp in UTC, whatever it reads
        stamped = clock if is_now else dialect.timestamp_cast(clock)
        naive = dialect.convert_timezone("UTC", self.zone, stamped)
        if not isinstance(dialect, DuckDbDialect | PostgresDialect):
            wall = naive if is_now else dialect.wall_time(clock, self.zone)
            return self.carries(wall, clock, False)
        kind = SqlCast(SqlCall("PG_TYPEOF", [clock]), "VARCHAR")
        instant = SqlCall("TIMEZONE", [SqlLiteral(self.zone), SqlCast(clock, "TIMESTAMPTZ")])
        wall = SqlCase(
            [
                SqlCaseWhen(SqlBinary(kind, "=", SqlLiteral("timestamp with time zone")), instant),
                SqlCaseWhen(SqlBinary(kind, "=", SqlLiteral("date")), stamped),
            ],
            naive,
        )
        return self.carries(wall, clock, False)

    def carries(self, wall: SqlExpr, moment: SqlExpr, held: bool) -> SqlExpr:
        """Keeps what tells the moment of a wall time: the clock it was read from, or with
        ``held`` a column of an earlier step that holds the moment already (``utc_of``)."""
        self.walls[id(wall)] = (wall, moment, held)
        return wall

    def utc(self, clock: SqlExpr) -> SqlExpr:
        """A clock that has a time of day as its moment, a time in UTC with no zone of its own:
        a plain timestamp is stored in UTC and is itself, an instant (a timestamp with a time
        zone) is shown in UTC, and a date is blank, since it is a day and no moment. The clock's
        type is read where the statement runs, by the tests ``local`` reads it with."""
        dialect = self.dialect
        if isinstance(clock, ReplayTimestamp):  # a plain timestamp in UTC, whatever it reads
            return clock
        if not isinstance(dialect, DuckDbDialect | PostgresDialect):
            return dialect.utc_time(clock)
        kind = SqlCast(SqlCall("PG_TYPEOF", [clock]), "VARCHAR")
        instant = SqlCall("TIMEZONE", [SqlLiteral("UTC"), SqlCast(clock, "TIMESTAMPTZ")])
        return SqlCase(
            [
                SqlCaseWhen(SqlBinary(kind, "=", SqlLiteral("timestamp with time zone")), instant),
                SqlCaseWhen(SqlBinary(kind, "=", SqlLiteral("date")), SqlLiteral(None)),
            ],
            dialect.timestamp_cast(clock),
        )

    def utc_of(self, wall: SqlExpr) -> SqlExpr | None:
        """The moment that a wall time of the package's zone stands for, as a time in UTC
        (``utc``): blank where what it was read from is a date. None where no moment is known
        apart from the wall time: in a UTC package, where the two are one; on ClickHouse; and
        for a wall time that ``local`` did not read from one clock.

        Where a zone sets its clocks back, an hour of wall time comes twice, so two wall times
        do not say which of two moments is the earlier. What compares two moments reads this
        (``Source.covers``)."""
        if self.zone == "UTC" or isinstance(self.dialect, ClickHouseDialect):
            return None
        if wall == self.now_literal():
            now = self.now if self.now.tzinfo else self.now.replace(tzinfo=dt.UTC)
            return self.day_literal(now.astimezone(dt.UTC).replace(tzinfo=None, microsecond=0))
        known = self.walls.get(id(wall))
        if known is None or known[0] is not wall:
            return None
        return known[1] if known[2] else self.utc(known[1])

    def bucket(self, grain: str, value: SqlExpr) -> SqlExpr:
        """The first instant of the period of ``grain`` that holds ``value``; a week starts on the
        package's ``week_start``, written from date_trunc and date_add, so it
        works on every dialect. On ClickHouse the period of a day
        written in the statement is refused when it starts before 1900-01-01 (a Sunday week of
        1900's first days), which ClickHouse cannot hold."""
        week_start = self.package.week_start
        if isinstance(self.dialect, ClickHouseDialect) and isinstance(value, SqlLiteral):
            day = dt.date.fromisoformat(str(value.value)[:10])
            if period_start(grain, day, week_start) < _CLICKHOUSE_FIRST_DAY:
                raise Unsupported(
                    None, _CLICKHOUSE_DAYS + f"; this call reads the {grain} of {day}"
                )
        return self.dialect.period_start(grain, value, week_start)

    def day_literal(self, day: dt.date | dt.datetime) -> SqlLiteral:
        """A day or a moment as SQL. ClickHouse holds a date or a time from 1900 to 2299 only:
        outside that, the statement would compare with a day ClickHouse cannot hold, so it is
        refused, never answered with a wrong number. The day after a
        window's last day is written by ``from_day_after``."""
        if isinstance(self.dialect, ClickHouseDialect):
            first = day.date() if isinstance(day, dt.datetime) else day
            if not _CLICKHOUSE_FIRST_DAY <= first < _CLICKHOUSE_DAY_AFTER_LAST:
                raise Unsupported(None, _CLICKHOUSE_DAYS + f"; this call reads {first}")
        text = day.isoformat(sep=" ") if isinstance(day, dt.datetime) else day.isoformat()
        return SqlLiteral(text, temporal=True)

    def from_day_after(self, clock: SqlExpr, op: str, last: dt.date) -> SqlExpr:
        """``clock < <the day after last>`` (``op`` ``<``) or ``>=`` it. ClickHouse reads
        2300-01-01 as 2299-12-31, and holds no moment on or after it: there every known moment
        is before it."""
        after = last + dt.timedelta(days=1)
        clock = SessionTime.stored(clock)
        if isinstance(self.dialect, ClickHouseDialect) and after == _CLICKHOUSE_DAY_AFTER_LAST:
            known = SqlBinary(clock, "IS NOT", SqlLiteral(None))
            return SqlCase([SqlCaseWhen(known, SqlLiteral(op == "<"))])
        return SqlBinary(clock, op, self.day_literal(after))

    def utc_now(self) -> SqlExpr:
        """The row value now() in the same UTC coordinates as a stored timestamp."""
        instant = self.now.astimezone(dt.UTC).replace(tzinfo=None) if self.now.tzinfo else self.now
        literal = self.day_literal(instant)
        if isinstance(self.dialect, ClickHouseDialect):
            return SqlCall("TO_DATE_TIME64", [literal, SqlLiteral(6), SqlLiteral("UTC")])
        if isinstance(self.dialect, DatabricksDialect | SnowflakeDialect):
            return ReplayTimestamp(literal, "TIMESTAMP_NTZ")
        if isinstance(self.dialect, BigQueryDialect | DuckDbDialect | PostgresDialect):
            return ReplayTimestamp(literal, self.dialect.timestamp_type_name())
        return SqlCast(literal, self.dialect.timestamp_type_name())

    def now_literal(self) -> SqlLiteral:
        return self.day_literal(self.now_local().replace(microsecond=0))

    def held_in(self, local: SqlExpr, window: Window) -> tuple[SqlExpr, SqlExpr] | None:
        """On ClickHouse, a window closed on both sides lies within 1900..2299: a row whose wall
        time ClickHouse cannot hold is outside it. For such a window, the wall time ``local``
        without its guard and the test that it is held; None elsewhere."""
        closed = window.start is not None and window.end is not None and window.end < dt.date.max
        if not (closed and isinstance(self.dialect, ClickHouseDialect)):
            return None
        return self.dialect.held_wall_time(local)

    def window_conditions(self, clock: SqlExpr, window: Window) -> list[SqlExpr]:
        """The clock inside the window: at or after its first day, before the day after its last."""
        conditions: list[SqlExpr] = []
        held = self.held_in(clock, window)
        if held is not None:
            clock = held[0]
            conditions.append(held[1])
        if window.start is not None:
            start = self.day_literal(window.start)
            conditions.append(SqlBinary(SessionTime.stored(clock), ">=", start))
        if window.end is not None and window.end < dt.date.max:  # no day follows 9999-12-31
            conditions.append(self.from_day_after(clock, "<", window.end))
        return conditions

    def call_window(self) -> Window:
        time = self.call.time
        if time is None:
            return Window(None, None)
        return Window(
            time.start.first_day if time.start else None,
            time.end.last_day if time.end else None,
        )

    @property
    def grain(self) -> str | None:
        return None if self.call.time is None else self.call.time.grain

    def periods(self, grain: str, window: Window, at_most: int) -> list[dt.date] | None:
        """The first day of every period of ``grain`` that the window touches, in order; None
        when there are more than ``at_most`` (a window may run to 9999-12-31)."""
        if window.start is None or window.end is None:
            return None
        day = period_start(grain, window.start, self.package.week_start)
        days: list[dt.date] = []
        while day <= window.end:
            if len(days) == at_most:
                return None
            days.append(day)
            following = shift(grain, 1, day)
            if following <= day:  # no period follows the last day there is
                break
            day = following
        return days


def period_start(grain: str, day: dt.date, week_start: str) -> dt.date:
    if grain == "day":
        return day
    if grain == "week":
        back = day.weekday() if week_start == "monday" else (day.weekday() + 1) % 7
        return day - dt.timedelta(days=back)
    months = _MONTHS[grain]
    return dt.date(day.year, (day.month - 1) // months * months + 1, 1)


def shift(unit: str, count: int, day: dt.date) -> dt.date:
    """``day`` moved by ``count`` units of time (a month keeps its day where the month has it);
    a move past the first or last day there is stops there."""
    try:
        return _shift(unit, count, day)
    except (OverflowError, ValueError):
        return dt.date.max if count > 0 else dt.date.min


def _shift(unit: str, count: int, day: dt.date) -> dt.date:
    if unit == "day":
        return day + dt.timedelta(days=count)
    if unit == "week":
        return day + dt.timedelta(days=7 * count)
    months = day.year * 12 + day.month - 1 + _MONTHS[unit] * count
    year, month = divmod(months, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return dt.date(year, month + 1, min(day.day, last))


def whole_periods(unit: str, count: int, grain: str) -> int | None:
    """How many periods of ``grain`` ``count`` units make, or None when it is not a whole number
    or the unit is finer than the grain (``rolling`` and ``previous``)."""
    if unit == grain:
        return count
    if grain == "day" and unit == "week":
        return 7 * count
    if grain in _MONTHS and unit in _MONTHS and _MONTHS[unit] % _MONTHS[grain] == 0:
        return count * _MONTHS[unit] // _MONTHS[grain]
    return None


def paired(
    on: Sequence[str],
    names: Sequence[str],
    carried: Sequence[Any],
    primary: Sequence[str] | None,
) -> tuple[Any, ...]:
    """The carried key's parts in the order of ``on``, the looked-up table's key columns, where
    ``names`` is the line that carries them and ``primary`` the entity's primary line: each part
    meets the column of ``on`` that ``matched`` pairs with its column of ``names``. When one of
    the lines names a column twice, the two lines pair with each other directly: by name when
    they name the same columns, else in the order written."""
    if len(on) != len(carried):
        raise Unsupported(None, "a key is looked up on as many columns as it has")
    if any(len(set(line)) != len(line) for line in (on, names, primary or ())):
        if len(names) == len(carried) and set(names) == set(on):
            return tuple(carried[list(names).index(column)] for column in on)
        return tuple(carried)
    meets = matched(names, on, primary) if len(names) == len(carried) else []
    if not meets:
        return tuple(carried)
    by_column = dict(zip(meets, carried, strict=True))
    return tuple(by_column[column] for column in on)


def matched(carried: Sequence[str], key: Sequence[str], primary: Sequence[str] | None) -> list[str]:
    """The columns of ``key`` that meet each of the ``carried`` columns in turn, two lines of one
    entity: each line pairs with the entity's primary line, by name when the two name the same
    columns, else in the order written, so two lines meet where they pair with the same primary
    column. With no primary line, ``key`` pairs with ``carried`` directly. Empty when the widths
    differ."""
    if primary is None:
        return [column for _, column in key_pairs(carried, key)]
    if not len(carried) == len(key) == len(primary):
        return []
    by_primary = dict(zip(in_order_of(carried, primary), in_order_of(key, primary), strict=True))
    return [by_primary[column] for column in carried]


def key_pairs(columns: Sequence[str], other: Sequence[str]) -> list[tuple[str, str]]:
    """A key line's columns beside another line's: by name when both lines name the same
    columns, else in the order written; none when they hold different numbers."""
    if len(columns) != len(other):
        return []
    if set(columns) == set(other):
        return [(c, c) for c in columns]
    return list(zip(columns, other, strict=True))


def in_order_of(columns: Sequence[str], other: Sequence[str]) -> list[str]:
    """``columns`` in the order of ``other`` when the two name the same columns; else as written,
    which pairs them by order."""
    if len(columns) == len(other) and set(columns) == set(other):
        return list(other)
    return list(columns)


def written(reference: Reference) -> str:
    """A reference as a call writes it: ``account.plan``, ``any(user).country``."""
    return ".".join(f"any({s.name})" if s.any else s.name for s in reference.steps)


def literal(value: Lit) -> SqlLiteral:
    """A literal of the grammar as a value in the text; a number is never a float."""
    raw: Any = value.value
    if isinstance(raw, int | Decimal):
        raw = number(raw)
    return SqlLiteral(raw, temporal=value.kind == "period")


def number(raw: int | Decimal) -> int | float:
    """A number of a call as the SQL text writes it: a whole number as an int, a fraction as
    its own decimal text, exactly as written (a float to Python, never rounded in the SQL). One
    with more digits than a number is written with here is refused, never a raise; any
    other reaches the warehouse, which answers or fails it."""
    if isinstance(raw, Decimal):
        if not raw.is_finite() or abs(raw.adjusted()) >= _LONGEST_NUMBER:
            raise Unsupported(None, "a number in the call has more digits than a warehouse holds")
        if raw != raw.to_integral_value():
            if len(raw.as_tuple().digits) >= _LONGEST_NUMBER:
                raise Unsupported(
                    None, "a number in the call has more digits than a warehouse holds"
                )
            return ExactFraction(raw)
        raw = int(raw)
    elif len(str(abs(raw))) > _LONGEST_NUMBER:
        raise Unsupported(None, "a number in the call has more digits than a warehouse holds")
    return raw


class ExactFraction(float):
    """A fraction of a call: its nearest float in Python, its decimal text as written in SQL,
    so `segments = 1.0000000000000000001` is not read as `segments = 1`."""

    __slots__ = ("text",)
    text: str

    def __new__(cls, value: Decimal) -> ExactFraction:
        made = super().__new__(cls, float(value))
        made.text = format(value, "f")
        return made

    def __str__(self) -> str:
        return self.text

    __repr__ = __str__


_LONGEST_NUMBER = 4000


def period_of(text: str) -> Period | None:
    """A period literal as the grammar reads it; None for any other text."""
    try:
        period = parse(text, "period")
    except GrammarError:
        return None
    return period if isinstance(period, Period) else None


def all_of(conditions: Sequence[SqlExpr]) -> SqlExpr | None:
    return boolean_chain("AND", list(conditions)) if conditions else None


def whole_valued(ctx: Ctx, formula: Any) -> bool:
    """Whether a formula's value is a whole number whatever the columns hold: a count, a distinct
    count, and a sum, a difference, a product, a minimum or a maximum of such, through metrics
    and time functions (a sum of them is an integer on every warehouse)."""
    seen: set[str] = set()
    while isinstance(formula, NameRef) and formula.name in ctx.package.metrics:
        if formula.name in seen:
            return False
        seen.add(formula.name)
        formula = ctx.package.metrics[formula.name].tree
        if isinstance(formula, MetricLine):
            formula = formula.formula
    if isinstance(formula, NameRef):
        measure = ctx.package.measures.get(formula.name)
        if measure is None:
            return False
        line = measure.tree
        return line.function in ("count", "count_distinct") or (
            line.function in ("sum", "min", "max", "first", "last")
            and whole_row_value(line.argument)
        )
    if isinstance(formula, DistinctCount):
        return not isinstance(formula, Extremum)
    if isinstance(formula, Lit):
        return formula.kind == "number" and isinstance(formula.value, int)
    if isinstance(formula, Arithmetic):
        return (
            formula.op != "/"
            and whole_valued(ctx, formula.left)
            and whole_valued(ctx, formula.right)
        )
    if isinstance(formula, Negative):
        return whole_valued(ctx, formula.operand)
    if isinstance(formula, TimeFunction):
        return whole_valued(ctx, formula.input)
    if isinstance(formula, Statistic):
        return formula.stat in ("sum", "min", "max") and whole_valued(ctx, formula.input)
    return False


def whole_row_value(value: Any) -> bool:
    """Whether a row value is a whole number whatever its columns hold: a cast to ``integer`` or
    ``bigint``, an integer literal, and a sum, a difference or a product of such (a sum
    of them is an integer on every warehouse)."""
    if isinstance(value, CallNode) and value.name == "cast" and len(value.args) == 2:
        target = value.args[1]
        return isinstance(target, Lit) and target.value in ("integer", "bigint")
    if isinstance(value, Lit):
        return value.kind == "number" and isinstance(value.value, int)
    if isinstance(value, Arithmetic):
        return value.op != "/" and whole_row_value(value.left) and whole_row_value(value.right)
    if isinstance(value, Negative):
        return whole_row_value(value.operand)
    return False


def divide(dialect: SqlDialect, left: SqlExpr, right: SqlExpr) -> SqlExpr:
    """``left / right`` as a fraction on every warehouse, blank where ``right`` is 0."""
    numerator = dialect.scalar_call("CAST", [left, SqlLiteral("double")])
    return SqlBinary(numerator, "/", SqlCall("NULLIF", [right, SqlLiteral(0)]))


def reading_for(
    measure: RoutedMeasure, reference: str, places: Sequence[str] = ()
) -> Reading | None:
    """The reading ``measure`` has for a reference as written, preferring one in ``places``."""
    found = [r for r in measure.readings if r.reference == reference]
    for reading in found:
        if reading.place in places:
            return reading
    return found[0] if found else None
