"""Build-time endpoint-set comparisons on one author-identified warehouse snapshot."""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from functools import cache
from typing import Any

from semantic_rails import _profiler as sql
from semantic_rails import sql_ast as ast
from semantic_rails._live_checks import _Lines, _NotLowered, _Run, _Table
from semantic_rails._statements._context import matched
from semantic_rails._statements._counts import _flag
from semantic_rails.db_parts.base import WarehouseAdapter
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.package_model import Package
from semantic_rails.routing import EntityWay
from semantic_rails.sql_ast import SqlField, SqlSelect, SqlTableRef

_ONE = ast.SqlLiteral(1)
_ZERO = ast.SqlLiteral(0)


class _Evidence(_Run):
    def __init__(self, package: Package, session: sql._Session, full: bool, max_rows: int):
        bounds = (full, True, session.timeout_s, max_rows, None)
        super().__init__(session.adapter, package._loaded, session.dialect, _Lines({}), *bounds)
        self.deadline = session.started + session.timeout_s

    def table(self, model: str) -> _Table:
        self.timeout_s = self.deadline - time.monotonic()
        if self.timeout_s <= 0:
            raise sql._Stopped
        table = super().table(model)
        if table.listing and table.listing.status == "stopped":
            raise sql._Stopped
        if not table.found:
            raise _NotLowered("A table could not be identified in the shared snapshot.")
        return table

    def scope(self, way: EntityWay) -> tuple[Any, ...]:
        """The physical source and grain, and the key domain shared by both endpoint sets."""
        model = way.model
        definition = self.model(model)
        snap = definition.snapshot
        subject = snap.of if snap else None
        keys = [
            (k.kind, k.entity, [self.expr(model, c) for c in k.columns])
            for k in definition.keys
            if k.role is None and (k.kind in {"primary", "unique"} or subject == k.entity)
        ]
        snapshot = (snap.of, snap.every) if snap else None
        roster, key = self._roster(way.entity)
        table = self.table(roster)
        # A moved roster with the same key can be compared on this snapshot. A derived
        # key with no catalog type needs the same underlying table and expression.
        domain = tuple((self.expr(roster, c), table.type_of(c) or table.relation) for c in key)
        return self.source(model), keys, definition.valid, snapshot, domain

    def _roster(self, entity: str) -> tuple[str, tuple[str, ...]]:
        roster = self._member(entity)
        key = self.ctx.entity_key(roster, entity) if roster else None
        if not roster or not key:
            raise _NotLowered("An entity has no unambiguous member table.")
        return roster, key

    def endpoints(
        self, way: EntityWay, side: str, ctes: list[ast.SqlCte], joins: list[ast.SqlJoin]
    ) -> tuple[list[ast.SqlExpr], ast.SqlExpr, ast.SqlExpr]:
        first = way.hops[0]
        active = sql._eq(sql._col("sides", "side"), ast.SqlLiteral(side))
        carried: list[ast.SqlExpr] = [
            ast.SqlCase([ast.SqlCaseWhen(active, sql._col("sample_rows", f"{side}{i}"))])
            for i in range(len(first.columns))
        ]
        multiplicities: list[ast.SqlExpr] = []

        def follow(model: str, key: Sequence[str], values: Sequence[str], many: bool) -> None:
            # Carry a key only through a single hit. ClickHouse fills a missed join with zero.
            valid = self.model(model).valid
            lookup = sql.MemberLookup(
                self.source(model),
                carried,
                [self.expr(model, c) for c in key],
                self.as_of(model, valid) if valid else None,
            )
            name = f"{side}_hop{len(joins)}"
            ctes.append(
                sql._member_counts(
                    name, lookup, carry=[self.expr(model, c) for c in values], many=many
                )
            )
            equal = [sql._eq(v, sql._col(name, f"m{i}")) for i, v in enumerate(carried)]
            joins.append(ast.SqlJoin("LEFT", SqlTableRef(name), ast.boolean_chain("AND", equal)))
            hits = ast.SqlCall("COALESCE", [sql._col(name, "frequency"), _ZERO])
            multiplicities.append(hits)
            carried[:] = [
                ast.SqlCase([ast.SqlCaseWhen(sql._eq(hits, _ONE), sql._col(name, f"e{i}"))])
                for i in range(len(values))
            ]

        previous = first
        for index, hop in enumerate(way.hops):
            if index:
                _, prior_key = self._roster(previous.entity)
                lookup = self.ctx.foreign_key if hop.kind == "any" else self.ctx.entity_key
                key = lookup(hop.model, previous.entity)
                if not key or not (on := matched(prior_key, key, prior_key)):
                    raise _NotLowered("A route has no comparable lookup key.")
                follow(hop.model, on, hop.columns, hop.kind == "any")
            roster, key = self._roster(hop.entity)
            if not (on := matched(hop.columns, key, key)):
                raise _NotLowered("A member key changes width.")
            follow(roster, on, key, False)
            previous = hop
        multiple = ast.boolean_chain("OR", [ast.SqlBinary(n, ">", _ONE) for n in multiplicities])
        return carried, _flag(sql._eq(multiplicities[-1], _ONE)), multiple


