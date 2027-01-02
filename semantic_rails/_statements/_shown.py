"""Expressions worked out for the rows a caller's view shows, and for no other row.

A view's row conditions are tests in the statement. SQL leaves a warehouse free to work out the
parts of a WHERE, a join and a SELECT in any order, so a test alone does not say which rows the
other expressions are worked out for. A reply under row conditions does not depend on the rows the
view hides, so every expression that some value of a row could stop is written

    CASE WHEN <the tests that show the row> THEN <the expression> END

``CASE`` works out a result only where its condition holds. The value is the same for every row
shown, and the view's own tests leave the other rows out as before. Which of the rows shown a
warehouse then works a value out for is still its own choice, so each such value is worked out
before the answer, for all of them (``_computed``).

- ``can_stop`` says which expressions need it: a cast, a call, arithmetic, and a comparison that may
  convert the value it reads. A plain column, a test for blank, a text word, and a clock beside a
  day need none, so they still limit what a warehouse reads. Neither does a plain column beside a
  literal where the warehouse settles the two types before it reads a row
  (``SqlDialect.settles_literal``).
- The counted row is shown by the view's tests on it. A row looked up is shown by its own table's
  tests: it reads blank where it is hidden, as where it is missing. A table with no condition that
  is not shared shows the rows that a row shown leads to, so its test is that of the join.
- A statement with no row condition is written as it always was: ``Source.shown`` is then None.

The columns the tests themselves read (an entity's keys, the row's clock, the dates of a dated
table and the attributes a condition names) are read for every row: they decide which are shown.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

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
    SqlDatePart,
    SqlExists,
    SqlExpr,
    SqlIdentifier,
    SqlIn,
    SqlInQuery,
    SqlIsNull,
    SqlLike,
    SqlLiteral,
    SqlOrderTerm,
    SqlParameter,
    SqlParameterizedCall,
    SqlSelect,
    SqlWindow,
    SqlWithinGroup,
    boolean_chain,
    field_names,
    sql_nodes,
)

from ._context import ReplayTimestamp

_LOGIC = frozenset({"AND", "OR"})
_BLANK_TESTS = frozenset({"IS", "IS NOT"})
_COMPARISONS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">="})
_NULL_SAFE = frozenset({"IS NOT DISTINCT FROM", "<=>"})
_ARITHMETIC = frozenset({"+", "-", "*", "/", "%"})
# Calls that read a value's type and never the value.
_TYPE_READS = frozenset({"PGTYPEOF", "TYPEOF", "TOTYPENAME", "TOVARIANT"})
# Calls that are blank when any argument is.
_BLANK_CALLS = frozenset(
    {
        "ABS", "CEIL", "CEILING", "CONVERTTIMEZONE", "DATEADD", "DATEDIFF", "DATETIME",
        "DATETIMEADD", "DATETIMETRUNC", "DATETRUNC", "EXP", "FLOOR", "LENGTH", "LN", "LOWER",
        "POWER", "ROUND", "SQRT", "SUBSTR", "SUBSTRING", "TIMESTAMPADD", "TIMEZONE", "TRIM",
        "UPPER",
    }
)  # fmt: skip
_AGGREGATES = frozenset(
    {
        "ARGMAX", "ARGMIN", "ARRAYAGG", "AVG", "BOOLAND", "BOOLOR", "COUNT", "LOGICALAND",
        "LOGICALOR", "MAX", "MAXBY", "MEDIAN", "MIN", "MINBY", "PERCENTILE", "PERCENTILECONT",
        "QUANTILECONT", "SUM",
    }
)  # fmt: skip


def _name(call: SqlCall) -> str:
    return call.name.upper().replace("_", "")


def conjuncts(expr: SqlExpr) -> list[SqlExpr]:
    """The parts of an ``AND``, in order."""
    if isinstance(expr, SqlBinary) and expr.op == "AND":
        return conjuncts(expr.left) + conjuncts(expr.right)
    return [expr]


def mapped(node: Any, change: Callable[[Any], Any]) -> Any:
    """``node`` with ``change`` made to each node directly under it."""
    changes = {}
    for name in field_names(node) or ():
        value = getattr(node, name)
        if isinstance(value, list | tuple):
            new: Any = [change(v) if field_names(v) is not None else v for v in value]
            if any(a is not b for a, b in zip(new, value, strict=True)):
                changes[name] = type(value)(new)
        elif field_names(value) is not None:
            new = change(value)
            if new is not value:
                changes[name] = new
    return replace(node, **changes) if changes else node


def renamed(node: Any, old: str, new: str) -> Any:
    """``node`` with each column read under the alias ``old`` read under ``new``."""
    if isinstance(node, SqlIdentifier):
        if len(node.parts) == 2 and node.parts[0] == old:
            return replace(node, parts=[new, node.parts[1]])
        return node
    return mapped(node, lambda part: renamed(part, old, new))


def plain_tests(tests: Sequence[SqlExpr]) -> tuple[SqlExpr, ...]:
    """The parts of an ``AND``, each once, an attribute read behind the test that its own key is
    known read plainly where that test is another part."""

    def plain(node: Any) -> Any:
        known = isinstance(node, SqlCase) and len(node.whens) == 1 and node.else_expr is None
        if known and all(part in tests for part in conjuncts(node.whens[0].condition)):
            return node.whens[0].result
        return mapped(node, plain)

    found: list[SqlExpr] = []
    for test in tests:
        if (made := plain(test)) not in found:
            found.append(made)
    return tuple(found)


def _known(expr: SqlExpr) -> SqlExpr:
    return SqlBinary(expr, "IS NOT", SqlLiteral(None))


def _is_moment(value: Any) -> bool:
    """A day or a moment as the builder writes one, that a clock of any type holds."""
    temporal = isinstance(value, SqlLiteral) and value.temporal
    return temporal and certain_day(str(value.value))


def is_test(expr: Any) -> bool:
    if isinstance(expr, SqlBinary):
        return expr.op in _LOGIC | _BLANK_TESTS | _COMPARISONS
    return isinstance(expr, SqlIn | SqlIsNull | SqlLike | SqlInQuery | SqlExists)


def _reads_type(expr: Any) -> bool:
    while isinstance(expr, SqlCast):
        expr = expr.expr
    return isinstance(expr, SqlCall) and _name(expr) in _TYPE_READS


def _settled(dialect: SqlDialect, sides: Sequence[Any]) -> bool:
    """Whether a comparison of ``sides``, none of which can stop, cannot stop either."""
    literals = [s for s in sides if isinstance(s, SqlLiteral) and s.value is not None]
    read = [s for s in sides if not isinstance(s, SqlLiteral)]
    if not read:
        return True
    if len(read) > 1 or not literals:
        return False
    if is_test(read[0]):  # FALSE = <test>, a negation
        return all(isinstance(v.value, bool) for v in literals)
    if _reads_type(read[0]) or all(map(_is_moment, literals)):
        return True
    return all(not v.temporal and dialect.settles_literal(v.value) for v in literals)


def can_stop(
    dialect: SqlDialect, expr: Any, guarded: Callable[[SqlCase], bool] | None = None
) -> bool:
    """Whether some value of a row could stop a statement that works ``expr`` out. Anything not
    known to be safe could; a part ``guarded`` already is worked out for the rows shown."""

    def any_of(*nodes: Any) -> bool:
        return any(can_stop(dialect, node, guarded) for node in nodes)

    if isinstance(expr, SqlIdentifier | SqlLiteral | SqlParameter | SqlDatePart | SqlExists):
        return False
    if _reads_type(expr):
        return False
    if isinstance(expr, SqlIsNull | SqlInQuery):
        return any_of(expr.expr)
    if isinstance(expr, SqlLike):
        return expr.as_text or any_of(expr.expr)
    if isinstance(expr, SqlIn):
        sides = [expr.expr, *expr.values]
        return any_of(*sides) or not _settled(dialect, sides)
    if isinstance(expr, SqlBinary):
        if any_of(expr.left, expr.right):
            return True
        if expr.op in _LOGIC | _BLANK_TESTS:
            return False
        return expr.op not in _COMPARISONS or not _settled(dialect, [expr.left, expr.right])
    if isinstance(expr, SqlCase):
        if guarded is not None and guarded(expr):
            return False
        parts = [part for when in expr.whens for part in (when.condition, when.result)]
        return any_of(*parts, *([] if expr.else_expr is None else [expr.else_expr]))
    return True


def blank_on_blank(expr: Any) -> bool:
    """Whether ``expr`` is blank as soon as any column it reads is."""
    if isinstance(expr, SqlIdentifier | SqlLiteral | SqlDatePart):
        return True
    if _reads_type(expr):
        return False
    if isinstance(expr, SqlBinary):
        plain = expr.op in _COMPARISONS | _ARITHMETIC
        return plain and blank_on_blank(expr.left) and blank_on_blank(expr.right)
    if isinstance(expr, SqlIn | SqlLike):
        return blank_on_blank(expr.expr)
    if isinstance(expr, SqlCast):
        return blank_on_blank(expr.expr)
    if isinstance(expr, SqlCall) and _name(expr) in _BLANK_CALLS:
        return all(map(blank_on_blank, expr.args))
    return False


def blank_without_a_row(expr: Any) -> bool:
    """Whether ``expr`` is blank when every column it reads is, as they are of a row that a LEFT
    join did not find. A CASE none of whose tests holds there gives its ELSE."""
    if isinstance(expr, SqlLiteral):
        return expr.value is None
    if isinstance(expr, SqlCase):
        tests = (when.condition for when in expr.whens)
        return all(map(blank_without_a_row, tests)) and (
            expr.else_expr is None or blank_without_a_row(expr.else_expr)
        )
    return blank_on_blank(expr) and bool(aliases_in(expr))


def aliases_in(expr: Any) -> list[str]:
    """The aliases an expression reads in its own scope, each once, in order."""
    return list(
        dict.fromkeys(
            node.parts[0]
            for node in sql_nodes(expr, descend_into_queries=False)
            if isinstance(node, SqlIdentifier) and len(node.parts) == 2
        )
    )


def is_aggregate(expr: Any) -> bool:
    if isinstance(expr, SqlCall):
        return _name(expr) in _AGGREGATES
    return isinstance(
        expr,
        SqlCallWithOrder | SqlWithinGroup | SqlAggregateFilter | SqlParameterizedCall | SqlWindow,
    )


def aggregates(expr: Any) -> bool:
    return any(is_aggregate(n) for n in sql_nodes(expr, descend_into_queries=False))


def _worked_out(
    dialect: SqlDialect,
    expr: Any,
    tests_of: Callable[[Any], list[SqlExpr]],
    done: Callable[[Any], bool] = lambda part: False,
) -> Any:
    """``expr`` with each part that can stop worked out only where ``tests_of`` it hold, for tests
    that say the columns read are known: a part blank on a blank column keeps its value, and
    any other part reads the columns themselves so. A part that is ``done`` stays as it is."""
    if done(expr) or not can_stop(dialect, expr):
        return expr
    tests = tests_of(expr)
    if not tests:
        return expr
    if blank_on_blank(expr):
        return _case(tests, expr)

    def inner(part: Any) -> Any:
        return _worked_out(dialect, part, tests_of, done)

    if isinstance(expr, SqlIsNull) or (
        isinstance(expr, SqlBinary) and (expr.op in _LOGIC | _BLANK_TESTS or _negates(expr))
    ):
        return mapped(expr, inner)
    if isinstance(expr, SqlCase):
        return _parts(expr, inner)

    def column(part: Any) -> Any:
        if done(part):
            return part
        if isinstance(part, SqlIdentifier):
            shown = tests_of(part)
            return _case(shown, part) if shown and shown != [_known(part)] else part
        return mapped(part, column)

    return column(expr)


def _negates(expr: SqlBinary) -> bool:
    """``FALSE = <test>``: a negation, itself a part of the condition's logic."""
    left = expr.left
    return isinstance(left, SqlLiteral) and left.value is False and is_test(expr.right)


