"""SQL operations shared by dialects with the same syntax."""

from __future__ import annotations

from typing import Any

from ..sql_ast import SqlCall, SqlLiteral, SqlOrderTerm, SqlWithinGroup


class _OrderedSetPercentile:
    def percentile_cont(self, expr: Any, percentile: float) -> Any:
        return SqlWithinGroup(
            SqlCall("PERCENTILE_CONT", [SqlLiteral(percentile)]),
            order_by=[SqlOrderTerm(expr=expr, direction="ASC")],
        )


class _ConvertTimezone:
    def convert_timezone(self, source_tz: str, target_tz: str, ts_expr: Any) -> Any:
        # Native: CONVERT_TIMEZONE(sourceTz, targetTz, ts). This spelling
        # used to be the base-class default for every warehouse, which is
        # why the other dialects needed correcting rather than adding.
        return SqlCall("CONVERT_TIMEZONE", [SqlLiteral(source_tz), SqlLiteral(target_tz), ts_expr])


class _NestedTimezone:
    reads_coverage = True
    exists_in_select = True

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
