"""Lowering the grammar's row values and conditions to expressions of the SQL tree (a derived
column is written as its expression).

A condition keeps the grammar's meaning of blanks: ``not``, ``!=`` and ``not in`` keep the rows
whose value is blank (``not`` over ``<``, ``<=``, ``>`` or ``>=`` too, so it is the flipped
comparison or blank), and the text words compare literally, ignoring letter case
(``sql_ast.build_filter_condition``). A caller's value is never written into the text: a
``Parameter`` is a placeholder.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from semantic_rails.dialects import BigQueryDialect, SnowflakeDialect
from semantic_rails.grammar import (
    And,
    Arithmetic,
    CallNode,
    Comparison,
    If,
    InList,
    IsNull,
    Lit,
    Negative,
    Not,
    Or,
    Parameter,
    Reference,
    TextMatch,
)
from semantic_rails.sql_ast import (
    LIKE_ESCAPE,
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlExpr,
    SqlIn,
    SqlIsNull,
    SqlLikeOf,
    SqlLiteral,
    boolean_chain,
    build_filter_condition,
)

from ._context import (
    Ctx,
    ReplayTimestamp,
    SessionTime,
    Unsupported,
    divide,
    literal,
    period_of,
    written,
)


class _Read(Protocol):
    def __call__(self, name: str, /, *, quoted: bool = False) -> SqlExpr: ...


@dataclass(frozen=True)
class Column:
    """The column a name of a row value reads, given the name and whether it was quoted; and for a
    derived column what it is written as, a row value (None for a column of the table)."""

    read: _Read
    written_as: Callable[[str], Any | None] = lambda name: None

    def __call__(self, name: str, *, quoted: bool = False) -> SqlExpr:
        return self.read(name, quoted=quoted)


# A reference of a condition: its expression, and whether it is a clock (read as a moment).
Resolve = Callable[[Reference], tuple[SqlExpr, bool]]
# A caller's parameter by name: one placeholder per slot, and whether the value is a list (a single
# value is one placeholder; a list is one placeholder per item, matched with in).
Param = Callable[[str], tuple[tuple[SqlExpr, ...], bool]]


# A caller's condition compares with its parameters only: a value written in it would be written
# into the SQL text, where no value may go. The seam never passes one; the builder refuses it too,
# naming no part of the condition.
def _value_in_text() -> Unsupported:
    return Unsupported(None, "the caller's view cannot be applied to this call")


_WORDS = {"=": "is", "!=": "not", "<": "lt", "<=": "lte", ">": "gt", ">=": "gte"}
_FLIP = {"=": "!=", "!=": "=", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}
_ORDER = {"<", "<=", ">", ">="}


def _is_null(value: Any) -> bool:
    return isinstance(value, Lit) and value.kind == "null"


def row_value(ctx: Ctx, value: Any, column: Column) -> SqlExpr:
    """A row value of the grammar over one table's columns."""
    if ctx.zone != "UTC":  # in UTC a clock is read as it is stored, whatever it was made from
        value = _written_out(value, column)
    if isinstance(value, Reference):
        if len(value.steps) != 1:
            raise Unsupported(written(value), "a row value reads its own table's columns only")
        step = value.steps[0]
        return column(step.name, quoted=step.quoted)
    if isinstance(value, Lit):
        return literal(value)
    if isinstance(value, Negative):
        return SqlBinary(SqlLiteral(0), "-", row_value(ctx, value.operand, column))
    if isinstance(value, Arithmetic):
        left = row_value(ctx, value.left, column)
        right = row_value(ctx, value.right, column)
        if value.op == "/":
            return divide(ctx.dialect, left, right)
        return SqlBinary(left, value.op, right)
    if isinstance(value, If):
        test = condition(ctx, value.condition, _columns_only(column), None)
        yes, no = ReplayTimestamp.together(
            ctx.dialect,
            [row_value(ctx, value.then, column), row_value(ctx, value.otherwise, column)],
        )
        return ReplayTimestamp.result(SqlCase([SqlCaseWhen(test, yes)], no), yes)
    if isinstance(value, CallNode):
        return _call(ctx, value, column)
    raise Unsupported(None, "a part of this row value cannot be read here")