def _parts(case: SqlCase, change: Callable[[Any], Any]) -> SqlCase:
    """``case`` with ``change`` made to each of its conditions and results."""

    def part(node: Any) -> Any:
        return mapped(node, change) if isinstance(node, SqlCaseWhen) else change(node)

    made: SqlCase = mapped(case, part)
    return made


def _case(tests: Sequence[SqlExpr], expr: Any) -> Any:
    shown = SqlCase([SqlCaseWhen(boolean_chain("AND", list(tests)), expr)])
    return ReplayTimestamp.result(shown, expr)


def known_first(dialect: SqlDialect, expr: SqlExpr, columns: Sequence[SqlExpr]) -> SqlExpr:
    """A condition over ``columns`` of a relation, which read blank for a row not shown, with each
    comparison that can stop made only where the columns it reads are known. A comparison
    with a blank is blank, so its value is the same."""

    def tests_of(part: Any) -> list[SqlExpr]:
        nodes = list(sql_nodes(part, descend_into_queries=False))
        return [_known(column) for column in columns if column in nodes]

    made: SqlExpr = _worked_out(dialect, expr, tests_of)
    return made


@dataclass(frozen=True)
class Shown:
    """What shows a row of one ``Source``: the view's tests on the counted row, and on each row
    looked up."""

    dialect: SqlDialect
    alias: str  # the counted table's
    tests: tuple[SqlExpr, ...]  # on the counted row; none when no condition applies to it
    lookups: Mapping[str, tuple[SqlExpr, ...]] = field(default_factory=dict)  # alias -> its tests
    # The aliases of relations whose columns already read blank for a row not shown.
    blank: frozenset[str] = frozenset()

    def _tests_of(self, expr: Any) -> list[SqlExpr]:
        """What shows the looked-up rows ``expr`` reads, beyond the tests on the counted row."""
        found: list[SqlExpr] = []
        for alias in aliases_in(expr):
            if alias in self.blank:
                found += [
                    _known(node)
                    for node in sql_nodes(expr, descend_into_queries=False)
                    if isinstance(node, SqlIdentifier) and node.parts[0] == alias
                ]
            found += self.lookups.get(alias, ())
        kept: list[SqlExpr] = []
        for test in found:
            if test not in self.tests and test not in kept:
                kept.append(test)
        return kept

    def _is_guarded(self, case: Any) -> bool:
        """Whether ``case`` is one this class wrote: its condition is the tests on the counted row,
        or where there are none, every test on the looked-up rows its value reads. A CASE that
        only asks whether a row was found (``Source.column``) is not."""
        if not isinstance(case, SqlCase):
            return False
        made = conjuncts(case.whens[0].condition)
        mine = [*self.tests, *(test for tests in self.lookups.values() for test in tests)]
        return (
            len(case.whens) == 1
            and all(test in made for test in self.tests or self._tests_of(case.whens[0].result))
            and all(test in mine for test in made)
        )

    def _is_done(self, part: Any) -> bool:
        """Whether ``part`` is a CASE this class wrote with every test its value needs."""
        if not self._is_guarded(part) or part.else_expr is not None:
            return False
        made = conjuncts(part.whens[0].condition)
        return all(test in made for test in self._tests_of(part.whens[0].result))

    def _reads(self, expr: Any) -> bool:
        return not {self.alias, *self.lookups, *self.blank}.isdisjoint(aliases_in(expr))

    def _to_guard(self, expr: Any) -> bool:
        """Whether some row's value could stop ``expr``, which reads this table or a lookup."""
        return self._reads(expr) and can_stop(self.dialect, expr, self._is_guarded)

    def value(self, expr: Any) -> Any:
        """A value or a condition of a row, worked out for the rows shown when some row's value
        could stop it. Each comparison of a condition is guarded by itself."""
        if not self._to_guard(expr):
            return expr
        if isinstance(expr, SqlBinary) and (expr.op in _LOGIC or _negates(expr)):
            return mapped(expr, self.value)
        if isinstance(expr, SqlCase) and any(self._to_guard(w.condition) for w in expr.whens):
            return _parts(expr, self.value)
        return self.only(expr)

    def only(self, expr: Any) -> Any:
        """A value of a row, blank for a row not shown whatever it is: a column an outer
        condition reads."""
        blank = isinstance(expr, SqlIdentifier) and expr.parts[0] in self.blank
        if blank_on_blank(expr) and not blank:
            tests = self._tests_of(expr)
            made = _case(tests, expr) if tests else expr
        else:
            made = _worked_out(self.dialect, expr, self._tests_of, self._is_done)
        return _case(self.tests, made) if self.tests else made

    def match(self, on: Any) -> Any:
        """The ``ON`` of a join: the values compared are the shown rows', and the comparison
        itself stays one a warehouse can join by."""
        if isinstance(on, SqlBinary) and on.op in _LOGIC | _BLANK_TESTS | _COMPARISONS | _NULL_SAFE:
            return mapped(on, self.match)
        if isinstance(on, SqlCall) and _name(on) == "EQUALNULL":
            return mapped(on, self.match)
        return self.value(on)

    def fields(self, select: SqlSelect) -> SqlSelect:
        """A SELECT whose list and HAVING are worked out for the rows shown. A group column is
        guarded by who made it (``only``, ``value``); one that holds a placeholder is grouped by
        its place in the list, since no two placeholders are the same expression."""
        aggregated = bool(select.group_by or select.having) or any(
            aggregates(f.expression) for f in select.select
        )

        def written(expr: Any) -> Any:
            if expr in select.group_by:
                return expr
            if is_aggregate(expr):
                return mapped(expr, taken)
            if not aggregated:
                return self.value(expr)
            return mapped(expr, written)

        def taken(part: Any) -> Any:
            """What an aggregate takes from each row."""
            if is_aggregate(part) or isinstance(part, SqlOrderTerm):
                return mapped(part, taken)
            return self.value(part)

        listed = [replace(f, expression=written(f.expression)) for f in select.select]
        having = [written(test) for test in select.having]
        return replace(
            select, select=listed, having=having, group_by=_by_place(select.group_by, listed)
        )


def _by_place(keys: Sequence[SqlExpr], listed: Sequence[Any]) -> list[SqlExpr]:
    places = {i: f.expression for i, f in enumerate(listed, start=1)}
    found: list[SqlExpr] = []
    for key in keys:
        bound = any(isinstance(n, SqlParameter) for n in sql_nodes(key))
        place = next((i for i, expr in places.items() if expr == key), None) if bound else None
        found.append(key if place is None else SqlLiteral(place))
    return found
