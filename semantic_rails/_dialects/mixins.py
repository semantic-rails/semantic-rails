"""SQL operations shared by dialects with the same syntax."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..sql_ast import SqlCall, SqlCase, SqlCaseWhen, SqlLiteral, SqlOrderTerm, SqlWithinGroup


class _OrderedSetPercentile:
    def percentile_cont(self, expr: Any, percentile: float) -> Any:
        return SqlWithinGroup(
            SqlCall("PERCENTILE_CONT", [SqlLiteral(percentile)]),
            order_by=[SqlOrderTerm(expr=expr, direction="ASC")],
        )


class _ConvertTimezone:
    def convert_timezone(self, source_tz: str, target_tz: str, ts_expr: Any) -> Any:
        # Native: CONVERT_TIMEZONE(sourceTz, targetTz, ts).
        return SqlCall("CONVERT_TIMEZONE", [SqlLiteral(source_tz), SqlLiteral(target_tz), ts_expr])


class _NestedTimezone:
    def convert_timezone(self, source_tz: str, target_tz: str, ts_expr: Any) -> Any:
        # `timezone(tz, naive_ts)` reads the naive value as wall-clock in
        # `tz` and yields an instant; `timezone(tz, instant)` renders an
        # instant back to naive wall-clock in `tz`. Nesting them therefore
        # reinterprets source -> target. Verified on DuckDB 1.5.3:
        # 2024-01-15 12:00 UTC -> 2024-01-15 07:00 America/New_York.
        return SqlCall(
            "timezone",
            [SqlLiteral(target_tz), SqlCall("timezone", [SqlLiteral(source_tz), ts_expr])],
        )


class _MovesToPlainTime:
    """Where ``date_add`` gives a time with no zone for an instant too, whose type then no longer
    says that it was one."""

    # What the dialect that this is mixed into has.
    date_add: Any
    convert_timezone: Any

    def is_instant(self, clock: Any) -> Any:
        """The test that a clock is an instant, a timestamp with a zone."""
        raise NotImplementedError

    def moved_moment(
        self, moves: Sequence[tuple[str, Any]], clock: Any, at: Any, zone: str
    ) -> tuple[Any, Any]:
        """The moment of ``clock`` after each ``date_add`` of ``moves`` in turn, as its wall time in
        ``zone`` and as a time in UTC; ``at`` is its moment in UTC before them. Hours and minutes are
        added in UTC, and days and longer units on the zone's calendar."""
        aware = self.is_instant(clock)
        for unit, count in moves:
            moved = self.date_add(unit, count, at)
            if unit not in ("hour", "minute"):
                there = self.date_add(unit, count, self.convert_timezone("UTC", zone, at))
                back = self.convert_timezone(zone, "UTC", there)
                moved = SqlCase([SqlCaseWhen(aware, back)], moved)
            at = moved
        return SqlCase([SqlCaseWhen(aware, self.convert_timezone("UTC", zone, at))], at), at
