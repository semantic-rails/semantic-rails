"""The short list: the operations no value can stop, each with why.

Under a caller's row conditions a reply depends on nothing but the rows the caller may see. An
operation on this list stands where a statement writes it. Every other one is computed before the
answer (``_computed``), and where it cannot be, the call is refused. What this file does not name
counts as able to stop a statement, so a form nobody thought of costs an answer and nothing else.

Each entry of ``needs`` has a test of its own in ``tests/query/test_safe_forms.py``. Some hold
only for a column of one type. The package does not hold the types of its columns, so ``needs``
gives the columns it relies on, and the types are read, with no row, before anything else runs
(``_comparison.comparison_types``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import wraps
from typing import Any, Literal

from semantic_rails._comparison_types import certain_day
from semantic_rails.dialects import SqlDialect
from semantic_rails.sql_ast import (
    SqlAggregateFilter,
    SqlBinary,
    SqlCall,
    SqlCallWithOrder,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlCollate,
    SqlCte,
    SqlDatePart,
    SqlExists,
    SqlExpr,
    SqlIdentifier,
    SqlIn,
    SqlIndexAccess,
    SqlInQuery,
    SqlInterval,
    SqlIsNull,
    SqlLike,
    SqlLikeOf,
    SqlLiteral,
    SqlNamedArg,
    SqlOrderTerm,
    SqlParameter,
    SqlSelect,
    SqlSetQuery,
    SqlTableRef,
    SqlWindow,
    SqlWithinGroup,
    field_names,
    sql_nodes,
)

from ._context import Ctx
from ._source import seen_alone

# A column an entry relies on: it holds numbers, texts, or true and false; its type holds what is
# written beside it, a literal or a placeholder; or two hold one type.
Need = (
    tuple[Literal["number", "text", "flag"], tuple[str, str]]
    | tuple[Literal["takes"], tuple[str, str], SqlLiteral | SqlParameter]
    | tuple[Literal["one type"], tuple[str, str], tuple[str, str]]
)
Needs = frozenset[Need]
NOTHING: Needs = frozenset()


def relied(need: Need) -> tuple[tuple[str, str], ...]:
    """The columns whose types ``need`` is about."""
    return need[1:2] if need[0] == "takes" else need[1:]


_LOGIC = frozenset({"AND", "OR", "IS", "IS NOT"})
_COMPARISONS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">=", "IS NOT DISTINCT FROM", "<=>"})
_TEXT_TYPES = frozenset({"VARCHAR", "STRING", "TEXT", "NVARCHAR", "NULLABLE(STRING)"})
_FLOAT_TYPES = frozenset({"DOUBLE", "FLOAT64", "FLOAT8", "NULLABLE(FLOAT64)"})
_MOMENT_TYPES = ("DATE", "TIMESTAMP", "NULLABLE(DATE")
_NUMBER_TYPES = ("INT", "BIGINT", "DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "NUMBER", "SMALLINT")
# Calls that read a value's type and never the value.
_TYPE_READS = frozenset({"PGTYPEOF", "TYPEOF", "SYSTEM$TYPEOF", "TOTYPENAME"})
# Calls no text can stop, and the text of any value.
_TEXT_CALLS = frozenset({"LENGTH", "LOWER", "TOSTRING", "TRIM", "UPPER"})
_CUTS = frozenset({"SUBSTR", "SUBSTRING"})
# Calls that give a day or a moment.
_MOMENT_CALLS = frozenset(
    {
        "CONVERTTIMEZONE", "DATEADD", "DATETIME", "DATETIMEADD", "DATETIMETRUNC", "DATETRUNC",
        "TIMESTAMPADD", "TIMEZONE", "TODATETIME64",
    }
)  # fmt: skip
# Aggregates that pick a value or count them.
_PICKS = frozenset({"ARGMAX", "ARGMIN", "MAX", "MAXBY", "MIN", "MINBY"})
_COUNTS = frozenset({"COUNT", "DENSERANK", "RANK", "ROWNUMBER"})
_MIDDLES = frozenset({"MEDIAN", "QUANTILECONT"})

# More rows than a table holds, more days than lie between two dates, and what 32 and 64 bits hold.
_ROWS, _DAYS, _INT32, _INT64 = 10**15, 10**10, 2**31, 2**63


def name_of(call: SqlCall) -> str:
    return call.name.upper().replace("_", "")


class Names:
    """What each alias of one SELECT reads: the rows of a table, or a relation the statement
    makes, whose columns are read through to what they were made from."""

    def __init__(self, ctx: Ctx, select: SqlSelect, ctes: Mapping[str, SqlCte]) -> None:
        self.ctx = ctx
        self.select = select
        self.ctes = ctes
        self._behind: dict[str, list[tuple[SqlExpr, Names]]] = {}
        self.known: dict[tuple[str, int], Any] = {}  # what `_once` found, by function and node
        self.tables: dict[str, str] = {}
        self.relations: dict[str, Any] = {}
        counted = select.from_table
        # Whether what the SELECT counts may be read by itself, for the types of its columns.
        self.alone = not isinstance(counted, SqlTableRef) or (
            counted.name in ctes
            or counted.alias not in ctx.aliases
            or seen_alone(ctx, ctx.aliases[counted.alias])
        )
        for table in (select.from_table, *(join.table for join in select.joins)):
            if not isinstance(table, SqlTableRef):
                continue
            alias = table.alias or table.name
            if table.name in ctes:
                self.relations[alias] = ctes[table.name].query
            elif alias in ctx.aliases:
                self.tables[alias] = ctx.aliases[alias]

    def holds(self, alias: str) -> bool:
        return alias in self.tables or alias in self.relations

    def behind(self, column: SqlIdentifier) -> list[tuple[SqlExpr, Names]]:
        """What a column of a relation was made from, in each query of it; none when it is not
        one."""
        if len(column.parts) != 2 or column.parts[0] not in self.relations:
            return []
        place = ".".join(column.parts)
        if place not in self._behind:
            self._behind[place] = self._made(self.relations[column.parts[0]], column.parts[1])
        return self._behind[place]

    def _made(self, query: Any, column: str) -> list[tuple[SqlExpr, Names]]:
        found: list[tuple[SqlExpr, Names]] = []
        for select in query.queries if isinstance(query, SqlSetQuery) else [query]:
            if not isinstance(select, SqlSelect):
                return []
            made = [f.expression for f in select.select if f.alias == column]
            if len(made) != 1:
                return []
            found.append((made[0], Names(self.ctx, select, self.ctes)))
        return found

    def stored(self, column: Any) -> tuple[str, str] | None:
        """The table and the column a plain column of a table is."""
        if isinstance(column, SqlIdentifier) and column.parts[0] in self.tables:
            found = (self.tables[column.parts[0]], column.parts[1])
            held = self.ctx.read_at.get(found)
            if held is None or (not held[0].alone and self.alone):
                self.ctx.read_at[found] = (self, column)
            return found
        return None

    def dates(self, column: tuple[str, str]) -> bool:
        """Whether a stored column is a clock, or a date of a ``valid:`` table."""
        model = self.ctx.model(column[0])
        return column[1] in {c.name for c in model.clocks} | set(model.valid or ())


def _once(found: Callable[[Any, Names], Any]) -> Callable[[Any, Names], Any]:
    """``found``, asked once of each node: a column is read through every relation below it."""

    @wraps(found)
    def asked(expr: Any, names: Names) -> Any:
        place = (found.__name__, id(expr))  # the statements hold every node while they are read
        if place not in names.known:
            names.known[place] = (found(expr, names), expr)
        return names.known[place][0]

    return asked


def reads(expr: Any) -> bool:
    """Whether ``expr`` reads the rows of a table: a column or a query. What does not is the same
    whatever a table holds, and so is the type of a column."""
    if isinstance(expr, SqlIdentifier | SqlSelect):
        return True
    if isinstance(expr, SqlCall) and name_of(expr) in _TYPE_READS:
        return False
    for name in field_names(expr) or ():
        value = getattr(expr, name)
        if any(map(reads, value if isinstance(value, list | tuple) else [value])):
            return True
    return False


def _sides(expr: Any) -> tuple[SqlExpr, SqlExpr] | None:
    """The two sides of a comparison, as an operator or as Snowflake's call."""
    if isinstance(expr, SqlBinary) and expr.op in _COMPARISONS:
        return expr.left, expr.right
    if isinstance(expr, SqlCall) and name_of(expr) == "EQUALNULL":
        return expr.args[0], expr.args[1]
    return None


