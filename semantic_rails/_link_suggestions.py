"""Advisory single-column lookups from unbound columns to declared member keys."""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from typing import Any, NamedTuple

from semantic_rails import _profiler as sql
from semantic_rails._live_checks import _Lines, _NotLowered, _Run
from semantic_rails.db_parts.base import WarehouseAdapter
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.package_model import LoadedPackage
from semantic_rails.sql_ast import SqlIdentifier

PAIR_LIMIT = 256  # link comparisons run unless the caller sets a cap; the time limit bounds both


class _Target(NamedTuple):
    model: str
    column: str
    entity: str


def _bucket(type_name: str) -> str | None:
    """Types every warehouse compares with each other: text of any width, signed integers of any
    width, unsigned ones, decimals. Any other type with an order pairs only with itself."""
    family = sql._family(type_name)
    head = sql._unwrapped_type(type_name)
    if family == "number" and "INT" in head:
        return "unsigned" if head.startswith("U") else "integer"
    if head.startswith(("DEC", "NUMERIC", "NUMBER", "BIGNUMERIC")):
        return "decimal"
    return "text" if family == "text" else family and head


def _inventory(run: _Run, models: Sequence[str] | None, source_column: str | None, deadline: float):
    targets: dict[str | None, list[_Target]] = defaultdict(list)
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
            if column and name not in definition.derived and _bucket(table.columns[column]):
                kind = _bucket(table.columns[column])
                targets[kind].append(_Target(model, column, key.entity))

    # Count pairs by type and physical table without materializing their cross product.
    same = Counter(
        (kind, tables[t.model].relation) for kind, group in targets.items() for t in group
    )
    sources = {}
    for model, table in tables.items():
        if models is not None and model not in models:
            continue
        columns = table.columns.keys() - bound[table.relation]
        if projected := run.model(model).distinct:
            columns.intersection_update(table.spelling(c) or c for c in projected)
        if source_column is not None:
            columns.intersection_update([source_column])
        for column in sorted(columns):
            kind = _bucket(table.columns[column])
            count = len(targets[kind]) - same[kind, table.relation]
            if count:
                sources[model, column] = (kind, count)
    return sources, targets, tables, complete


def _ordered(sources: Any, targets: Any, tables: Any) -> Iterator[tuple[str, str, _Target]]:
    """Each pair once: a column named after the target's entity or key first, then the other
    key-like columns, then the rest. One pass per rank holds no cross product."""
    for rank in range(3):
        for (model, column), (kind, _) in sources.items():
            low = column.lower()
            for target in targets[kind]:
                if tables[model].relation == tables[target.model].relation:
                    continue
                named = target.entity.lower() in low or low == target.column.lower() != "id"
                if rank == (0 if named else 1 if sql._key_like(column) else 2):
                    yield model, column, target


def suggest_links(
    loaded: LoadedPackage,
    adapter: WarehouseAdapter,
    models: Sequence[str] | None,
    limit: int | None = None,
    *,
    source_column: str | None = None,
    timeout_s: float,
    max_rows: int,
    full: bool,
) -> dict[str, Any]:
    limit = limit or PAIR_LIMIT
    deadline = time.monotonic() + timeout_s
    dialect = dialect_for_warehouse(loaded.warehouse)
    run = _Run(adapter, loaded, dialect, _Lines({}), full, True, timeout_s, max_rows, None)
    report: dict[str, Any] = dict(
        advisory=True, limit=limit, examined=0, skipped=0, total=None, truncated=True
    )
    sources, targets, tables, inventoried = _inventory(run, models, source_column, deadline)
    if inventoried:
        report["total"] = sum(count for _, count in sources.values())
    limits = dict(counts_only=True, full=full, max_rows=max_rows, time_zone=run.zone)

    def options() -> dict[str, Any]:
        return dict(limits, timeout_s=max(0.0, deadline - time.monotonic()))

    def anchor(target: _Target) -> tuple[Any, int] | str:
        """The target's dated scope and row count when every key is present once; else why not."""
        valid = loaded.models[target.model].valid
        if valid and run.missing(target.model, valid):
            return "unverified"
        try:
            as_of = run.as_of(target.model, valid) if valid else None
        except _NotLowered:
            return "unverified"
        proof = sql.check_unique(
            adapter,
            loaded.warehouse,
            table=run.source(target.model),
            key=[SqlIdentifier([target.column], quoted=True)],
            as_of=as_of,
            **options(),
        )
        if proof.status != "ok" or proof.read.whole is not True:
            return "unverified"
        for reason in ("blank_keys", "repeated_keys"):
            if proof.counts[reason]:
                return reason
        return (as_of, proof.counts["rows"]) if proof.counts["rows"] else "empty"

    def probe(
        model: str, column: str, target: _Target, as_of: Any, target_rows: int
    ) -> tuple[dict[str, Any] | None, bool]:
        """A positive proposal, and whether this comparison covered its whole population."""
        keys = (
            [SqlIdentifier([column], quoted=True)],
            [SqlIdentifier([target.column], quoted=True)],
        )
        lookup = sql.MemberLookup(run.source(target.model), *keys, as_of)
        found = sql.check_link(
            adapter, loaded.warehouse, table=run.source(model), lookup=lookup, **options()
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
        candidate = dict(advisory=True, source_model=model, source_column=column, kind=kind)
        candidate.update(
            target_model=target.model, target_column=target.column, entity=target.entity
        )
        candidate.update(tested_scope="complete" if whole else "bounded", coverage=coverage)
        candidate.update(rows=found.read.rows, target_rows=target_rows, distinct_source=distinct)
        candidate.update({name: c[name] for name in sql.MATCH_COUNTS})
        return candidate, whole

    anchors: dict[_Target, tuple[Any, int] | str] = {}
    matched: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    settled: Counter[tuple[str, str]] = Counter()  # targets compared whole or ruled out
    for model, column, target in _ordered(sources, targets, tables):
        if report["examined"] == limit or time.monotonic() >= deadline:
            break
        if target not in anchors:
            anchors[target] = anchor(target)
        usable = anchors[target]
        if isinstance(usable, str):  # no comparison is run, and none of the cap is used
            report["skipped"] += 1
            settled[model, column] += usable != "unverified"
            continue
        report["examined"] += 1
        candidate, whole = probe(model, column, target, *usable)
        settled[model, column] += whole
        if candidate:
            matched[model, column].append(candidate)
    flawed = {target: why for target, why in anchors.items() if isinstance(why, str)}
    report["blocked"] = [dict(target._asdict(), reason=why) for target, why in flawed.items()]
    report["candidates"] = []
    for source, group in matched.items():
        entities = sorted({c["entity"] for c in group})
        whole = inventoried and settled[source] == sources[source][1]
        namespace = "ambiguous" if len(entities) > 1 else "single" if whole else "unverified"
        for candidate in group:
            candidate.update(entities=entities, namespace=namespace)
        report["candidates"].extend(group)
    settled_pairs = report["examined"] + report["skipped"]
    report["truncated"] = not inventoried or settled_pairs < report["total"]
    return report
