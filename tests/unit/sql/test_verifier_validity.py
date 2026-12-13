"""A versioned lookup counts the member rows valid at the check's as-of moment."""

from semantic_rails._profiler import MemberLookup, _member_counts
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlIdentifier,
    SqlLiteral,
    SqlTableRef,
    boolean_chain,
)


def test_member_frequency_filters_half_open_intervals_before_grouping():
    key, start, end = [SqlIdentifier([name]) for name in ("id", "starts", "ends")]
    moment = SqlLiteral("2026-04-01", temporal=True)
    lookup = MemberLookup(SqlTableRef("permits"), [key], [key], (start, end, moment))
    grouped = _member_counts("members", lookup).query
    assert grouped.where == [
        SqlBinary(key, "IS NOT", SqlLiteral(None)),
        boolean_chain(
            "OR", [SqlBinary(start, "IS", SqlLiteral(None)), SqlBinary(start, "<=", moment)]
        ),
        boolean_chain("OR", [SqlBinary(end, "IS", SqlLiteral(None)), SqlBinary(end, ">", moment)]),
    ]
    assert grouped.group_by == [key]
    assert grouped.select[-1].expression == SqlCall("COUNT", [SqlLiteral(1)])