def _written_out(value: Any, column: Column) -> Any:
    """``value`` with what each derived column is written as in place of its name. How a clock is
    read depends on what it was made from, and its name does not say. A name in a condition stays:
    it is compared, and no clock is read there."""
    if isinstance(value, Reference) and len(value.steps) == 1:
        made_from = column.written_as(value.steps[0].name)
        return value if made_from is None else made_from
    if isinstance(value, If):
        yes, no = (_written_out(part, column) for part in (value.then, value.otherwise))
        return replace(value, then=yes, otherwise=no)
    if isinstance(value, Negative):
        return replace(value, operand=_written_out(value.operand, column))
    if isinstance(value, Arithmetic):
        left, right = (_written_out(part, column) for part in (value.left, value.right))
        return replace(value, left=left, right=right)
    if isinstance(value, CallNode):
        return replace(value, args=tuple(_written_out(arg, column) for arg in value.args))
    return value


def _columns_only(column: Column) -> Resolve:
    def resolve(reference: Reference) -> tuple[SqlExpr, bool]:
        if len(reference.steps) != 1:
            raise Unsupported(written(reference), "a row value reads its own table's columns only")
        step = reference.steps[0]
        return column(step.name, quoted=step.quoted), False

    return resolve


def _word(value: Any) -> str:
    if not (isinstance(value, Lit) and value.kind == "text"):
        raise Unsupported(None, "a call's unit, grain or type is a word in quotes")
    return str(value.value)


def _carries_now(value: Any) -> bool:
    """Whether a row value gives ``now()`` or a moment made from it, which is a UTC time: what is
    counted from it is read in UTC too (``ReplayTimestamp``)."""
    if isinstance(value, If):
        return _carries_now(value.then) or _carries_now(value.otherwise)
    if isinstance(value, CallNode):
        if value.name in {"coalesce", "nullif"}:
            return any(map(_carries_now, value.args))
        return value.name == "now" or (value.name == "date_add" and _carries_now(value.args[2]))
    return False


def _shown(ctx: Ctx, value: SqlExpr) -> SqlExpr:
    """An operand of ``date_diff``: an instant on its day in the package's zone, never on that of
    the session or of its own offset, and a plain timestamp or a date as stored."""
    if ctx.zone == "UTC":
        return ctx.local(value) if isinstance(ctx.dialect, SnowflakeDialect) else value
    # a cast or a text says its own type, and neither is a zoned one
    known = isinstance(value, SqlCast | SqlLiteral)
    return value if known else ctx.dialect.shown_in(value, ctx.zone)


# The unit and the number of each `date_add` around a value, the innermost first.
Moves = tuple[tuple[str, SqlExpr], ...]


def _on_a_clock(
    ctx: Ctx, value: Any, column: Column, moves: Moves = ()
) -> tuple[SqlExpr, SqlExpr | None]:
    """An operand of ``date_diff`` in minutes or hours, after ``moves``: its wall time, as ``_shown``
    reads it, and its moment as a time in UTC. A date or a text in quotes has no moment, moved or
    not: it is blank, or None where that is plain from what is written. Each branch of a value is
    read for itself, since one may be a date where another is a timestamp."""
    if _name_of(value) == "date_add":
        unit, amount, start = value.args
        first = (_word(unit), row_value(ctx, amount, column))
        return _on_a_clock(ctx, start, column, (first, *moves))
    branches = _branches(ctx, value, column)
    if branches:
        read = [(test, *_on_a_clock(ctx, branch, column, moves)) for test, branch in branches]
        shown = _first_that_holds([(test, wall) for test, wall, _ in read])
        if all(at is None for *_, at in read):
            return shown, None
        moments = [(test, SqlLiteral(None) if at is None else at) for test, _, at in read]
        return shown, _first_that_holds(moments)
    dialect = ctx.dialect
    clock = moved = row_value(ctx, value, column)
    for unit, amount in moves:
        moved = dialect.later(unit, amount, moved, ctx.zone, compared=False)
    wall: SqlExpr = SqlCast(_shown(ctx, moved), dialect.wall_type_name())
    if isinstance(clock, SqlCast | SqlLiteral):
        return wall, None
    at = ctx.utc(clock)
    if not moves:
        return wall, at
    moment = dialect.moved_moment(moves, clock, at, ctx.zone)
    if moment is not None:
        there, then = moment
        return SqlCase([SqlCaseWhen(_not_blank(at), there)], wall), then
    return wall, SqlCase([SqlCaseWhen(_not_blank(at), ctx.utc(moved))])