def is_test(expr: Any) -> bool:
    if _sides(expr) is not None or (isinstance(expr, SqlBinary) and expr.op in _LOGIC):
        return True
    return isinstance(expr, SqlIn | SqlIsNull | SqlLike | SqlLikeOf | SqlInQuery | SqlExists)


def _is_null(expr: Any) -> bool:
    return isinstance(expr, SqlLiteral) and expr.value is None


def _results(case: SqlCase) -> list[SqlExpr]:
    last = [] if case.else_expr is None else [case.else_expr]
    return [r for r in [*(when.result for when in case.whens), *last] if not _is_null(r)]


# ---------------------------------------------------------------- what is known of a value


@_once
def is_moment(expr: Any, names: Names) -> bool:
    """A day or a moment: a literal the builder wrote as one, a clock, a date of a ``valid:``
    table, or what a cast or a call makes of one."""
    if isinstance(expr, SqlLiteral):
        return expr.temporal
    if isinstance(expr, SqlIdentifier):
        if (stored := names.stored(expr)) is not None:
            return names.dates(stored)
        made = [(e, n) for e, n in names.behind(expr) if not _is_null(e)]
        return bool(made) and all(is_moment(e, n) for e, n in made)
    if isinstance(expr, SqlCase):
        results = _results(expr)
        return bool(results) and all(is_moment(r, names) for r in results)
    if isinstance(expr, SqlCast):
        return expr.type_name.upper().startswith(_MOMENT_TYPES)
    if isinstance(expr, SqlWindow):
        return is_moment(expr.function, names)
    if isinstance(expr, SqlBinary) and expr.op in {"+", "-"}:  # moved by an interval
        return is_moment(expr.left, names) and not is_moment(expr.right, names)
    if isinstance(expr, SqlCall):
        if name_of(expr) in _PICKS:
            return is_moment(expr.args[0], names)
        return name_of(expr) in _MOMENT_CALLS
    return False


