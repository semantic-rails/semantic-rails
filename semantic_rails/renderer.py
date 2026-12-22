"""SQL AST -> rendered SQL text.

Walks the :mod:`semantic_rails.sql_ast` tree and produces the human-
readable SQL string that ``query`` returns. Dialect-specific
function and keyword choices come from :mod:`semantic_rails.dialects` — this
module owns layout, indentation, identifier quoting, and CTE ordering.
"""

from __future__ import annotations

import functools
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING

from .errors import SemanticLayerError
from .sql_ast import (
    CHAIN_WIDTH,
    LIKE_ESCAPE,
    RenderedStatement,
    SqlAggregateFilter,
    SqlBinary,
    SqlCall,
    SqlCallWithOrder,
    SqlCase,
    SqlCast,
    SqlCollate,
    SqlCte,
    SqlDatePart,
    SqlExists,
    SqlExpr,
    SqlFrom,
    SqlIdentifier,
    SqlIn,
    SqlIndexAccess,
    SqlInQuery,
    SqlInterval,
    SqlIsNull,
    SqlJsonExtract,
    SqlLike,
    SqlLikeOf,
    SqlLiteral,
    SqlNamedArg,
    SqlOrder,
    SqlParameter,
    SqlParameterizedCall,
    SqlQuery,
    SqlSelect,
    SqlSetQuery,
    SqlTableFunction,
    SqlTableRef,
    SqlWindow,
    SqlWithinGroup,
    boolean_chain,
    is_null_literal,
    normalize_sql_binary_operator,
    normalize_sql_cast_type_name,
    normalize_sql_date_part,
    normalize_sql_function_name,
    normalize_sql_join_type,
    normalize_sql_set_operator,
    normalize_sql_sort_direction,
    normalize_sql_window_frame,
)
from .sql_identifiers import quote_identifier

if TYPE_CHECKING:
    from .dialects import SqlDialect
    from .sql_preparation import ParameterSlot

# Which dialect's literal-quoting rules apply to the tree currently being
# rendered. String-literal quoting is not portable:
# Snowflake, BigQuery, ClickHouse and Databricks honour backslash escapes
# inside single-quoted literals and the rest do not, so the same value has to
# be escaped differently per warehouse. Every other dialect choice is already
# baked into the AST by the lowering pass, except typed boolean NULL casts
# (``SqlDialect.null_boolean_type``) and UUID parameters
# (``SqlDialect.uuid_parameter``).
#
# It is a ContextVar rather than a parameter because `render_expr` recurses
# through ~35 internal call sites; threading an argument through all of them
# would add noise to every frame to serve one leaf node. Entry points set it
# via `use_dialect`.
_ACTIVE_DIALECT: ContextVar[SqlDialect | None] = ContextVar(
    "semantic_rails_render_dialect", default=None
)


@contextmanager
def use_dialect(dialect: SqlDialect | None) -> Iterator[None]:
    """Bind ``dialect``'s literal and cast rules for the duration of a render."""
    token = _ACTIVE_DIALECT.set(dialect)
    try:
        yield
    finally:
        _ACTIVE_DIALECT.reset(token)


def _render_string_literal(value: str) -> str:
    """Quote a string literal using the active dialect's rules.

    Falls back to standard-conforming escaping (double the quote, leave
    backslashes alone) when no dialect is bound — that is correct for the
    ANSI-conforming warehouses and is what a bare ``render_expr`` call in a
    test gets. Production rendering always binds a dialect;
    ``test_compile_binds_the_warehouse_dialect_for_literal_quoting`` guards
    that so this fallback cannot silently under-escape a real query.
    """
    dialect = _ACTIVE_DIALECT.get()
    if dialect is None:
        return "'" + value.replace("'", "''") + "'"
    return dialect.quote_string_literal(value)


_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_WORDS = {
    "ALL",
    "AND",
    "AS",
    "BY",
    "CASE",
    "CROSS",
    "EXISTS",
    "FULL",
    "FROM",
    "GROUP",
    "HAVING",
    "IN",
    "INNER",
    "JOIN",
    "LEFT",
    "LIMIT",
    "NOT",
    "NULL",
    "ON",
    "OR",
    "ORDER",
    "OUTER",
    "PRIMARY",
    "RIGHT",
    "SELECT",
    "TRUE",
    "UNION",
    "WHERE",
    "WITH",
}


