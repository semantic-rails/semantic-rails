"""What a measure reads where its table is not known to hold every day (`as_of: loads`).

A model's first covered day (`ModelDef.covered_from`) makes its measures blank, never 0, in a period
or a window that ends before it, whatever the table holds there: a count of days nobody loaded is
not a count of nothing. The period that holds the first covered day keeps the value of the days it
has, and the reply lists it as partial. A value that reads several measures is covered from the
latest of their first days.

A model whose covered days could not be read (`unknown`) says nothing about a day with no rows, so a
dated value of its measures reads blank there and not 0; where it has rows, it reads them. The same
holds for a value counted over a cohort that such a model picks (`cohort_unknown`).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from semantic_rails._grammar.trees import ForEntry, NameRef
from semantic_rails.dialects import ClickHouseDialect
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCase,
    SqlCaseWhen,
    SqlExpr,
    SqlLiteral,
)

from ._context import _CLICKHOUSE_FIRST_DAY, Ctx, ReplayTimestamp, Window, period_start
from ._formula import Atom, Calc, Converted, Earlier, Leaf, Members, PerStat, WindowRows, parts


def _measures(ctx: Ctx, atom: Atom | Calc) -> Iterator[str]:
    """The routed measures whose rows an atom reads by a clock. A sort attribute is a property of
    the group and no value of a measure."""
    if isinstance(atom, Leaf):
        if atom.sort_attribute is None:
            yield atom.measure
    elif isinstance(atom, Earlier):
        yield from _measures(ctx, atom.part)
    elif isinstance(atom, Members):
        yield from _measures(ctx, atom.of)
    elif isinstance(atom, Converted):
        yield from (atom.node.base, atom.node.converted)
    elif isinstance(atom, PerStat):
        for part in parts(ctx, atom.input, atom.where, atom.for_):
            yield from _measures(ctx, part)
    elif isinstance(atom, Calc):
        for part in parts(ctx, atom.node.input, atom.where, atom.for_):
            yield from _measures(ctx, part)
    else:
        assert isinstance(atom, WindowRows)


def _dated(ctx: Ctx, name: str) -> bool:
    measure = ctx.measure(name)
    return measure.clock is not None and measure.window_applied is not False


def covered_from(ctx: Ctx, atom: Atom | Calc) -> dt.date | None:
    """The first day from which an atom's tables hold every row; None when none declares one."""
    days = [
        ctx.model(ctx.measure(name).model).covered_from
        for name in _measures(ctx, atom)
        if _dated(ctx, name)
    ]
    return max((day for day in days if day is not None), default=None)


def unread(ctx: Ctx, name: str) -> bool:
    """Whether the covered days of a measure's table were to be read and are not known, whatever
    clock the call reads the measure by."""
    model = ctx.model(ctx.measure(name).model)
    return model.from_loads and model.as_of is None


def unknown(ctx: Ctx, name: str) -> bool:
    """Whether the covered days of a measure's table were to be read and are not known."""
    return unread(ctx, name) and _dated(ctx, name)


def past_coverage(ctx: Ctx, name: str, window: Window) -> bool:
    """Whether a window starts after the last day a measure's table is declared to hold."""
    last = ctx.model(ctx.measure(name).model).as_of
    if last is None or window.start is None:
        return False
    return _dated(ctx, name) and window.start > last


def cohort_unknown(ctx: Ctx, entries: Iterable[ForEntry]) -> bool:
    """Whether ``for`` entries count rows of a table whose covered days are not known. An entity
    they leave out may then be one whose rows were not loaded."""
    return any(
        unread(ctx, name)
        for entry in entries
        for part in parts(ctx, NameRef(entry.measure, entry.where))
        for name in _measures(ctx, part)
    )


@dataclass(frozen=True)
class Covering:
    """One read's window and grain, and what they leave of a value outside the covered days."""

    ctx: Ctx
    window: Window  # the days read, the ones before the call's window among them
    grain: str | None  # the periods the values are grouped by

    def _never(self, start: dt.date) -> bool:
        return self.window.end is not None and self.window.end < start

    def _first_period(self, start: dt.date) -> dt.date | None:
        """The first day of the period that holds ``start``, when a period before it is read."""
        if self.grain is None:
            return None
        week_start = self.ctx.package.week_start
        try:
            first = period_start(self.grain, start, week_start)
            opens = self.window.start
            if opens is not None and period_start(self.grain, opens, week_start) >= first:
                return None
        except OverflowError:  # a week that begins before the first day there is
            return None
        if isinstance(self.ctx.dialect, ClickHouseDialect) and first < _CLICKHOUSE_FIRST_DAY:
            return None  # it holds no day before that one
        return first

    def by_period(self, atom: Atom | Calc) -> bool:
        """Whether some periods of the read are covered for the atom and some are not."""
        start = covered_from(self.ctx, atom)
        return (
            start is not None and not self._never(start) and self._first_period(start) is not None
        )

    def test(self, atom: Atom | Calc, period: SqlExpr | None) -> SqlExpr | None:
        """The test a period passes when the atom is covered in it, or None when all are."""
        start = covered_from(self.ctx, atom)
        if start is None:
            return None
        if self._never(start):
            return SqlBinary(SqlLiteral(1), "=", SqlLiteral(0))
        if period is None or self._first_period(start) is None:
            return None
        assert self.grain is not None
        first = self.ctx.bucket(self.grain, self.ctx.day_literal(start))
        return SqlBinary(period, ">=", first)

    def value(self, atom: Atom | Calc, value: SqlExpr, period: SqlExpr | None) -> SqlExpr:
        """The atom's value, blank in a period or a window that ends before its covered days."""
        test = self.test(atom, period)
        if test is None:
            return value
        return ReplayTimestamp.result(SqlCase([SqlCaseWhen(test, value)]), value)


__all__ = ["Covering", "cohort_unknown", "covered_from", "past_coverage", "unknown", "unread"]