def certain_moment(expr: Any) -> bool:
    """Whether every clock holds what ``expr``, which reads no row, makes of the days written in
    it. A day at an end of the calendar is one a clock of nanoseconds does not hold."""
    nodes = list(sql_nodes(expr))
    if any(isinstance(node, SqlParameter | SqlInterval) for node in nodes):
        return False
    return all(
        certain_day(str(node.value))
        for node in nodes
        if isinstance(node, SqlLiteral) and node.temporal
    )


@_once
def limit(expr: Any, names: Names) -> int | None:
    """A whole number that ``expr`` never passes, below 0 or above, known without reading a row:
    a count is at most the rows a table holds, and a sum of counts counts rows too, since the
    groups of one read hold different rows."""
    if isinstance(expr, SqlLiteral):
        whole = isinstance(expr.value, int) and not isinstance(expr.value, bool)
        return abs(expr.value) if whole else None
    if isinstance(expr, SqlIdentifier):
        made = [limit(e, n) for e, n in names.behind(expr) if not _is_null(e)]
        return _most(made)
    if isinstance(expr, SqlCase):
        return _most([limit(r, names) for r in _results(expr)])
    if isinstance(expr, SqlCast):
        inner = limit(expr.expr, names)
        fits = inner is not None and (
            inner < _INT32 or (inner < _INT64 and "BIGINT" in expr.type_name.upper())
        )
        return inner if fits and _is_whole_type(expr.type_name) else None
    if isinstance(expr, SqlWindow):
        return limit(expr.function, names)
    if isinstance(expr, SqlCall):
        name = name_of(expr)
        if name in _COUNTS:
            return _ROWS
        if name == "SUM":
            return None if limit(expr.args[0], names) is None else _ROWS
        if name in _PICKS:
            return limit(expr.args[0], names)
        if name == "COALESCE":
            return _most([limit(arg, names) for arg in expr.args if not _is_null(arg)])
        if name == "DATEDIFF" and expr.args[0] == SqlLiteral("day"):
            return _DAYS
        return None
    if isinstance(expr, SqlBinary) and expr.op in {"+", "-", "*"}:
        left, right = limit(expr.left, names), limit(expr.right, names)
        if left is None or right is None:
            return None
        found = left * right if expr.op == "*" else left + right
        # Two numbers of 32 bits are computed in 32 bits, and in 64 when one of them needs 64.
        return found if found < (_INT32 if max(left, right) < _INT32 else _INT64) else None
    return None