# Set only while ``render_statement`` renders a 0.4.0 statement: a name with an upper-case letter is
# then quoted where the warehouse folds unquoted names to lower case, so it is read as written.
# While it is not set, such a name is written unquoted.
_AS_WRITTEN: ContextVar[bool] = ContextVar("names_as_written", default=False)


@functools.lru_cache(maxsize=4096)
def _plain_name(raw: str) -> bool:
    """Whether a name may be written without quotes on every warehouse: no reserved word."""
    return bool(_IDENT_RE.match(raw)) and raw.upper() not in _RESERVED_WORDS


def _quote_ident(value: str) -> str:
    raw = str(value)
    dialect = _ACTIVE_DIALECT.get()
    if _plain_name(raw) and (dialect is None or raw.upper() not in dialect.reserved_words):
        folds = (
            _AS_WRITTEN.get()
            and dialect is not None
            and dialect.folds_unquoted_to_lower
            and raw != raw.lower()
        )
        if not folds:
            return raw
    return quote_identifier(raw)


# The answer's own column names (the outermost SELECT's aliases), and the names that qualify a
# derived relation (a CTE, or an alias of one) in the statement being rendered. An output alias
# is always quoted where it is defined and wherever it is referenced (unqualified, or through a
# derived relation), so a keyword such as end, user or order is a name on every warehouse; a
# physical column keeps the selective quoting above, since Snowflake folds an unquoted name to
# upper case. A statement's derived names are an enclosing statement's, then each name its FROM
# and JOINs bind in turn: to a CTE in view (its WITH's earlier ones, as a WITH without RECURSIVE
# reads them, and an enclosing statement's), or to a table or table function, which hides an
# enclosing CTE alias of that name. So a warehouse table named or aliased like a CTE elsewhere,
# or like a CTE defined after it, is read as a table.
# One render's parameter marker and the slot of each parameter it emits (``collecting_slots``).
_EMITTED_SLOTS: ContextVar[tuple[str, list[ParameterSlot]] | None] = ContextVar(
    "emitted_slots", default=None
)
_OUTPUT_ALIASES: ContextVar[frozenset[str]] = ContextVar("output_aliases", default=frozenset())
_DERIVED: ContextVar[frozenset[str]] = ContextVar("derived_relations", default=frozenset())
_CTES: ContextVar[frozenset[str]] = ContextVar("ctes_in_view", default=frozenset())


def _alias_name(value: str) -> str:
    return quote_identifier(value) if value in _OUTPUT_ALIASES.get() else _quote_ident(value)


def _relation_key(name: str) -> str:
    """A relation name as the warehouse compares it: one rendered unquoted in any case, unless
    the warehouse's identifiers are case-sensitive; a quoted one exactly."""
    dialect = _ACTIVE_DIALECT.get()
    if _quote_ident(name) != name or (dialect is not None and dialect.identifiers_case_sensitive):
        return name
    return name.lower()


def _bind(derived: frozenset[str], table: SqlFrom | None, ctes: frozenset[str]) -> frozenset[str]:
    """``derived`` once ``table`` binds its name."""
    if table is None:
        return derived
    name = _relation_key(table.alias or table.name)
    if isinstance(table, SqlTableRef) and _relation_key(table.name) in ctes:
        return derived | {name}
    return derived - {name}


@contextmanager
def _reading(derived: frozenset[str], ctes: frozenset[str]) -> Iterator[None]:
    derived_token, ctes_token = _DERIVED.set(derived), _CTES.set(ctes)
    try:
        yield
    finally:
        _CTES.reset(ctes_token)
        _DERIVED.reset(derived_token)


@contextmanager
def quoting_output_aliases(query: SqlSelect) -> Iterator[None]:
    """Quote ``query``'s output aliases, and every reference to them, for one render."""
    aliases = _OUTPUT_ALIASES.set(frozenset(field.alias for field in query.select))
    try:
        yield
    finally:
        _OUTPUT_ALIASES.reset(aliases)