def _counts(
    session: sql._Session,
    sides: list[tuple[str, _Evidence, EntityWay]],
    table: SqlTableRef,
    limit: int | None,
) -> dict[str, int]:
    starts = [
        SqlField(run.expr(way.model, c), f"{side}{i}")
        for side, run, way in sides
        for i, c in enumerate(way.hops[0].columns)
    ]
    # Read the bounded sample once. Give each physical row an id before expanding it
    # onto the two comparison sides; the inactive side's lookup key is always NULL.
    limited = SqlSelect(starts, table, limit=limit)
    numbered = [SqlField(sql._col("", f.alias), f.alias) for f in starts]
    # Any order gives distinct ids; Snowflake refuses ROW_NUMBER with none.
    order = [ast.SqlOrderTerm(sql._col("", starts[0].alias))]
    rank = ast.SqlWindow(ast.SqlCall("ROW_NUMBER", []), order_by=order)
    numbered.append(SqlField(rank, "source_id"))
    lanes = [SqlSelect([SqlField(ast.SqlLiteral(side), "side")]) for side, _, _ in sides]
    ctes = [
        ast.SqlCte("input_rows", limited),
        ast.SqlCte("sample_rows", SqlSelect(numbered, SqlTableRef("input_rows"))),
        ast.SqlCte("sides", ast.SqlSetQuery("UNION ALL", lanes)),
    ]
    joins = [ast.SqlJoin("CROSS", SqlTableRef("sides"))]
    (left, old, left_many), (right, new, right_many) = [
        run.endpoints(way, side, ctes, joins) for side, run, way in sides
    ]
    endpoints = [ast.SqlCall("COALESCE", [a, b]) for a, b in zip(left, right, strict=True)]
    uncertain = _flag(ast.SqlBinary(left_many, "OR", right_many))
    source = sql._col("sample_rows", "source_id")
    flags = {"old_hit": old, "new_hit": new, "uncertain": uncertain}
    members = [
        SqlField(source, "source_id"),
        *(_maximum(expr, name) for name, expr in flags.items()),
    ]
    per_member = SqlSelect(
        members, SqlTableRef("sample_rows"), joins=joins, group_by=[source, *endpoints]
    )
    ctes.append(ast.SqlCte("per_member", per_member))
    member = {name: sql._col("per_member", name) for name in flags}
    different = ast.SqlBinary(member["old_hit"], "<>", member["new_hit"])
    row_flags = [_maximum(expr, "row_" + name) for name, expr in member.items()]
    row_flags.append(SqlField(sql._sum_when(different, _ONE), "differences"))
    per_row = SqlSelect(
        row_flags, SqlTableRef("per_member"), group_by=[sql._col("per_member", "source_id")]
    )
    ctes.append(ast.SqlCte("per_row", per_row))
    had, has, diff = (
        sql._col("per_row", name) for name in ("row_old_hit", "row_new_hit", "differences")
    )
    populated = ast.SqlBinary(had, "+", has)
    both = sql._eq(populated, ast.SqlLiteral(2))
    outcomes = {
        "neither": sql._eq(populated, _ZERO),
        "baseline_only": ast.SqlBinary(had, ">", has),
        "candidate_only": ast.SqlBinary(has, ">", had),
        "agreed": ast.SqlBinary(both, "AND", sql._eq(diff, _ZERO)),
        "observed_endpoint_disagreements": ast.SqlBinary(
            both, "AND", ast.SqlBinary(diff, ">", _ZERO)
        ),
    }
    counts = [SqlField(sql._sum_when(test, _ONE), label) for label, test in outcomes.items()]
    counts.append(
        SqlField(
            ast.SqlCall("SUM", [sql._col("per_row", "row_uncertain")]), "indeterminate_source_rows"
        )
    )
    counts.append(SqlField(sql._count_all(), "source_rows"))
    row = session.one(SqlSelect(counts, SqlTableRef("per_row"), ctes=ctes))
    support = {name: sql._int(value) for name, value in row.items()}
    rows = support["source_rows"]
    if (
        min(support.values()) < 0
        or support["indeterminate_source_rows"] > rows
        or sum(support[label] for label in outcomes) != rows
    ):
        raise sql._Failed(session._unreadable())
    return support