def _most(limits: Sequence[int | None]) -> int | None:
    known = [each for each in limits if each is not None]
    return max(known) if known and len(known) == len(limits) else None


def _is_whole_type(name: str) -> bool:
    return "INT" in name.upper()


def _is_float(expr: Any) -> bool:
    if isinstance(expr, SqlCase):
        return bool(_results(expr)) and all(map(_is_float, _results(expr)))
    return isinstance(expr, SqlCast) and expr.type_name.upper() in _FLOAT_TYPES


def _is_text(expr: Any) -> bool:
    return isinstance(expr, SqlLiteral) and isinstance(expr.value, str) and not expr.temporal


@_once
def kind(expr: Any, names: Names) -> Any:
    """What two values have in common that compare with neither converted: both moments, both
    counts, or both made the same way from the same columns. None when it is not known."""
    if is_moment(expr, names):
        return "moment"
    if limit(expr, names) is not None:
        return "count"
    if isinstance(expr, SqlIdentifier):
        if (stored := names.stored(expr)) is not None:
            return stored
        return _one([kind(e, n) for e, n in names.behind(expr) if not _is_null(e)])
    if isinstance(expr, SqlCase) and (  # a guard gives the value it is around, or blank
        (around := _one([kind(r, names) for r in _results(expr)])) is not None
    ):
        return around
    if isinstance(expr, SqlWindow):
        return kind(expr.function, names)
    if isinstance(expr, SqlCall) and name_of(expr) in _PICKS:
        return kind(expr.args[0], names)
    if isinstance(expr, SqlLiteral):
        return ("literal", type(expr.value).__name__, expr.value)
    if isinstance(expr, SqlParameter | SqlSelect) or field_names(expr) is None:
        return None
    parts: list[Any] = [type(expr).__name__]
    for name in field_names(expr) or ():
        value = getattr(expr, name)
        for part in value if isinstance(value, list | tuple) else [value]:
            found = part if field_names(part) is None else kind(part, names)
            if found is None and part is not None:
                return None
            parts.append(found)
    return tuple(parts)


def _one(kinds: Sequence[Any]) -> Any:
    return kinds[0] if kinds and all(each == kinds[0] for each in kinds) else None