# Operator precedence used to elide redundant parens around SqlBinary
# expressions. Higher number = binds tighter. Operators not listed
# render with parens (preserves existing behavior for any obscure op).
#
# Reference: SQL standard / Snowflake operator precedence.
_OP_PRECEDENCE: dict[str, int] = {
    "OR": 1,
    "AND": 2,
    # Boolean tests (4) — comparison group
    "=": 4,
    "!=": 4,
    "<": 4,
    ">": 4,
    "<=": 4,
    ">=": 4,
    "IS": 4,
    "IS NOT": 4,
    "IS DISTINCT FROM": 4,
    "IS NOT DISTINCT FROM": 4,
    "LIKE": 4,
    "NOT LIKE": 4,
    "ILIKE": 4,
    "NOT ILIKE": 4,
    # Additive
    "+": 5,
    "-": 5,
    # Multiplicative
    "*": 6,
    "/": 6,
    "%": 6,
}


def _binary_precedence(op: str) -> int:
    """Look up precedence for a normalized SqlBinary op. 0 = unknown
    (forces parentheses around the rendered expression)."""
    return _OP_PRECEDENCE.get(op, 0)


def _render_conjunct(expr: SqlExpr) -> str:
    """One item of an AND-joined clause list: an OR inside it keeps its parentheses."""
    return render_expr(expr, parent_precedence=_binary_precedence("AND"))


# The most conditions a DuckDB WHERE joins with AND. A wider one is written as CASE arms, which
# DuckDB's planner does not flatten; an ordinary call's WHERE stays the AND it always was.
WHERE_AND_WIDTH = 256


def _render_where(predicates: list[SqlExpr]) -> str:
    dialect = _ACTIVE_DIALECT.get()
    if dialect is not None and dialect.name == "duckdb":
        # DuckDB flattens an AND across parentheses in its planner, and a very wide one ends
        # the process. A WHERE keeps only TRUE, so past WHERE_AND_WIDTH conditions each group
        # that is not TRUE is rejected in a CASE arm of bounded width.
        pending = list(reversed(predicates))
        terms: list[SqlExpr] = []
        while pending:
            term = pending.pop()
            if isinstance(term, SqlBinary) and term.op == "AND":
                pending.extend((term.right, term.left))
            else:
                terms.append(term)
        if len(terms) > WHERE_AND_WIDTH:
            arms = []
            for start in range(0, len(terms), CHAIN_WIDTH):
                group = boolean_chain("AND", terms[start : start + CHAIN_WIDTH])
                arms.append(f"WHEN ({render_expr(group)}) IS NOT TRUE THEN FALSE")
            return "CASE " + " ".join(arms) + " ELSE TRUE END"
    return "\n  AND ".join(_render_conjunct(item) for item in predicates)