def _name_of(value: Any) -> str | None:
    return value.name if isinstance(value, CallNode) else None


def _branches(ctx: Ctx, value: Any, column: Column) -> list[tuple[SqlExpr | None, Any]]:
    """The values of which a row takes one, in order, each with the test it is taken by: None on the
    last where it needs none. Empty for a value that has no branches."""
    if isinstance(value, If):
        test = condition(ctx, value.condition, _columns_only(column), None)
        return [(test, value.then), (None, value.otherwise)]
    name = _name_of(value)
    if name == "coalesce":
        *first, last = value.args
        return [(_not_blank(row_value(ctx, arg, column)), arg) for arg in first] + [(None, last)]
    if name == "nullif":  # the first value, or a blank
        return [(_not_blank(row_value(ctx, value, column)), value.args[0])]
    return []


def _not_blank(held: SqlExpr) -> SqlExpr:
    """The test that a row holds a value there."""
    nothing = SqlLiteral(None)
    return SqlBinary(held, "IS NOT", nothing)


def _first_that_holds(branches: list[tuple[SqlExpr | None, SqlExpr]]) -> SqlExpr:
    """The value of the first test that holds, else that of the one with no test, or a blank."""
    last = next((value for test, value in branches if test is None), None)
    return SqlCase([SqlCaseWhen(test, value) for test, value in branches if test is not None], last)


def _time_passed(ctx: Ctx, ends: Sequence[Any], column: Column) -> list[SqlExpr]:
    """The operands of ``date_diff`` in minutes or hours, where an hour of the zone's clock may be
    skipped or come twice: the first as the zone shows it, and the second as far from it as the
    two moments are apart. So minutes are those that pass, and the hours that begin are those of
    the clock that showed the first. Where one has no moment, the two wall times."""
    dialect = ctx.dialect
    (shown, at), (until, then) = (_on_a_clock(ctx, end, column) for end in ends)
    if at is not None and then is not None:
        until = SqlCall("COALESCE", [dialect.moved_alike(then, at, shown), until])
    return [SqlCast(value, dialect.wall_type_name()) for value in (shown, until)]


def _parts(value: Any, moved: bool = False) -> Iterator[tuple[Any, bool]]:
    """Every value that an ``if``, a ``coalesce`` or a ``nullif`` picks from, before any
    ``date_add``, and whether one moves it."""
    name = _name_of(value)
    if name == "date_add":
        yield from _parts(value.args[2], True)
    elif isinstance(value, If):
        yield from _parts(value.then, moved)
        yield from _parts(value.otherwise, moved)
    elif name == "coalesce":
        for arg in value.args:
            yield from _parts(arg, moved)
    elif name == "nullif":
        kept, other = value.args
        yield from _parts(kept, moved)
        if _carries_now(other):  # beside it the first is read as a UTC time
            yield other, moved
    else:
        yield value, moved


def _hides_a_type(value: Any) -> bool:
    """Whether the type of a value in the statement does not say what each part of it is, a date or
    a moment: a part is a text in quotes, ``date_add`` moves one, one stands beside ``now()``,
    where every part is read as a UTC time, or beside another column, where a date beside a
    timestamp is a timestamp."""
    parts = list(_parts(value))
    several = len({part for part, _ in parts if not _is_null(part)}) > 1
    return several or any(
        moved
        or (isinstance(part, Lit) and part.kind == "text")
        or (len(parts) > 1 and _carries_now(part))
        for part, moved in parts
    )


def _types_its_texts(value: Any) -> bool:
    """Whether a moment in quotes takes its type, and so its zone, from the values beside it: one of
    them is no text, and none is moved or is ``now()``."""
    parts = list(_parts(value))
    if any(moved or _carries_now(part) for part, moved in parts):
        return False
    return not all(isinstance(part, Lit) for part, _ in parts)