@_once
def _numbers(expr: Any, names: Names) -> Needs | None:
    """The stored columns that have to hold numbers for ``expr`` to be one; None when it may be
    something else whatever they hold."""
    if isinstance(expr, SqlLiteral):
        return None if isinstance(expr.value, str | bool) else NOTHING
    if limit(expr, names) is not None:
        return NOTHING
    if isinstance(expr, SqlIdentifier):
        if (stored := names.stored(expr)) is not None:
            return frozenset({("number", stored)})
        made = names.behind(expr)
        return _all([_numbers(e, n) for e, n in made]) if made else None
    if isinstance(expr, SqlCase):
        return _all([_numbers(r, names) for r in _results(expr)])
    if isinstance(expr, SqlCast):
        return NOTHING if expr.type_name.upper().startswith(_NUMBER_TYPES) else None
    if isinstance(expr, SqlWindow):
        return _numbers(expr.function, names)
    if isinstance(expr, SqlCall):
        name = name_of(expr)
        if name in _PICKS:
            return _numbers(expr.args[0], names)
        if name in {"COALESCE", "NULLIF"}:
            return _all([_numbers(arg, names) for arg in expr.args])
        return NOTHING if name in _MIDDLES | {"AVG", "SUM", "LENGTH", "DATEDIFF"} else None
    if isinstance(expr, SqlBinary) and expr.op in {"*", "/", "%"}:
        return NOTHING
    return None


def _held(expr: Any, written: SqlLiteral | SqlParameter, names: Names) -> Needs | None:
    """What a text or a whole number beside ``expr`` relies on: that each stored column ``expr``
    gives a value of, as it is, has a type that holds it. A total or a quotient has a type of its
    own, which is not known."""
    if isinstance(written, SqlParameter):
        text = written.slot.type in {"string", "uuid"}
    else:
        text = isinstance(written.value, str)
        if not text and not 0 <= written.value < _INT64:
            return None
    if text:
        if _texts(expr, names) == NOTHING:
            return NOTHING
    elif _is_count(expr, names) or _is_float(expr):
        return NOTHING
    columns = _given(expr, names)
    return None if columns is None else frozenset(("takes", c, written) for c in columns)


def _is_count(expr: Any, names: Names) -> bool:
    counts = isinstance(expr, SqlCall) and name_of(expr) in {"LENGTH", "DATEDIFF"}
    return counts or limit(expr, names) is not None


@_once
def _given(expr: Any, names: Names) -> frozenset[tuple[str, str]] | None:
    """The stored columns ``expr`` gives a value of as it is; None when it may be another."""
    if isinstance(expr, SqlIdentifier):
        if (stored := names.stored(expr)) is not None:
            return frozenset({stored})
        each = [_given(e, n) for e, n in names.behind(expr) if not _is_null(e)]
    elif isinstance(expr, SqlCase):
        each = [_given(result, names) for result in _results(expr)]
    elif isinstance(expr, SqlWindow):
        each = [_given(expr.function, names)]
    elif isinstance(expr, SqlCall) and name_of(expr) in _PICKS:
        each = [_given(expr.args[0], names)]
    elif isinstance(expr, SqlCall) and name_of(expr) in {"COALESCE", "NULLIF"}:
        each = [_given(arg, names) for arg in expr.args if not isinstance(arg, SqlLiteral)]
    else:
        return None
    found: frozenset[tuple[str, str]] = frozenset()
    for columns in each:
        if columns is None:
            return None
        found |= columns
    return found or None


def _texts(expr: Any, names: Names) -> Needs | None:
    """As ``_numbers``, for a text."""
    if _is_text(expr):
        return NOTHING
    if isinstance(expr, SqlIdentifier):
        if (stored := names.stored(expr)) is not None:
            return frozenset({("text", stored)})
        made = names.behind(expr)
        return _all([_texts(e, n) for e, n in made]) if made else None
    if isinstance(expr, SqlCase):
        return _all([_texts(r, names) for r in _results(expr)])
    if isinstance(expr, SqlCast):
        return NOTHING if expr.type_name.upper() in _TEXT_TYPES else None
    text_call = isinstance(expr, SqlCall) and name_of(expr) in (_TEXT_CALLS | _CUTS) - {"LENGTH"}
    return NOTHING if text_call else None