def _maximum(column: ast.SqlExpr, alias: str) -> SqlField:
    return SqlField(ast.SqlCall("MAX", [column]), alias)


def route_evidence(
    baseline: Package,
    candidate: Package,
    pairs: Iterable[tuple[str, EntityWay, EntityWay]],
    adapter: WarehouseAdapter,
    *,
    snapshot_id: str | None,
    full: bool,
    max_rows: int,
    timeout_s: float,
) -> list[dict[str, Any]]:
    """Count source rows by their two endpoint sets; share a read budget and an effective time."""
    session = sql._Session(
        adapter, dialect_for_warehouse(candidate.warehouse), timeout_s, candidate.timezone
    )
    old, new = (_Evidence(package, session, full, max_rows) for package in (baseline, candidate))
    new.started = old.started

    @cache
    def sample_limit(table: SqlTableRef) -> int | None:
        return max_rows if not full and sql._count(session, table) > max_rows else None

    @cache
    def observe(before: EntityWay, after: EntityWay) -> dict[str, Any]:
        try:
            if not snapshot_id or not snapshot_id.strip():
                raise _NotLowered("A shared snapshot or epoch identifier is required.")
            if (
                baseline.warehouse != candidate.warehouse
                or baseline.timezone != candidate.timezone
                or before.entity != after.entity
                or old.scope(before) != new.scope(after)
            ):
                raise _NotLowered("The source population, grain, time zone or endpoint differs.")
            table = old.source(before.model)
            limit = sample_limit(table)
            sides = [("old", old, before), ("new", new, after)]
            counts = _counts(session, sides, table, limit)
            item: dict[str, Any] = dict(
                status="observed",
                source=table.name,
                source_grain="projected_tuple" if table.distinct else "physical_source_row",
                tested_scope="complete" if limit is None else "bounded",
                **counts,
            )
            lost = ("baseline_only", "observed_endpoint_disagreements", "indeterminate_source_rows")
            if limit is None:  # every source row was read, with or without `full`
                item["strict_coverage_improvement"] = counts["candidate_only"] > 0 and not any(
                    counts[k] for k in lost
                )
            return item
        except _NotLowered as exc:
            return dict(status="not_comparable", reason=str(exc))
        except sql._Stopped:
            return dict(status="stopped", reason="Comparison time budget exhausted.")
        except sql._Failed:
            return dict(status="failed", reason="The warehouse could not compare these endpoints.")

    snapshot = dict(
        snapshot_id=snapshot_id,
        baseline_revision=baseline.revision,
        package_revision=candidate.revision,
        effective_at=old.started.isoformat(),
    )
    return [
        dict(selector=label, **snapshot, **observe(before, after)) for label, before, after in pairs
    ]