def render_expr(expr: SqlExpr, *, parent_precedence: int = 0) -> str:
    if isinstance(expr, SqlIdentifier):
        names = [_quote_ident(part) for part in expr.parts]
        *qualifier, column = expr.parts or [""]
        if column in _OUTPUT_ALIASES.get() and (
            not qualifier or (len(qualifier) == 1 and _relation_key(qualifier[0]) in _DERIVED.get())
        ):
            names[-1] = quote_identifier(column)
        return ".".join(names)
    if isinstance(expr, SqlParameter):
        emitting = _EMITTED_SLOTS.get()
        marker = "?"
        if emitting is not None:
            nonce, emitted = emitting
            emitted.append(expr.slot)
            marker = f"{nonce}{len(emitted) - 1}{nonce}"
        dialect = _ACTIVE_DIALECT.get()
        if expr.slot.type == "uuid" and dialect is not None:
            return dialect.uuid_parameter.format(marker)
        return marker
    if isinstance(expr, SqlLiteral):
        if expr.value is None:
            return "NULL"
        if isinstance(expr.value, bool):
            return "TRUE" if expr.value else "FALSE"
        if isinstance(expr.value, (int, float)):
            return str(expr.value)
        dialect = _ACTIVE_DIALECT.get()
        if expr.temporal and dialect is not None:
            return dialect.temporal_literal(str(expr.value))
        return _render_string_literal(str(expr.value))
    if isinstance(expr, SqlCall):
        function_name = normalize_sql_function_name(expr.name)
        call_args: list[str] = []
        for arg in expr.args:  # a loop: no frame of its own a level, as a generator is
            call_args.append(render_expr(arg))
        if expr.distinct:
            return f"{function_name}(DISTINCT {', '.join(call_args)})"
        return f"{function_name}(" + ", ".join(call_args) + ")"
    if isinstance(expr, SqlBinary):
        op = normalize_sql_binary_operator(expr.op)
        my_prec = _binary_precedence(op)
        # Render left at our precedence (left-associative), right at our
        # precedence + 1 so right-children of the same operator still paren.
        # That keeps `a - (b - c)` distinct from `a - b - c` when authored.
        left_sql = (
            render_expr(expr.left, parent_precedence=my_prec)
            if my_prec > 0
            else render_expr(expr.left)
        )
        right_sql = (
            render_expr(expr.right, parent_precedence=my_prec + 1)
            if my_prec > 0
            else render_expr(expr.right)
        )
        rendered = f"{left_sql} {op} {right_sql}"
        # Paren when:
        #  - precedence is unknown (always wrap for safety), OR
        #  - our precedence is strictly less than parent's, OR
        #  - parent is at the same precedence boundary AND we need to be
        #    self-delimiting (e.g., right-child of same-prec op).
        if my_prec == 0 or my_prec < parent_precedence:
            return f"({rendered})"
        return rendered
    if isinstance(expr, SqlLike):
        dialect = _ACTIVE_DIALECT.get()
        escape = (
            f" ESCAPE {_render_string_literal(LIKE_ESCAPE)}"
            if dialect is None or dialect.like_escape_clause
            else ""
        )
        fold = dialect.case_fold if dialect is not None else "LOWER({})"
        negated = " NOT" if expr.negated else ""
        value = render_expr(expr.expr)
        if expr.as_text:
            value = (dialect.text_cast if dialect is not None else "CAST({} AS VARCHAR)").format(
                value
            )
        value = fold.format(value)
        pattern = fold.format(_render_string_literal(expr.pattern))
        return f"({value}{negated} LIKE {pattern}{escape})"
    if isinstance(expr, SqlLikeOf):  # 0.4.0: a text word against a bound value
        dialect = _ACTIVE_DIALECT.get()
        escape = (
            f" ESCAPE {_render_string_literal(LIKE_ESCAPE)}"
            if dialect is None or dialect.like_escape_clause
            else ""
        )
        fold = dialect.case_fold if dialect is not None else "LOWER({})"
        negated = " NOT" if expr.negated else ""
        value = fold.format(render_expr(expr.expr))
        pattern = fold.format(render_expr(expr.pattern))
        return f"({value}{negated} LIKE {pattern}{escape})"
    if isinstance(expr, SqlIn):
        operator = "NOT IN" if expr.negated else "IN"
        return (
            f"({render_expr(expr.expr)} {operator} ("
            + ", ".join(render_expr(value) for value in expr.values)
            + "))"
        )
    if isinstance(expr, SqlDatePart):
        return normalize_sql_date_part(expr.part)
    if isinstance(expr, SqlInterval):
        return f"INTERVAL ({render_expr(expr.value)}) {normalize_sql_date_part(expr.unit)}"
    if isinstance(expr, SqlExists):
        prefix = "NOT EXISTS" if expr.negated else "EXISTS"
        return f"{prefix} (\n{render_select(expr.query, flatten_ctes=False)}\n)"
    if isinstance(expr, SqlInQuery):
        return (
            f"({render_expr(expr.expr)} IN (\n{render_select(expr.query, flatten_ctes=False)}\n))"
        )
    if isinstance(expr, SqlIsNull):
        return f"({render_expr(expr.expr)} IS NULL)"
    if isinstance(expr, SqlCase):
        parts = ["CASE"]
        for when in expr.whens:
            parts.append(f"WHEN {render_expr(when.condition)} THEN {render_expr(when.result)}")
        if expr.else_expr is not None:
            parts.append(f"ELSE {render_expr(expr.else_expr)}")
        parts.append("END")
        return " ".join(parts)
    if isinstance(expr, SqlCast):
        type_name = normalize_sql_cast_type_name(expr.type_name)
        dialect = _ACTIVE_DIALECT.get()
        if type_name == "BOOLEAN" and is_null_literal(expr.expr) and dialect is not None:
            type_name = dialect.null_boolean_type
        keyword = "TRY_CAST" if expr.try_cast else "CAST"
        return f"{keyword}({render_expr(expr.expr)} AS {type_name})"
    if isinstance(expr, SqlCollate):
        return f"({render_expr(expr.expr)}) COLLATE {quote_identifier(expr.collation)}"
    if isinstance(expr, SqlWindow):
        over_parts: list[str] = []
        if expr.partition_by:
            over_parts.append(
                "PARTITION BY " + ", ".join(render_expr(item) for item in expr.partition_by)
            )
        if expr.order_by:
            order_terms = [
                f"{render_expr(item.expr)} {normalize_sql_sort_direction(item.direction)}"
                for item in expr.order_by
            ]
            over_parts.append("ORDER BY " + ", ".join(order_terms))
        if expr.frame:
            over_parts.append(normalize_sql_window_frame(expr.frame))
        return f"{render_expr(expr.function)} OVER (" + " ".join(over_parts) + ")"
    if isinstance(expr, SqlWithinGroup):
        order_sql = ", ".join(
            f"{render_expr(item.expr)} {normalize_sql_sort_direction(item.direction)}"
            for item in expr.order_by
        )
        return f"{render_expr(expr.function)} WITHIN GROUP (ORDER BY {order_sql})"
    if isinstance(expr, SqlCallWithOrder):
        function_name = normalize_sql_function_name(expr.call.name)
        args = ", ".join(render_expr(arg) for arg in expr.call.args)
        if expr.call.distinct:
            args = f"DISTINCT {args}"
        order_sql = ", ".join(
            f"{render_expr(item.expr)} {normalize_sql_sort_direction(item.direction)}"
            for item in expr.order_by
        )
        limit_sql = f" LIMIT {int(expr.limit)}" if expr.limit is not None else ""
        nulls = " IGNORE NULLS" if expr.ignore_nulls else ""
        return f"{function_name}({args}{nulls} ORDER BY {order_sql}{limit_sql})"
    if isinstance(expr, SqlAggregateFilter):
        return f"{render_expr(expr.call)} FILTER (WHERE {render_expr(expr.where)})"
    if isinstance(expr, SqlIndexAccess):
        index_sql = render_expr(expr.index)
        if expr.wrapper:
            index_sql = f"{expr.wrapper}({index_sql})"
        return f"({render_expr(expr.expr)})[{index_sql}]"
    if isinstance(expr, SqlParameterizedCall):
        function_name = normalize_sql_function_name(expr.name)
        params = ", ".join(render_expr(param) for param in expr.params)
        args = ", ".join(render_expr(arg) for arg in expr.args)
        return f"{function_name}({params})({args})"
    if isinstance(expr, SqlJsonExtract):
        rendered = render_expr(expr.expr)
        for part in expr.path:
            rendered += ":" + _quote_ident(str(part))
        return f"{rendered}::STRING" if expr.as_text else rendered
    if isinstance(expr, SqlNamedArg):
        return _render_named_arg(expr)
    raise TypeError(f"Unsupported SQL expression: {type(expr)!r}")