def _is_moment(value: Any) -> bool:
    """Whether a value is a text in quotes that names no day, month or other period."""
    return isinstance(value, Lit) and value.kind == "text" and period_of(str(value.value)) is None


def _moved(ctx: Ctx, moves: Moves, start: SqlExpr) -> SqlExpr:
    """``start`` after each ``date_add`` of ``moves``, a UTC time still where it is one."""
    for unit, amount in moves:
        moved = ctx.dialect.later(unit, amount, start, ctx.zone, compared=False)
        start = ReplayTimestamp.result(moved, start)
    return start


def _in_the_zone(
    ctx: Ctx, value: Any, column: Column, moves: Moves = (), whole: SqlExpr | None = None
) -> SqlExpr:
    """The wall time of which ``date_trunc`` takes the day, after ``moves``: a moment as the
    package's zone shows it, and a date or a text in quotes as it stands, which is its own day in
    every zone. ``date_add`` makes a time of a date, and on PostgreSQL a time with no zone of an
    instant, so what is moved is read by what it was before, each part of a value for itself. A
    moment in quotes takes its type from ``whole``, the value it is a part of, where that is given."""
    dialect, name = ctx.dialect, _name_of(value)
    if name == "date_add":
        unit, amount, start = value.args
        first = (_word(unit), row_value(ctx, amount, column))
        return _in_the_zone(ctx, start, column, (first, *moves), whole)
    if name == "coalesce":  # a wall time is blank where what it was read from is
        parts = [_in_the_zone(ctx, arg, column, moves, whole) for arg in value.args]
        return dialect.scalar_call("COALESCE", parts)
    branches = _branches(ctx, value, column)
    if branches:
        read = [
            (test, _in_the_zone(ctx, branch, column, moves, whole)) for test, branch in branches
        ]
        return _first_that_holds(read)
    clock = row_value(ctx, value, column)
    if whole is not None and _is_moment(value):
        clock = dialect.scalar_call("COALESCE", [clock, whole])
    if moves and isinstance(clock, SqlLiteral):  # by itself a text takes its type from no neighbour
        clock = SqlCast(clock, dialect.wall_type_name())
    moved = _moved(ctx, moves, clock)
    if isinstance(clock, ReplayTimestamp):  # now(), a time in UTC
        return ctx.local(moved)
    as_it_stands = SqlCast(moved, dialect.wall_type_name())
    if isinstance(clock, SqlCast | SqlLiteral):  # a date or a text
        return as_it_stands
    if not moves:
        return ctx.local(clock)
    stands = dialect.moves_as_wall_time(clock)
    if stands is None:
        stands = SqlBinary(ctx.utc(clock), "IS", SqlLiteral(None))  # a date has no moment
    return SqlCase([SqlCaseWhen(stands, as_it_stands)], ctx.local(moved))


def _call(ctx: Ctx, node: CallNode, column: Column) -> SqlExpr:
    dialect = ctx.dialect
    name = node.name
    if name == "now":
        return ctx.utc_now()
    if name == "date_trunc":  # a date, since every grain is a day or coarser
        clock = node.args[1]
        if ctx.zone != "UTC" and _hides_a_type(clock):
            whole = row_value(ctx, clock, column) if _types_its_texts(clock) else None
            there = _in_the_zone(ctx, clock, column, whole=whole)
        else:
            there = ctx.local(row_value(ctx, clock, column))
        return SqlCast(ctx.bucket(_word(node.args[0]), there), dialect.date_type_name)
    if name == "date_add":
        amount = row_value(ctx, node.args[1], column)
        start = row_value(ctx, node.args[2], column)
        return _moved(ctx, ((_word(node.args[0]), amount),), start)
    if name == "date_diff":
        unit = _word(node.args[0])
        ends = [row_value(ctx, arg, column) for arg in node.args[1:]]
        if any(map(_carries_now, node.args[1:])):
            ends = ReplayTimestamp.together(dialect, ends)
        elif unit in {"minute", "hour"} and ctx.zone != "UTC" and unit in dialect.date_diff_units:
            ends = _time_passed(ctx, node.args[1:], column)
        else:
            ends = [_shown(ctx, end) for end in ends]
        return dialect.scalar_call("DATE_DIFF", [SqlLiteral(unit), *ends])
    if name == "cast":
        value = row_value(ctx, node.args[0], column)
        return dialect.scalar_call("CAST", [value, SqlLiteral(_word(node.args[1]))])
    args = [row_value(ctx, arg, column) for arg in node.args]
    if name in {"coalesce", "nullif"}:
        args = ReplayTimestamp.together(dialect, args)
        return ReplayTimestamp.result(dialect.scalar_call(name.upper(), args), args[0])
    if name == "log":  # the logarithm to base 10 on every dialect
        ln = dialect.scalar_call("LN", args)
        return SqlBinary(ln, "/", dialect.scalar_call("LN", [SqlLiteral(10)]))
    return dialect.scalar_call(name.upper(), args)