def _all_texts(values: Sequence[Any], names: Names) -> Needs | None:
    """The columns that have to hold texts for ``values`` to be texts, where one of them is a text
    whatever the columns hold. Of plain columns alone it is not known that they are meant to be."""

    def certain(expr: Any, names: Names) -> bool:
        if isinstance(expr, SqlCase):
            return any(certain(result, names) for result in _results(expr))
        if isinstance(expr, SqlIdentifier) and (made := names.behind(expr)):
            return any(certain(e, n) for e, n in made)
        return _texts(expr, names) == NOTHING

    if not any(certain(value, names) for value in values):
        return None
    return _all([_texts(value, names) for value in values])


def is_number(expr: Any, names: Names) -> bool:
    """Whether ``expr`` is a number whatever the columns it reads hold."""
    return _numbers(expr, names) == NOTHING


def _all(each_needs: Sequence[Needs | None]) -> Needs | None:
    found: Needs = NOTHING
    for each in each_needs:
        if each is None:
            return None
        found |= each
    return found


# ---------------------------------------------------------------- the list


def needs(dialect: SqlDialect, expr: Any, names: Names) -> Needs | None:
    """None when some value could stop ``expr`` itself, its operands worked out. Else what the list
    relies on for it, which is most often nothing."""
    if not reads(expr):  # the same whatever a table holds
        return NOTHING
    if isinstance(expr, SqlCaseWhen | SqlDatePart | SqlInterval | SqlNamedArg | SqlOrderTerm):
        return NOTHING  # a part of the operation around it, with no value of its own
    if (sides := _sides(expr)) is not None:
        return compared(dialect, *sides, names)
    if isinstance(expr, SqlBinary):
        if expr.op in _LOGIC:  # of tests, and whether a value is blank
            return NOTHING
        if expr.op == "/":
            return _ratio(expr, names)
        return None if limit(expr, names) is None else NOTHING  # counts, too few to overflow
    if isinstance(expr, SqlIn):
        return _all([compared(dialect, expr.expr, value, names) for value in expr.values])
    if isinstance(expr, SqlInQuery):
        inner = expr.query
        if len(inner.select) != 1:
            return None
        listed = inner.select[0].expression
        return _same(kind(expr.expr, names), kind(listed, Names(names.ctx, inner, names.ctes)))
    if isinstance(expr, SqlIsNull | SqlExists | SqlLike | SqlLikeOf | SqlCollate):
        return NOTHING  # whether there is a value, and the letters of a text
    if isinstance(expr, SqlCast):
        if expr.try_cast or expr.type_name.upper() in _TEXT_TYPES:
            return NOTHING  # blank where there is no such value; every value has a text
        if limit(expr.expr, names) is None:
            return None
        return NOTHING if _is_float(expr) or limit(expr, names) is not None else None  # a count
    if isinstance(expr, SqlCase):
        return _together(_results(expr), names)
    if isinstance(expr, SqlWindow | SqlAggregateFilter):
        return needs(dialect, expr.function if isinstance(expr, SqlWindow) else expr.call, names)
    if isinstance(expr, SqlCallWithOrder) and name_of(expr.call) == "ARRAYAGG":
        return NOTHING  # the values as they are, in a list
    if isinstance(expr, SqlIndexAccess):  # one of a list, blank where there is none
        return NOTHING if expr.wrapper == "SAFE_OFFSET" else None
    if isinstance(expr, SqlCall):
        return _call(dialect, expr, names)
    return None


def _call(dialect: SqlDialect, call: SqlCall, names: Names) -> Needs | None:
    name = name_of(call)
    if name in _TEXT_CALLS | _PICKS | _COUNTS:
        return NOTHING  # the letters of a text; a value as it is; how many
    if name in _CUTS:  # a part of a text, from a place and of a length that are written
        return NOTHING if all(map(_is_place, call.args[1:], (1, 0))) else None
    if name in _MIDDLES and _is_float(call.args[0]):  # a floating-point number, between two others
        return NOTHING
    if name in _MIDDLES | {"AVG"}:  # of counts
        return None if limit(call.args[0], names) is None else NOTHING
    if name == "SUM":  # of counts, which counts rows too
        return None if limit(call, names) is None else NOTHING
    if name == "COALESCE":
        return _together([arg for arg in call.args if not _is_null(arg)], names)
    if name == "NULLIF":
        return compared(dialect, call.args[0], call.args[1], names)
    return None