def _render_named_arg(arg: SqlNamedArg) -> str:
    return f"{_quote_ident(arg.name)} => {render_expr(arg.value)}"


def _table_path(name: str) -> str:
    """A dotted name is a warehouse table's, each part quoted as a table's; one with no dot may be a
    CTE's, quoted as it is where the CTE is defined."""
    parts = name.split(".")
    dialect = _ACTIVE_DIALECT.get()
    if len(parts) == 1 or dialect is None:
        return ".".join(map(_quote_ident, parts))
    return ".".join(
        part if _quote_ident(part) == part else dialect.quote_table_part(part) for part in parts
    )


def _render_table_ref(table: SqlTableRef | SqlTableFunction) -> str:
    if isinstance(table, SqlTableFunction):
        function_name = normalize_sql_function_name(table.name)
        args = [render_expr(arg) for arg in table.args]
        args.extend(_render_named_arg(arg) for arg in table.named_args)
        rendered = f"{function_name}(" + ", ".join(args) + ")"
        if table.lateral:
            rendered = "LATERAL " + rendered
        if table.alias:
            rendered += f" AS {_quote_ident(table.alias)}"
            if table.columns:
                rendered += "(" + ", ".join(_quote_ident(column) for column in table.columns) + ")"
        return rendered
    rendered = _table_path(str(table.name))
    if table.distinct:
        # Qualify each name so a missing column cannot bind to an enclosing query.
        columns = ", ".join(f"p0.{_quote_ident(c)}" for c in table.distinct)
        rendered = f"(SELECT DISTINCT {columns} FROM {rendered} AS p0)"
        return f"{rendered} AS {_quote_ident(table.alias or 'projected_rows')}"
    if table.alias:
        return f"{rendered} AS {_quote_ident(table.alias)}"
    return rendered