def condition(
    ctx: Ctx, node: Any, resolve: Resolve, param: Param | None, *, of_rows: bool = True
) -> SqlExpr:
    """A condition of the grammar. ``not`` is pushed inward, so each comparison keeps the
    blank rows its own negated word keeps. ``having`` reads a result and not rows."""
    test = _condition(ctx, node, resolve, param, negated=False)
    return ctx.dialect.row_test(test) if of_rows and param is None else test


def _condition(
    ctx: Ctx, node: Any, resolve: Resolve, param: Param | None, negated: bool
) -> SqlExpr:
    if isinstance(node, Not):
        return _condition(ctx, node.arg, resolve, param, not negated)
    if isinstance(node, And | Or):
        op = (
            ("AND" if isinstance(node, And) else "OR")
            if not negated
            else ("OR" if isinstance(node, And) else "AND")
        )
        parts = [_condition(ctx, arg, resolve, param, negated) for arg in node.args]
        return boolean_chain(op, parts)
    if isinstance(node, IsNull):
        expr, _ = resolve(node.name)
        return build_filter_condition(expr, "missing", node.negated == negated)
    if isinstance(node, InList):
        if param is not None and not all(isinstance(v, Parameter) for v in node.values):
            raise _value_in_text()
        expr, temporal = resolve(node.name)
        expr = SessionTime.stored(expr)
        keep = node.negated != negated
        if any(isinstance(v, Parameter) for v in node.values):
            values = [item for v in node.values for item in _values(v, param, temporal)]
            listed = SqlIn(expr, values, negated=keep)
            return SqlBinary(listed, "OR", SqlIsNull(expr)) if keep else listed
        plain = [_plain(v) for v in node.values]
        return build_filter_condition(expr, "not" if keep else "is", plain, temporal=temporal)
    if isinstance(node, TextMatch):
        if param is not None and not isinstance(node.text, Parameter):
            raise _value_in_text()
        expr, _ = resolve(node.name)
        word = f"not_{node.word}" if negated else node.word
        if isinstance(node.text, Parameter):
            return _text_word(node.word, negated, expr, node.text, param)
        return build_filter_condition(expr, word, node.text)
    if isinstance(node, Comparison):
        if param is not None and not isinstance(node.value, Parameter) and not _is_null(node.value):
            raise _value_in_text()
        op = _FLIP[node.op] if negated else node.op
        expr, temporal = resolve(node.name)
        if isinstance(node.value, Reference):
            right, beside = resolve(node.value)
            expr, right = ReplayTimestamp.together(ctx.dialect, [expr, right])
            if (temporal or beside) and isinstance(ctx.dialect, BigQueryDialect):
                # it compares no DATETIME with a TIMESTAMP; both in UTC, as each is stored
                expr, right = map(ctx.dialect.timestamp_cast, (expr, right))
            test: SqlExpr = SqlBinary(expr, "<>" if op == "!=" else op, right)
            if op in _ORDER:  # two texts compare by code point, as a text and a literal do
                test = ctx.dialect.text_order(test, expr, op, right)
            if op == "!=" or (negated and node.op in _ORDER):
                return boolean_chain("OR", [test, SqlIsNull(expr), SqlIsNull(right)])
            return test
        test = _comparison(ctx, expr, op, node.value, temporal, param)
        if negated and node.op in _ORDER and not _is_null(node.value):
            # `not (x > 1)` keeps the rows whose x is blank, as `not` does.
            return SqlBinary(test, "OR", SqlIsNull(expr))
        return test
    raise Unsupported(None, "a part of this condition cannot be read here")