def _is_place(expr: Any, least: int) -> bool:
    whole = isinstance(expr, SqlLiteral) and type(expr.value) is int
    return whole and expr.value >= least


def _ratio(expr: SqlBinary, names: Names) -> Needs | None:
    """One count over another, blank where that is 0."""
    top, bottom = expr.left, expr.right
    counted = isinstance(top, SqlCast) and limit(top.expr, names) is not None
    not_zero = (
        isinstance(bottom, SqlCall)
        and name_of(bottom) == "NULLIF"
        and bottom.args[1] == SqlLiteral(0)
        and limit(bottom.args[0], names) is not None
    )
    return NOTHING if counted and not_zero else None


def _same(left: Any, right: Any) -> Needs | None:
    return NOTHING if left is not None and left == right else None


def compared(dialect: SqlDialect, left: Any, right: Any, names: Names) -> Needs | None:
    """A comparison converts neither side's rows when both are of one kind, or when one is a value
    of the type the other's rows hold."""
    if not reads(left):
        left, right = right, left
    if reads(right):
        if _same(kind(left, names), kind(right, names)) is not None:
            return NOTHING
        return _all_texts([left, right], names)
    # What is written is turned into the column's type, or the column into its own, when the first
    # row is compared: safe when the type holds it.
    if isinstance(right, SqlParameter):
        boolean = right.slot.type == "boolean"
        return _flag(left, names) if boolean else _held(left, right, names)
    if not isinstance(right, SqlLiteral):
        certain = is_moment(right, names) and certain_moment(right)
        return _same(kind(left, names), "moment") if certain else None
    value = right.value
    if value is None:
        return NOTHING
    if right.temporal:
        return NOTHING if is_moment(left, names) and certain_moment(right) else None
    whole = type(value) is int
    settled = dialect.settles_literal(value) and (dialect.settles_range or not whole)
    if settled and names.stored(left) is not None:
        return NOTHING
    if isinstance(value, bool):
        return _flag(left, names)
    # A number below 0 or with a fraction may turn the column into a type that holds both.
    return _held(left, right, names) if whole or isinstance(value, str) else None


def _flag(expr: Any, names: Names) -> Needs | None:
    if is_test(expr):
        return NOTHING
    if isinstance(expr, SqlCase):
        return _all([_flag(r, names) for r in _results(expr)])
    stored = names.stored(expr)
    return None if stored is None else frozenset({("flag", stored)})


def _together(values: Sequence[SqlExpr], names: Names) -> Needs | None:
    """Values that take one type, in a ``CASE`` or a ``COALESCE``: none is converted when all are
    texts, or when all but the literals are of one kind and each literal fits beside them."""
    read = [value for value in values if reads(value)]
    if len(read) > 1 and _one([kind(value, names) for value in read]) is None:
        return _all_texts(values, names)
    found: Needs = NOTHING
    for literal in values:
        if literal in read or not read:
            continue
        value = literal.value if isinstance(literal, SqlLiteral) else None
        if isinstance(value, bool):
            continue
        if is_moment(literal, names):
            certain = certain_moment(literal)
            beside = _same(kind(read[0], names), "moment") if certain else None
        elif value == 0:  # every type of numbers holds it
            beside = _numbers(read[0], names)
        else:
            beside = None
            if isinstance(literal, SqlLiteral) and isinstance(value, int | str):
                beside = _held(read[0], literal, names)
        if beside is None:
            return None
        found |= beside
    return found


# ---------------------------------------------------------------- where nothing is computed first