def _flatten_ctes(query: SqlSelect) -> SqlSelect:
    def _walk_query(node: SqlQuery) -> tuple[SqlQuery, list[SqlCte]]:
        if isinstance(node, SqlSetQuery):
            queries: list[SqlSelect] = []
            hoisted: list[SqlCte] = []
            for item in node.queries:
                walked, nested = _walk_select(item)
                if not isinstance(walked, SqlSelect):
                    raise TypeError("Set query branches must render as SELECT statements")
                hoisted.extend(nested)
                queries.append(walked)
            return SqlSetQuery(operator=node.operator, queries=queries), hoisted
        return _walk_select(node)

    def _walk_select(node: SqlSelect) -> tuple[SqlSelect, list[SqlCte]]:
        hoisted: list[SqlCte] = []
        for cte in node.ctes:
            cte_query, nested = _walk_query(cte.query)
            hoisted.extend(nested)
            hoisted.append(replace(cte, query=cte_query))
        return replace(node, ctes=[]), hoisted

    root, ctes = _walk_select(query)
    return replace(root, ctes=ctes)


def render_select(query: SqlSelect, *, flatten_ctes: bool = True) -> str:
    if flatten_ctes:
        query = _flatten_ctes(query)
    chunks: list[str] = []
    enclosing, ctes_in_view = _DERIVED.get(), _CTES.get()
    if query.ctes:
        ctes = []
        for cte in query.ctes:
            # A CTE reads the CTEs before it, never this statement's own relations.
            with _reading(enclosing, ctes_in_view):
                ctes.append(
                    f"{_quote_ident(cte.name)} AS (\n{render_query(cte.query, flatten_ctes=False)}\n)"
                )
            ctes_in_view |= {_relation_key(cte.name)}
        chunks.append("WITH " + ",\n".join(ctes))
    # The derived names before each FROM and JOIN binds its own, then after the last one.
    bound = [enclosing]
    for table in [query.from_table, *(join.table for join in query.joins)]:
        bound.append(_bind(bound[-1], table, ctes_in_view))
    with _reading(bound[-1], ctes_in_view):
        return "\n".join([*chunks, *_select_clauses(query, bound)])