def _text_word(
    word: str, negated: bool, expr: SqlExpr, value: Parameter, param: Param | None
) -> SqlExpr:
    """A text word against a caller's parameter: the
    same case-insensitive literal match as a text in quotes, its pattern built where the
    statement runs from the bound value, with `%`, `_` and the escape escaped in it, so the
    value is never in the SQL text. `not` keeps the blank rows, as it does for a text in quotes."""
    places, listed = _parameter(value, param)
    if listed:  # check_view refuses a list beside a text word first
        raise Unsupported(f":{value.name}", "a text word compares with one text")
    (place,) = places
    escaped: SqlExpr = place
    for special in (LIKE_ESCAPE, "%", "_"):
        escaped = SqlCall(
            "REPLACE", [escaped, SqlLiteral(special), SqlLiteral(LIKE_ESCAPE + special)]
        )
    parts: list[SqlExpr] = [escaped]
    if word != "starts_with":
        parts.insert(0, SqlLiteral("%"))
    if word != "ends_with":
        parts.append(SqlLiteral("%"))
    like = SqlLikeOf(expr, SqlCall("CONCAT", parts), negated)
    return SqlBinary(like, "OR", SqlIsNull(expr)) if negated else like


def _plain(value: Any) -> Any:
    if isinstance(value, Lit):
        return literal(value).value
    raise Unsupported(None, "a list holds literals")


def _parameter(value: Parameter, param: Param | None) -> tuple[tuple[SqlExpr, ...], bool]:
    if param is None:
        raise Unsupported(f":{value.name}", "a parameter is read only in a caller's condition")
    return param(value.name)


def _values(value: Any, param: Param | None, temporal: bool) -> tuple[SqlExpr, ...]:
    if isinstance(value, Parameter):
        return _parameter(value, param)[0]
    sql = literal(value)
    return (SqlLiteral(sql.value, temporal=temporal or sql.temporal),)


def _comparison(
    ctx: Ctx, expr: SqlExpr, op: str, value: Any, temporal: bool, param: Param | None
) -> SqlExpr:
    expr = SessionTime.stored(expr)
    if isinstance(value, Parameter):
        places, listed = _parameter(value, param)
        if listed:  # a list is matched with in
            if op not in {"=", "!="}:
                raise Unsupported(f":{value.name}", "a list of values is compared with = or !=")
            found = SqlIn(expr, list(places), negated=op == "!=")
            return SqlBinary(found, "OR", SqlIsNull(expr)) if op == "!=" else found
        (right,) = places
        if op == "!=":
            return SqlBinary(SqlBinary(expr, "<>", right), "OR", SqlIsNull(expr))
        return SqlBinary(expr, op, right)
    if _is_null(value):
        return build_filter_condition(expr, "missing", op == "=")
    if temporal and isinstance(value, Lit) and isinstance(value.value, str):
        period = period_of(value.value)
        if period is not None:
            return _on_period(ctx, expr, op, period.first_day, period.last_day)
    test = build_filter_condition(expr, _WORDS[op], literal(value).value, temporal=temporal)
    if op in _ORDER and not temporal and isinstance(value, Lit) and value.kind == "text":
        # a text compares by code point on every warehouse, as it sorts
        return ctx.dialect.text_order(test, expr, op, SqlLiteral(str(value.value)))
    return test


def _on_period(ctx: Ctx, clock: SqlExpr, op: str, first: dt.date, last: dt.date) -> SqlExpr:
    """A clock compared with a period: every moment of the period is equal to it."""
    start = ctx.day_literal(first)
    if op == "=":
        before_after = ctx.from_day_after(clock, "<", last)
        return SqlBinary(SqlBinary(clock, ">=", start), "AND", before_after)
    if op == "!=":
        from_after = ctx.from_day_after(clock, ">=", last)
        outside = SqlBinary(SqlBinary(clock, "<", start), "OR", from_after)
        return SqlBinary(outside, "OR", SqlIsNull(clock))
    if op in ("<=", ">"):
        return ctx.from_day_after(clock, "<" if op == "<=" else ">=", last)
    return SqlBinary(clock, op, start)
