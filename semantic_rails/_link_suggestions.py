"""Advisory single-column lookups from unbound columns to declared member keys."""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any, NamedTuple

from semantic_rails import _profiler as sql
from semantic_rails._live_checks import _Lines, _NotLowered, _Run
from semantic_rails.db_parts.base import WarehouseAdapter
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.package_model import LoadedPackage
from semantic_rails.sql_ast import SqlIdentifier

PAIR_LIMIT = 64  # counts every attempted pair, including those with no matches


class _Target(NamedTuple):
    model: str
    column: str
    entity: str


def _inventory(run: _Run, models: Sequence[str] | None, deadline: float):
    targets: dict[str, list[_Target]] = defaultdict(list)
    bound: dict[str, set[str]] = defaultdict(set)
    tables = {}
    complete = True
    for model, definition in sorted(run.loaded.models.items()):
        run.timeout_s = deadline - time.monotonic()
        if run.timeout_s <= 0:
            complete = False
            break
        table = run.table(model)
        if not table.found or (table.listing and not table.listing.complete):
            complete = False
            continue
        tables[model] = table
        for key in definition.keys:
            for part in key.columns:
                for name in run.real_columns(model, part):
                    bound[table.relation].add(table.spelling(name) or name)
            if key.role or key.kind == "foreign" or len(key.columns) != 1:
                continue
            name = key.columns[0]
            column = table.spelling(name)
            if column and name not in definition.derived and sql._family(table.columns[column]):
                kind = sql._unwrapped_type(table.columns[column])
                targets[kind].append(_Target(model, column, key.entity))

    # Count pairs by type and physical table without materializing their cross product.
    same = Counter(
        (kind, tables[t.model].relation) for kind, group in targets.items() for t in group
    )
    sources = {}
    for model, table in tables.items():
        if models is not None and model not in models:
            continue
        for column in sorted(table.columns.keys() - bound[table.relation]):
            kind = sql._unwrapped_type(table.columns[column])
            count = len(targets[kind]) - same[kind, table.relation]
            if count:
                sources[model, column] = (kind, count)
    return sources, targets, complete


def suggest_links(
    loaded: LoadedPackage,
    adapter: WarehouseAdapter,
    *,
    models: Sequence[str] | None,
    timeout_s: float,
    max_rows: int,
    full: bool,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    dialect = dialect_for_warehouse(loaded.warehouse)
    run = _Run(adapter, loaded, dialect, _Lines({}), full, True, timeout_s, max_rows, None)
    report: dict[str, Any] = dict(
        advisory=True, limit=PAIR_LIMIT, examined=0, total=None, truncated=True, candidates=[]
    )
    sources, targets, inventoried = _inventory(run, models, deadline)
    if inventoried:
        report["total"] = sum(count for _, count in sources.values())
    verified: dict[_Target, sql.TableCounts] = {}

    limits = dict(counts_only=True, full=full, max_rows=max_rows, time_zone=run.zone)

    def options() -> dict[str, Any]:
        return dict(limits, timeout_s=max(0.0, deadline - time.monotonic()))

    def probe(model: str, column: str, target: _Target) -> tuple[dict[str, Any] | None, bool]:
        """A positive proposal, and whether this comparison covered its whole population."""
        table = run.table(target.model)
        valid = loaded.models[target.model].valid
        if valid and run.missing(target.model, valid):
            return None, False
        try:
            as_of = run.as_of(target.model, valid) if valid else None
        except _NotLowered:
            return None, False
        member = [SqlIdentifier([target.column])]
        if target not in verified:
            target_options = dict(options(), table=table.relation, key=member, as_of=as_of)
            verified[target] = sql.check_unique(adapter, loaded.warehouse, **target_options)
        proof = verified[target]
        if proof.status != "ok" or proof.read.whole is not True:
            return None, False
        healthy = proof.counts["rows"] and not (
            proof.counts["blank_keys"] or proof.counts["repeated_keys"]
        )
        if not healthy:
            return None, True
        lookup = sql.MemberLookup(table.relation, [SqlIdentifier([column])], member, as_of)
        found = sql.check_link(
            adapter, loaded.warehouse, table=run.table(model).relation, lookup=lookup, **options()
        )
        if found.status != "ok":
            return None, False
        c = found.counts
        whole = found.read.whole is True
        if not c["one_match"] or c["multiple_matches"]:
            return None, whole
        distinct = (c["targets_reached"] or 0) + (c["orphan_keys"] or 0)
        kind = "unique" if whole and distinct == found.read.rows else "unverified"
        if (c["most_rows_per_target"] or 0) > 1:
            kind = "1:N"
        coverage = "partial" if c["null_source"] or c["zero_matches"] else "all_examined"
        candidate = dict(
            advisory=True,
            source_model=model,
            source_column=column,
            target_model=target.model,
            target_column=target.column,
            entity=target.entity,
            kind=kind,
            tested_scope="complete" if whole else "bounded",
            rows=found.read.rows,
            target_rows=proof.counts["rows"],
            distinct_source=distinct,
            coverage=coverage,
        )
        candidate.update({name: c[name] for name in sql.MATCH_COUNTS})
        return candidate, whole

    for (model, column), (kind, count) in sources.items():
        matched = []
        complete = 0
        for target in targets[kind]:
            if report["examined"] == PAIR_LIMIT or time.monotonic() >= deadline:
                break
            if run.table(model).relation == run.table(target.model).relation:
                continue
            report["examined"] += 1
            candidate, whole = probe(model, column, target)
            complete += whole
            if candidate:
                matched.append(candidate)
        entities = sorted({c["entity"] for c in matched})
        namespace = "single" if inventoried and complete == count else "unverified"
        for candidate in matched:
            candidate.update(
                entities=entities, namespace="ambiguous" if len(entities) > 1 else namespace
            )
        report["candidates"].extend(matched)
        if report["examined"] == PAIR_LIMIT or time.monotonic() >= deadline:
            break
    report["truncated"] = not inventoried or report["examined"] < report["total"]
    return report