def _order_key(order: SqlOrder) -> str:
    """One ORDER BY key. A key with a collation sorts under it; one that may not be text
    (PostgreSQL only) is written as two keys, right for every column type:
    the key as text when it is text, under the collation, then the key itself."""
    tail = f" {normalize_sql_sort_direction(order.direction)}" + (
        " NULLS LAST" if order.nulls_last else ""
    )
    key = render_expr(order.expression)
    if order.enum_as_text:
        # ClickHouse: an Enum by its text, as every text sorts; any other
        # type's first key is blank on every row, so the key itself orders it.
        as_text = f"CASE WHEN position(toTypeName({key}), 'Enum') > 0 THEN toString({key}) END"
        return as_text + tail + ",\n  " + key + tail
    if not order.collation:
        return key + tail
    collate = f" COLLATE {quote_identifier(order.collation)}"
    if order.text_known:
        return key + collate + tail
    types = ", ".join(f"'{name}'::regtype" for name in ("text", "character varying", "character"))
    # A column is cast as it stands; any other key in brackets, since :: binds tighter.
    text = key if isinstance(order.expression, SqlIdentifier) else f"({key})"
    as_text = f"CASE WHEN pg_typeof({key}) IN ({types}) THEN {text}::text END"
    return as_text + collate + tail + ",\n  " + key + tail


def _select_clauses(query: SqlSelect, bound: list[frozenset[str]]) -> list[str]:
    """``query``'s statement after its WITH: SELECT through LIMIT. A table function's arguments
    read the names bound before it, and an ON predicate those bound through its join."""
    chunks: list[str] = []
    ctes = _CTES.get()
    select_sql = ",\n  ".join(
        f"{render_expr(field.expression)} AS {_alias_name(field.alias)}" for field in query.select
    )
    select_keyword = "SELECT DISTINCT" if getattr(query, "distinct", False) else "SELECT"
    chunks.append(f"{select_keyword}\n  {select_sql}")
    if query.from_table is not None:
        with _reading(bound[0], ctes):
            chunks.append(f"FROM {_render_table_ref(query.from_table)}")
    for index, join in enumerate(query.joins, start=1):
        join_type = normalize_sql_join_type(join.join_type)
        with _reading(bound[index], ctes):
            join_sql = f"{join_type} JOIN {_render_table_ref(join.table)}"
        if join_type != "CROSS":
            if join.on is None:
                raise TypeError(f"{join_type} JOIN requires an ON expression")
            with _reading(bound[index + 1], ctes):
                join_sql += f" ON {render_expr(join.on)}"
        chunks.append(join_sql)
    if query.where:
        chunks.append("WHERE\n  " + _render_where(query.where))
    if query.group_by:
        chunks.append("GROUP BY\n  " + ",\n  ".join(render_expr(item) for item in query.group_by))
    if query.having:
        chunks.append(
            "HAVING\n  " + "\n  AND ".join(_render_conjunct(item) for item in query.having)
        )
    if query.qualify:
        chunks.append(
            "QUALIFY\n  " + "\n  AND ".join(_render_conjunct(item) for item in query.qualify)
        )
    if query.order_by:
        chunks.append("ORDER BY\n  " + ",\n  ".join(_order_key(order) for order in query.order_by))
    offset = [f"OFFSET {int(query.offset)}"] if query.offset else []
    dialect = _ACTIVE_DIALECT.get()
    if dialect is not None and dialect.offset_before_limit:
        chunks.extend(offset)
        offset = []
    limit: int | str | None = query.limit
    if limit is None and query.offset and dialect is not None:
        limit = dialect.offset_only_limit
    if limit is not None:
        chunks.append(f"LIMIT {limit}")
    chunks.extend(offset)
    return chunks


def render_query(query: SqlQuery, *, flatten_ctes: bool = True) -> str:
    if isinstance(query, SqlSelect):
        return render_select(query, flatten_ctes=flatten_ctes)
    if isinstance(query, SqlSetQuery):
        operator = normalize_sql_set_operator(query.operator)
        # A WITH rendered on the first SELECT is the whole set query's: every branch reads it.
        first, *rest = query.queries
        rendered = [render_select(first, flatten_ctes=flatten_ctes)]
        ctes = _CTES.get() | {_relation_key(cte.name) for cte in first.ctes}
        with _reading(_DERIVED.get(), ctes):
            rendered.extend(render_select(item, flatten_ctes=flatten_ctes) for item in rest)
        return f"\n{operator}\n".join(rendered)
    raise TypeError(f"Unsupported SQL query: {type(query)!r}")