def decides(dialect: SqlDialect, expr: Any, names: Names) -> Needs | None:
    """What a test that decides which rows there are relies on: the ``ON`` of a join, or a
    condition of the view. It is made for every row, so nothing in it can be computed first: each
    operation is on the list, compares stored columns or chooses between them, whose types are then
    read, or reads clocks and the dates of ``valid:`` tables only. None refuses the call."""
    found: Needs = NOTHING
    nodes = list(sql_nodes(expr, descend_into_queries=False))
    as_texts = {id(half) for node in nodes if (half := _as_texts(dialect, node)) is not None}
    for node in nodes:
        if field_names(node) is None or isinstance(
            node, SqlIdentifier | SqlLiteral | SqlParameter | SqlSelect
        ):
            continue
        if id(node) in as_texts:  # the values it compares are judged, and so is the test behind it
            continue
        each = needs(dialect, node, names)
        if each is None:
            each = _one_type(node, names)
        if each is None and not _of_dates(node, names):
            return None
        found |= each or NOTHING
    return found


def _as_texts(dialect: SqlDialect, expr: Any) -> SqlExpr | None:
    """The comparison of two texts that some dialects write before the null-safe test of two
    values, for the planner's sake (``hash_joinable_null_safe_eq``). A text is compared with a
    text, which no value stops. None unless ``expr`` is what ``null_safe_eq`` writes of the two
    values, to the letter: with another value, literal, type or order in it, it is a comparison
    like every other."""
    if not (isinstance(expr, SqlBinary) and expr.op == "AND"):
        return None
    test = expr.right
    if not (isinstance(test, SqlBinary) and test.op == "IS NOT DISTINCT FROM"):
        return None
    written = dialect.null_safe_eq(test.left, test.right)
    return expr.left if repr(expr) == repr(written) else None  # to Python, 1 == True


def _one_type(expr: Any, names: Names) -> Needs | None:
    """Stored columns compared, such as two keys, or a choice between them: safe when they hold
    one type."""
    if isinstance(expr, SqlInQuery) and len(expr.query.select) == 1:
        inner = Names(names.ctx, expr.query, names.ctes)
        listed = expr.query.select[0].expression
        sides = [_columns(expr.expr, names), _columns(listed, inner)]
    elif (compared_ := _sides(expr)) is not None:
        sides = [_columns(side, names) for side in compared_]
    elif isinstance(expr, SqlCase) or (isinstance(expr, SqlCall) and name_of(expr) == "COALESCE"):
        sides = [_columns(expr, names)]
    else:
        return None
    if not all(sides):
        return None
    first, *others = sorted(column for side in sides for column in side)
    return frozenset(("one type", first, other) for other in others if other != first)


def _columns(expr: Any, names: Names) -> frozenset[tuple[str, str]]:
    """The stored columns ``expr`` takes its value from as it is; none when it may be another."""
    if isinstance(expr, SqlCase):
        each = [_columns(result, names) for result in _results(expr)]
    elif isinstance(expr, SqlCall) and name_of(expr) == "COALESCE":
        each = [_columns(arg, names) for arg in expr.args if not _is_null(arg)]
    elif isinstance(expr, SqlIdentifier) and (made := names.behind(expr)):
        each = [_columns(e, n) for e, n in made if not _is_null(e)]
    else:
        found = kind(expr, names)
        is_column = (
            isinstance(found, tuple) and len(found) == 2 and found[0] in names.ctx.package.models
        )
        return frozenset({found}) if is_column else frozenset()
    return frozenset().union(*each) if each and all(each) else frozenset()


def _of_dates(expr: Any, names: Names) -> bool:
    """Whether ``expr`` reads clocks and ``valid:`` dates only, beside days every clock holds."""
    columns = [n for n in sql_nodes(expr) if isinstance(n, SqlIdentifier)]
    moments = bool(columns) and all(is_moment(column, names) for column in columns)
    return moments and certain_moment(expr)


# The nodes whose function is no operation of its own: the node is the operation.
AROUND_A_CALL = SqlWindow | SqlAggregateFilter | SqlWithinGroup | SqlCallWithOrder
