"""semantic_rails._values: one page of an attribute's or a dimension's values, with their counts.

Implements `values`, for `api.values`, which has already checked the arguments and the caller's
view (`ArgumentInvalid`), and refused what the view stops before anything is built
(`not_permitted`, then `unsupported`):

- **What is listed.** The name is read as a call's `by` reads it, from the table whose rows list
  the members: for `<entity>.<attribute>`, the table that supplies the attribute, counted over the
  entity's members; for a role's attribute (`owner.country`), the table that holds the role,
  counted over the members the role reaches; for a chain (`user.account.region`), the own table
  of its first entity, counted over the members of the attribute's entity reached from its rows;
  for a table's own dimension (`plan`, when one table lists it), that table, counted over its own
  entity's members, or its rows when it has none. A dated table is read as of now, and the reply
  says so with `as_of: "now"`. A member whose chain breaks, and a blank value, are not listed.
- **The statement** is built from the SQL tree with the statement builder's own reads
  (`_statements`), through the caller's view exactly as `query` is: `bind_view`
  binds the view to the tables the listing reads, each restricted table is read through its
  condition, every statement is checked by `verify_statement` before it is sent, and a
  condition's values are bound apart from the text from the view's slots. Sorted by
  value; `search` keeps values whose text holds the word, letter case ignored; `limit` and
  `offset` page it; `total` counts the values of every page, from the page's own statement while
  the page holds a value, else from a count of its own on the same connection. Under row
  conditions the types the page relies on and the values it computes are read first, as `query`
  reads them (`_statements.before_rows`).
- **The connection** is `_connection.opened`, so a map of options, `package.yml`'s map or an
  executor all go through one door; a statement with placeholders on a connection that binds none
  is `unsupported`, nothing sent. A statement the warehouse refuses
  is the page's `warehouse_error`, its message withheld under `sees_sql` false, when the
  statement reads a table under a row condition and when it holds a hidden name; the values are
  then empty.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from semantic_rails.call import Call, parse_call
from semantic_rails.caller_view import CallerView
from semantic_rails.errors import SemanticLayerError
from semantic_rails.grammar import GrammarError, Reference, parse
from semantic_rails.package_model import LoadedPackage, Package
from semantic_rails.refusal import Refusal
from semantic_rails.reports import ListRefusal, ValueCount, Values
from semantic_rails.result import WarehouseError
from semantic_rails.routing import (
    Reading,
    RoutedCall,
    RoutedMeasure,
    _own_columns,
    resolve_reference,
)
from semantic_rails.seam import BoundView, bind_view, not_permitted_message, verify_statement
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlLiteral,
    SqlOrder,
    SqlSelect,
    SqlTableRef,
    SqlWindow,
    Statement,
    build_filter_condition,
)

__all__ = ["values_page"]

_VALUE, _COUNT, _TOTAL = "value", "count", "total"


@dataclass(frozen=True)
class _Listing:
    """What one name lists: the table read, the reading of the name from it, and the entity
    whose members are counted (None: the table's rows)."""

    anchor: str
    reading: Reading
    count_of: str | None


def values_page(
    package: Package,
    name: str,
    *,
    search: str | None,
    limit: int,
    offset: int,
    view: CallerView | None,
    connection: object,
    named_in: LoadedPackage | None = None,
) -> Values:
    """The page of values for `name`, or the page that carries its refusal or the
    warehouse's error. Raises nothing for anything about the name, the package or the data.
    `named_in` is the edition the name is read in, for a view that hides names as undefined."""
    loaded: LoadedPackage = package._loaded

    def page(
        *,
        count_of: str | None = None,
        as_of: Literal["now"] | None = None,
        listed: list[ValueCount] | None = None,
        total: int = 0,
        refusal: ListRefusal | None = None,
        error: WarehouseError | None = None,
    ) -> Values:
        return Values(
            name=name,
            count_of=count_of,
            as_of=as_of,
            values=listed or [],
            total=total,
            offset=offset,
            limit=limit,
            refusal=refusal,
            warehouse_error=error,
        )

    found = _listing(named_in or loaded, name, view)
    if isinstance(found, ListRefusal):
        return page(refusal=found)
    routed = RoutedCall(
        call=parse_call(Call()),
        measures=(
            RoutedMeasure(
                name=name,
                model=found.anchor,
                clock=None,
                clock_set_by=None,
                window_applied=None,
                readings=(found.reading,),
                moments=(),
            ),
        ),
        routing=(),
    )
    bound: BoundView | None = None
    if view is not None and view.row_conditions:
        binding = bind_view(loaded, routed, view, connection=connection)
        if isinstance(binding, Refusal):
            return page(refusal=_list_refusal(binding))
        bound = binding
    now = dt.datetime.now(dt.UTC)
    try:
        built = _built(loaded, routed, found, bound, now, search=search)
    except _NotFirst as stopped:
        return page(refusal=_not_first(str(stopped)))
    except _Unbuilt:
        return page(refusal=_cannot(name))
    except _Unsearchable:
        return page(refusal=_UNSEARCHABLE)
    listed_tree, count_tree, first = built
    if bound is not None:
        for tree in (listed_tree, count_tree, *(s.tree for s in first)):
            fault = verify_statement(loaded, tree, bound)
            if fault is not None:
                refusal = ListRefusal(
                    code="not_permitted",
                    message=not_permitted_message(fault),
                    fix=fault.fix,
                    not_permitted=fault,
                )
                return page(refusal=refusal)
    as_of: Literal["now"] | None = "now" if _dated(loaded, found) else None
    trees = (listed_tree, count_tree)
    ran = _run(package, view, bound, connection, trees, first, limit, offset)
    if isinstance(ran, ListRefusal):
        return page(refusal=ran)
    if isinstance(ran, WarehouseError):
        return page(count_of=found.count_of, as_of=as_of, error=ran)
    listed, total = ran
    return page(count_of=found.count_of, as_of=as_of, listed=listed, total=total)


# ---------------------------------------------------------------- what a name lists


def _listing(loaded: LoadedPackage, name: str, view: CallerView | None) -> _Listing | ListRefusal:
    """The table, the reading and the counted entity for `name`, or `not_an_attribute`."""
    from semantic_rails._hidden import roles
    from semantic_rails.seam import own_table

    try:
        reference = parse(name, "reference")
    except GrammarError:
        return _not_an_attribute(loaded, name, view)
    assert isinstance(reference, Reference)
    entities = loaded.graph.entities
    by_role = roles(loaded)
    steps = [step.name for step in reference.steps]
    anchor: str | None = None
    if len(steps) == 1:
        dim_holders = [m for m, d in loaded.models.items() if steps[0] in _own_columns(d)]
        if steps[0] in entities:
            anchor = own_table(loaded, steps[0])
        elif dim_holders:
            if len(dim_holders) == 1 and steps[0] in loaded.models[dim_holders[0]].dimensions:
                anchor = dim_holders[0]
        elif steps[0] in by_role and not any(steps[0] in d.derived for d in loaded.models.values()):
            holders = [
                m for m, d in loaded.models.items() if any(k.role == steps[0] for k in d.keys)
            ]
            anchor = holders[0] if len(holders) == 1 else None
    elif steps[0] in entities:
        if len(steps) == 2:
            anchor = entities[steps[0]].attributes.get(steps[1]) or own_table(loaded, steps[0])
        else:
            anchor = own_table(loaded, steps[0])
    elif steps[0] in by_role:
        holders = [m for m, d in loaded.models.items() if any(k.role == steps[0] for k in d.keys)]
        anchor = holders[0] if len(holders) == 1 else None
    if anchor is None or anchor not in loaded.models:
        return _not_an_attribute(loaded, name, view)
    try:
        got = resolve_reference(loaded, anchor, reference, place="by")
    except Exception:  # noqa: BLE001 - a name the router cannot read lists nothing
        return _not_an_attribute(loaded, name, view)
    if not isinstance(got, Reading) or got.reads not in ("attribute", "dimension", "key"):
        return _not_an_attribute(loaded, name, view)
    if got.reads in ("dimension", "key"):
        return _Listing(anchor, got, _own_entity(loaded, anchor))
    return _Listing(anchor, got, got.entity)


def _own_entity(loaded: LoadedPackage, model: str) -> str | None:
    """The entity a table's rows are the members of: its primary key's, else its one unique
    key's; None for a table of events."""
    keys = [k for k in loaded.models[model].keys if k.role is None and len(k.columns) == 1]
    for kind in ("primary", "unique"):
        found = [k.entity for k in keys if k.kind == kind]
        if len(found) == 1:
            return found[0]
    return None


def _dated(loaded: LoadedPackage, found: _Listing) -> bool:
    """Whether the listing reads a dated table, which it reads as of now."""
    models = {found.anchor, found.reading.supplier}
    if found.reading.way is not None:
        models |= {hop.model for hop in found.reading.way.hops}
    return any(loaded.models[m].valid is not None for m in models if m in loaded.models)


def _not_an_attribute(loaded: LoadedPackage, name: str, view: CallerView | None) -> ListRefusal:
    """A name that is not an attribute gives an empty page and the refusal
    `not_an_attribute`, whose fix offers the closest names a listing takes, never one the
    caller's view hides. No table is named."""
    import difflib

    from semantic_rails._catalog import catalog_entries
    from semantic_rails.seam import own_table

    names = sorted(
        {
            e.name
            for e in catalog_entries(loaded.whole or loaded, view, names_only=True)
            if e.kind in ("attribute", "dimension", "role")
            or (e.kind == "entity" and own_table(loaded, e.name) is not None)
        }
    )
    # never the name refused itself: a dimension several tables list is in the catalog
    closest = difflib.get_close_matches(name, [n for n in names if n != name], n=3, cutoff=0.5)
    listing = [m for m in loaded.models.values() if name in _own_columns(m)]
    several = name in names and len(listing) > 1
    no_members = (
        name in loaded.graph.entities
        and name not in loaded.unknown
        and own_table(loaded, name) is None
    )
    return ListRefusal(
        code="not_an_attribute",
        message=(
            f"{name} is a dimension that several tables list, so it names no one list of values."
            if several
            else f"{name} has no table that lists its members, so its values cannot be listed."
            if no_members
            else f"{name} is not an entity, attribute or dimension whose values can be listed."
        ),
        fix=(
            "closest names: " + ", ".join(closest)
            if closest
            else "call catalog() with kind entity, attribute or dimension for the names values takes"
        ),
    )


def _cannot(name: str) -> ListRefusal:
    """A name the statement builder cannot list (a member's key of several columns, a reading it
    does not build): `unsupported`, as what cannot be built small is."""
    return ListRefusal(
        code="unsupported",
        message=f"The values of {name} cannot be listed in 0.4.0.",
        fix="ask query for it by name in by, which gives each value as a group",
    )


def _not_first(message: str) -> ListRefusal:
    """A page that relies on what is not known before the rows are read."""
    return ListRefusal(
        code="unsupported",
        message=message,
        fix="list the values of a column the table holds, or ask without a row condition",
    )


def _list_refusal(refusal: Refusal) -> ListRefusal:
    """`bind_view`'s refusal as the page's."""
    found = refusal.not_permitted
    if found is not None:
        return ListRefusal(
            code="not_permitted",
            message=not_permitted_message(found),
            fix=found.fix,
            not_permitted=found,
        )
    return ListRefusal(
        code="unsupported",
        message=refusal.message,
        fix="ask on a warehouse that binds parameters, or without a row condition",
    )


# ---------------------------------------------------------------- the statements


class _Unbuilt(Exception):
    """The statement builder cannot read the name from its table on this warehouse."""


class _NotFirst(Exception):
    """Under a row condition, a value of the page cannot be computed before it."""


class _Unsearchable(Exception):
    """The `search` word holds a letter whose lower case differs between warehouses, or a
    character no warehouse reads as text, so no text word reads it alike everywhere."""


def _built(
    loaded: LoadedPackage,
    routed: RoutedCall,
    found: _Listing,
    bound: BoundView | None,
    now: dt.datetime,
    *,
    search: str | None,
) -> tuple[SqlSelect, SqlSelect, list[Statement]]:
    """The listing statement (each value, its count of members and the number of values, sorted
    by value, no `LIMIT` yet) and the count of values on its own, from one build of the reads, and
    the statements that run before them."""
    from semantic_rails._statements import before_rows
    from semantic_rails._statements._context import Ctx, Unsupported
    from semantic_rails._statements._source import Source

    try:
        ctx = Ctx(loaded, routed, now, bound)
        source = Source(ctx, found.anchor)
        moment = ctx.now_literal()
        source.apply_view(moment)
        value = source.reading(found.reading, moment)
        tests: list[SqlExpr] = []
        if loaded.models[found.anchor].valid is not None:  # a dated table, as of now
            tests += source.covers(source.alias, found.anchor, moment)
        reached = source.found(found.reading, moment)
        if reached is not None:
            tests.append(reached)
        tests.append(SqlBinary(value, "IS NOT", SqlLiteral(None)))
        if search is not None:
            try:
                tests.append(build_filter_condition(value, "contains", search, as_text=True))
            except SemanticLayerError:  # a letter no text word reads alike everywhere
                raise _Unsearchable from None
        shown = source.shown()
        kept = value if shown is None else shown.value(value)
        member = _member(ctx, source, found, moment)
        keyed = None if member is None else SqlBinary(member, "IS NOT", SqlLiteral(None))
        if keyed is not None and keyed not in tests:  # a row with no member's key holds none
            tests.append(keyed)
    except Unsupported:
        raise _Unbuilt from None
    count = SqlCall("COUNT", [member], distinct=True) if member is not None else _rows()
    listed = source.select(
        [
            SqlField(kept, _VALUE),
            SqlField(count, _COUNT),
            SqlField(SqlWindow(_rows()), _TOTAL),
        ],
        where=tests,
        group_by=[kept],
    )
    if kept is not value:  # worked out for the rows shown: sorted once they are grouped
        name = ctx.name("listed")
        columns = [SqlField(SqlIdentifier([name, f.alias]), f.alias) for f in listed.select]
        ctes = [*listed.ctes, SqlCte(name, replace(listed, ctes=[]))]
        listed = SqlSelect(columns, SqlTableRef(name, name), ctes=ctes)
        kept = columns[0].expression
    listed = _ordered(listed, kept, loaded.warehouse)
    counted = source.select(
        [SqlField(SqlCall("COUNT", [value], distinct=True), _TOTAL)], where=tests
    )
    try:
        (listed, counted), first = before_rows(ctx, [listed, counted])
    except Unsupported as fault:
        raise _NotFirst(fault.message) from None
    return listed, counted, first


def _member(ctx: Any, source: Any, found: _Listing, moment: SqlExpr) -> SqlExpr | None:
    """The key of the member that holds each value: the counted entity's key as the row reaches
    it; None when the table's rows are counted."""
    if found.count_of is None:
        return None
    reading = found.reading
    if (
        reading.way is None or reading.reads == "key"
    ):  # own dimension or key: the table's own entity
        columns = ctx.entity_key(found.anchor, found.count_of)
        if columns is None or len(columns) != 1:
            return None
        member: SqlExpr = source.column(columns[0])
        return member
    keys = source.carried_key(source.walk(reading.way, moment))
    if len(keys) != 1:
        from semantic_rails._statements._context import Unsupported

        raise Unsupported(reading.reference, "a member's key of several columns is not counted")
    first: SqlExpr = keys[0]
    return first


def _rows() -> SqlExpr:
    return SqlCall("COUNT", [SqlLiteral(1)])


def _ordered(select: SqlSelect, value: SqlExpr, warehouse: str) -> SqlSelect:
    """Sorted by value. On PostgreSQL the key sorts by code point, written as the two keys that
    are right for every column type, as `query` writes a key whose type is not known;
    elsewhere the warehouse's own order already is."""
    if warehouse == "postgres":
        return replace(select, order_by=[SqlOrder(value, "ASC", True, "C", text_known=False)])
    if warehouse == "clickhouse":  # an Enum by its text, as every text sorts
        return replace(select, order_by=[SqlOrder(value, "ASC", enum_as_text=True)])
    return replace(select, order_by=[SqlOrder(value, "ASC")])


def _paged(select: SqlSelect, limit: int, offset: int) -> SqlSelect:
    return replace(select, limit=limit, offset=offset or None)


# ---------------------------------------------------------------- on the connection


def _run(
    package: Package,
    view: CallerView | None,
    bound: BoundView | None,
    connection: object,
    trees: tuple[SqlSelect, SqlSelect],
    first: list[Statement],
    limit: int,
    offset: int,
) -> tuple[list[ValueCount], int] | WarehouseError | ListRefusal:
    """The page on one connection: what runs `first`, the listing statement, then the count of
    values only when a page past the first holds no value. A statement with placeholders on a connection that binds
    none sends nothing (`unsupported`)."""
    from semantic_rails._answer import (
        UNREADABLE_VALUE,
        Unreadable,
        _cell,
        _names,
        reads_conditioned,
        whole,
    )
    from semantic_rails._comparison_types import beside_numbers, probe_problem
    from semantic_rails._connection import no_connection_error, opened
    from semantic_rails._hidden import error_names_hidden, hidden_names
    from semantic_rails._view_slots import values_for, written_values
    from semantic_rails._warehouse_errors import ConnectionFailed, StatementFailed
    from semantic_rails.renderer import render_statement
    from semantic_rails.sql_preparation import Purpose

    loaded: LoadedPackage = package._loaded
    listed_tree = _paged(trees[0], limit, offset)
    count_tree = trees[1]
    page_sql, count_sql = (render_statement(t, loaded.warehouse) for t in (listed_tree, count_tree))
    withheld = view is not None and not view.sees_sql
    try:
        with opened(package, connection, time_zone=loaded.timezone) as conn:
            if conn is None:
                return no_connection_error()
            if not conn.binds_parameters and (page_sql.parameters or count_sql.parameters):
                return _UNBOUND

            def run(
                tree: SqlSelect, statement: Any, names: Sequence[str], purpose: Purpose = "values"
            ) -> Any:
                try:
                    values = () if view is None else values_for(view, statement.parameters)
                except Exception:  # noqa: BLE001 - a slot the view cannot fill: nothing is sent
                    return _UNBOUND
                try:
                    return conn.run(
                        statement,
                        values,
                        purpose=purpose,
                        column_count=len(names),
                        columns=names,
                    )
                except StatementFailed as fault:  # a row's value may be quoted, or a hidden name
                    error = fault.error
                    if (
                        withheld
                        or reads_conditioned(loaded, tree, bound)
                        or error_names_hidden(loaded, error.message, hidden_names(loaded, view))
                    ):
                        error = error.model_copy(update={"message": None})
                    return error

            for statement in first:
                types = "comparison_types" in statement.purposes
                columns = _names(statement.tree)
                rendered = render_statement(statement.tree, loaded.warehouse)
                purpose: Purpose = "comparison_types" if types else "computed_values"
                got = run(statement.tree, rendered, columns, purpose)
                if not hasattr(got, "rows"):
                    return got
                if not types:
                    continue
                try:
                    problem = probe_problem(got.rows, columns, written_values(view, statement))
                except ValueError:
                    return WarehouseError(
                        kind="warehouse_error", message=UNREADABLE_VALUE, code=None
                    )
                if problem is not None:
                    return _not_first(problem.message)
                conn.numbers = beside_numbers(columns, got.rows[0], statement.written)
            got = run(listed_tree, page_sql, [_VALUE, _COUNT, _TOTAL])
            if not hasattr(got, "rows"):
                return got
            rows = got.rows
            try:  # a count the engine cannot read is failed, never a crash
                total = whole(rows[0][2]) if rows else 0
                listed = [ValueCount(value=_cell(row[0]), count=whole(row[1])) for row in rows]
                if not rows and offset > 0:
                    counted = run(count_tree, count_sql, [_TOTAL])
                    if not hasattr(counted, "rows"):
                        return counted
                    total = (whole(counted.rows[0][0]) or 0) if counted.rows else 0
            except Unreadable:
                return WarehouseError(kind="warehouse_error", message=UNREADABLE_VALUE, code=None)
    except ConnectionFailed as fault:
        error = fault.error
        return error.model_copy(update={"message": None}) if withheld else error
    return listed, total


_UNSEARCHABLE = ListRefusal(
    code="unsupported",
    message=(
        "The search word holds a letter whose lower case differs from one warehouse to another, "
        "or a character no warehouse reads as text, so no page is searched by it."
    ),
    fix="search by a word without that letter or character, or list the values without search",
)

_UNBOUND = ListRefusal(
    code="unsupported",
    message=(
        "A row condition needs a connection that binds parameters, and this one binds none, "
        "so nothing ran."
    ),
    fix="ask through a connection that binds parameters, or without a row condition",
)