def render_select_for_profile(
    query: SqlSelect, profile: str | None = None, *, dialect: SqlDialect | None = None
) -> str:
    """Render ``query`` at the requested SQL profile.

    ``dialect`` binds the warehouse's literal and cast rules for the whole
    render; callers compiling for a real warehouse must pass it. The compiler
    then calls ``dialect.prepare_query`` to finalize executable SQL and aliases.
    """
    with use_dialect(dialect), quoting_output_aliases(query):
        normalized = str(profile or "audit").strip().lower()
        if normalized == "debug":
            return render_select(query, flatten_ctes=False)
        rendered = render_select(query, flatten_ctes=True)
        if normalized == "compact":
            return re.sub(r"\s+", " ", rendered).strip()
        return rendered


# A marker of any render: its nonce's 16 hex digits, the slot's index, the nonce again. One pattern
# for every render, so no render compiles one of its own.
_MARKER = re.compile(r"__slot_([0-9a-f]{16})__([0-9]+)__slot_\1__")


class _Slots:
    """The parameters one render emits: each renders as a marker unique to the render."""

    def __init__(self) -> None:
        self.hex = secrets.token_hex(8)
        self.nonce = f"__slot_{self.hex}__"
        self.emitted: list[ParameterSlot] = []

    def read(self, sql: str) -> tuple[str, tuple[ParameterSlot, ...]]:
        """``sql`` with each marker back to ``?``, and their slots in the order the text holds
        them: the order a driver binds them, whatever the render hoisted or nested."""
        order = [int(m[2]) for m in _MARKER.finditer(sql) if m[1] == self.hex]
        if sorted(order) != list(range(len(self.emitted))):
            # Never run a statement whose binds can't be matched to its placeholders.
            raise SemanticLayerError(
                "POLICY_DENIED",
                "A bound parameter's placeholder was lost or repeated while rendering, so the "
                "statement can't be run.",
                details={"reason": "row_filter_unsupported_query"},
            )
        text = _MARKER.sub(lambda m: "?" if m[1] == self.hex else m[0], sql)
        return text, tuple(self.emitted[index] for index in order)


@contextmanager
def collecting_slots() -> Iterator[_Slots]:
    """Collect the slots of every parameter rendered inside, for ``_Slots.read``."""
    slots = _Slots()
    token = _EMITTED_SLOTS.set((slots.nonce, slots.emitted))
    try:
        yield slots
    finally:
        _EMITTED_SLOTS.reset(token)


# The nine warehouses a 0.4.0 package may name.
_WAREHOUSES = frozenset(
    {
        "duckdb",
        "snowflake",
        "postgres",
        "bigquery",
        "databricks",
        "motherduck",
        "ducklake",
        "athena",
        "clickhouse",
    }
)


@contextmanager
def names_as_written() -> Iterator[None]:
    """Render a name with a capital letter in quotes where the warehouse folds an unquoted name
    to lower case (PostgreSQL), so the table or column read is the one the catalog spells so, as
    `render_statement` does."""
    token = _AS_WRITTEN.set(True)
    try:
        yield
    finally:
        _AS_WRITTEN.reset(token)


def render_statement(statement: SqlQuery, warehouse: str) -> RenderedStatement:
    """One statement's text for ``warehouse``, with its placeholders in text order:
    the one rendering, with what the warehouse adds to every statement (ClickHouse's
    ``SETTINGS join_use_nulls = 1``). No value of a caller's condition is in
    the text; each is a placeholder whose slot is in ``parameters``."""
    if warehouse not in _WAREHOUSES:
        raise ValueError(
            f"{warehouse!r} is not a warehouse; one of {', '.join(sorted(_WAREHOUSES))}"
        )
    from .dialects import dialect_for_warehouse

    dialect = dialect_for_warehouse(warehouse)
    with names_as_written(), collecting_slots() as slots:
        if isinstance(statement, SqlSelect):
            sql = render_select_for_profile(statement, None, dialect=dialect)
        else:
            with use_dialect(dialect):
                sql = render_query(statement)
    text, parameters = slots.read(sql)
    prepared = dialect.prepare_query(text)
    return RenderedStatement(prepared.sql, parameters, prepared.column_mapping)
