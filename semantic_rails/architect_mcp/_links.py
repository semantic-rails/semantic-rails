"""Counts-only warehouse evidence for author-selected keys. No package edits."""

from __future__ import annotations

import contextlib
import time
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from itertools import chain, combinations
from pathlib import Path
from typing import Any

from semantic_rails import _profiler as sql
from semantic_rails import load_package
from semantic_rails._comparison_types import scalar_type
from semantic_rails._connection import ConnectionFailed, opened_connection
from semantic_rails._link_suggestions import _bucket, suggest_links
from semantic_rails._report_text import warehouse_said
from semantic_rails.db_parts.base import WarehouseAdapter
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.query_mcp._serve import Reply
from semantic_rails.reports import CheckReport, PackageInvalid, TableListing
from semantic_rails.result import WarehouseError
from semantic_rails.sql_ast import SqlTableRef

from ._replies import bounded, visible


@dataclass
class Coverage:
    """Session activity only. Never reuse a warehouse verdict across calls."""

    facts: sql.PackageFacts
    profiled: set[str] = field(default_factory=set)
    compared: set[str] = field(default_factory=set)


def inventory(
    folder: Path,
    args: dict[str, Any],
    seconds: float,
    *,
    solve: bool,
    history: dict[Path, Coverage] | None = None,
) -> Reply:
    deadline = time.monotonic() + seconds
    try:
        facts = sql.package_facts(folder)
        catalog, _, schema = facts.schema.rpartition(".")
        with opened_connection(facts, None) as adapter:
            if adapter is None:
                return Reply("Set connection in package.yml first.", is_error=True)
            listing = sql.list_tables(
                adapter,
                facts.warehouse,
                schema,
                catalog=catalog or None,
                ignore_case=facts.warehouse != "clickhouse",
                timeout_s=max(0, deadline - time.monotonic()),
            )
            if listing.tables is None:
                return Reply(
                    "Catalog unavailable. Check the connection and time limit.", is_error=True
                )
            batch = _Batch(adapter, facts.warehouse, listing, deadline)
            if solve:
                activity = history.get(folder) if history is not None else None
                if activity is None or activity.facts != facts:
                    activity = Coverage(facts)
                text = batch.solve(folder, args, activity)
                if batch.ran_out is not None:
                    text += "\n" + visible(warehouse_said(batch.ran_out))
                if history is not None:
                    history[folder] = activity
                return Reply(text)
            return Reply(batch.keys(listing.tables, args.get("offset", 0)))
    except (ConnectionFailed, PackageInvalid):
        return Reply("Cannot read the project or connection. Run check first.", is_error=True)
    except _Invalid as error:
        return Reply(visible(str(error)), is_error=True)


class _Invalid(Exception):
    pass


@dataclass(frozen=True)
class _Key:
    table: str
    columns: tuple[str, ...]

    def __str__(self) -> str:
        cols = " + ".join(self.columns)
        return f"{self.table}." + (cols if len(self.columns) == 1 else f"({cols})")

    def expressions(self) -> sql.Key:
        return [sql.own_column(c) for c in self.columns]


def _endpoint(text: str) -> _Key:
    table, _, col = text.partition(".")
    col = col.strip()
    if col.startswith("(") and col.endswith(")"):
        col = col[1:-1]
    return _Key(table.strip(), tuple(c.strip() for c in col.split("+")))


def _group(args: dict[str, Any]) -> tuple[dict[str, list[_Key]], list[tuple[_Key, _Key]]]:
    groups = {
        name: list(dict.fromkeys(map(_endpoint, members)))
        for name, members in args.get("entities", {}).items()
    }
    pairs = [
        (_Key(p["from"], tuple(p["from_cols"])), _Key(p["to"], tuple(p["to_cols"])))
        for p in args.get("candidates", [])
    ]
    if any(not name.strip() for name in groups):
        raise _Invalid("Supply a nonblank entity name.")
    if not groups and not pairs:
        raise _Invalid("Supply entities or candidates.")
    for group in [*groups.values(), *pairs]:
        if len({len(item.columns) for item in group}) != 1:
            raise _Invalid("Use the same tuple width and order within each entity or pair.")
    return groups, pairs


@dataclass
class _Batch:
    adapter: WarehouseAdapter
    warehouse: str
    listing: sql.Listing
    deadline: float
    ran_out: WarehouseError | None = None  # DuckDB had no memory for one of the reads

    def left(self) -> float:
        return max(0, self.deadline - time.monotonic())

    def keys(self, tables: tuple[TableListing, ...], offset: int) -> str:
        lines = [
            f"{len(tables)} tables/views. Rows (? unknown), candidate keys/dates by type. * declared key part."
        ]
        if not self.listing.complete:
            lines.append("Incomplete catalog. Narrow the project schema.")
        session = sql._Session(self.adapter, dialect_for_warehouse(self.warehouse), self.left())
        size = 0
        for i, table in enumerate(tables[offset:], offset):
            rows = "?"
            path = self.listing.relations.get(table.name)
            if self.warehouse == "duckdb" and table.kind == "table" and path is not None:
                # DuckDB can count base tables from metadata. Never scan every view.
                with contextlib.suppress(sql._Failed, sql._Stopped):
                    rows = str(sql._count(session, SqlTableRef(path)))
            declared = {c for key in table.declared_keys for c in key}
            types: dict[str, list[str]] = defaultdict(list)
            for col in table.columns:
                kind = scalar_type(col.type)
                if (
                    col.name in declared
                    or sql._key_like(col.name)
                    or col.name.endswith(("Id", "ID", "Key", "Code"))
                    or kind == "datetime"
                ):
                    types[kind or "?"].append(col.name + ("*" if col.name in declared else ""))
            fields = " ".join(f"{kind}={','.join(cols)}" for kind, cols in types.items())
            line = visible(f"{table.name} {rows} {fields}".rstrip())
            size += len(line.encode()) + 1
            if size > 16100 and i > offset:
                lines.append(f"Continue list_tables(keys_only=true, offset={i}).")
                break
            lines.append(line)
        return "\n".join(lines)

    def _short(self, error: WarehouseError | None) -> bool:
        """Whether a read ended because DuckDB ran out of memory, kept for the reply's last line."""
        if error is None or error.kind != "memory_limit_exceeded":
            return False
        self.ran_out = error
        return True

    def solve(self, folder: Path, args: dict[str, Any], activity: Coverage) -> str:
        groups, pairs = _group(args)
        tables = {t.name: t for t in self.listing.tables or ()}
        relations = {name: sql.table_read(t) for name, t in self.listing.relations.items()}
        keys = dict.fromkeys(key for group in [*groups.values(), *pairs] for key in group)
        types = {}
        for key in keys:
            if key.table not in tables:
                raise _Invalid(f"Unknown table {key.table}. Use list_tables.")
            if key.table not in relations:
                raise _Invalid(f"{key.table}: {sql.DOTTED_NAME}.")
            cols = {col.name: col.type for col in tables[key.table].columns}
            if (
                not key.columns
                or len(set(key.columns)) != len(key.columns)
                or not set(key.columns) <= cols.keys()
            ):
                raise _Invalid(f"Check {key}. Use distinct catalog columns in order.")
            types[key] = tuple(_bucket(cols[c]) for c in key.columns)

        def limits() -> dict[str, Any]:
            return dict(
                counts_only=True,
                timeout_s=self.left(),
                full=args.get("full", False),
                max_rows=args.get("max_rows", 1_000_000),
            )

        short: set[_Key] = set()  # the keys DuckDB had no memory to count

        def unread(key: _Key) -> str:
            return "INCOMPLETE (out of memory)" if key in short else "INCOMPLETE"

        @cache
        def profile(
            key: _Key, projection: SqlTableRef | None = None, *, populated: _Key | None = None
        ) -> dict[str, Any] | None:
            result = sql.check_unique(
                self.adapter,
                self.warehouse,
                table=projection or relations[key.table],
                key=key.expressions(),
                require_non_null=populated.expressions() if populated else (),
                **limits(),
            )
            if self._short(result.warehouse_error):
                short.add(populated or key)
            if result.status != "ok" or result.sampled or not result.read.whole:
                return None
            return result.counts

        lines = ["Candidate keys (whole tables only). Review before writing YAML."]

        def incomplete() -> str:
            advice = "" if self.ran_out else " Narrow the batch or review the read limit."
            return "\n".join(map(visible, [*lines, f"INCOMPLETE.{advice}"]))

        unique: set[_Key] = set()
        counts = {}
        for key in keys:
            if not self.left() or len(lines) > 512:
                return incomplete()
            result = profile(key)
            if result is None:
                lines.append(f"{key} {unread(key)}")
                continue
            counts[key] = result
            activity.profiled.add(key.table)
            rows, blank, n = result["rows"], result["blank_keys"], result["distinct_keys"]
            kind = "foreign" if n else "empty"
            if rows and rows == n:
                unique.add(key)
                kind = (
                    "declared primary/unique"
                    if list(key.columns) in tables[key.table].declared_keys
                    else "unique"
                )
            lines.append(
                f"{key} {kind} rows={rows} null={blank} ({blank / max(1, rows):.2%}) distinct={n}"
            )

        # When neither side is unique, test exact duplicate rows only. Never
        # discard a conflicting attribute to manufacture a lookup.
        projections: dict[_Key, SqlTableRef] = {}
        for members in groups.values():
            if (
                len({m.table for m in members}) < 2
                or unique.intersection(members)
                or not counts.keys() >= set(members)
                or len({types[m] for m in members}) != 1
                or None in types[members[0]]
            ):
                continue
            for key in members:
                raw = counts[key]
                if not self.left():
                    return incomplete()
                if key in projections or raw["blank_keys"] or not raw["repeated_keys"]:
                    continue
                # A speculative full-width DISTINCT can dwarf the requested key scan.
                # Spend at most the normal single-column read budget on this shortcut.
                if raw["rows"] * len(tables[key.table].columns) > args.get("max_rows", 1_000_000):
                    lines.append(
                        f"{key} repeated. Wide projection untested. If a lookup is intended, review distinct: attributes and verify key_unique."
                    )
                    continue
                ref = sql.table_read(
                    relations[key.table].name, tuple(c.name for c in tables[key.table].columns)
                )
                projected = profile(key, ref)
                if (
                    projected
                    and projected["rows"] == projected["distinct_keys"] == raw["distinct_keys"]
                ):
                    projections[key] = ref
                    lines.append(
                        f"{key} lookup candidate: distinct: list all columns ({projected['rows']} unique rows). Preserve raw facts. Verify key_unique after writing."
                    )

        inferred = (
            (a, b, projections.get(b))
            for members in groups.values()
            for b in members
            if b in unique or (b in projections and not unique.intersection(members))
            for a in members
            if a != b
        )
        seen: set[tuple[_Key, _Key, SqlTableRef | None]] = set()
        connected = set()
        verified = set()
        lines.append("Coverage [null,one,multiple,orphan] reverse=reached/target keys")
        for a, b, projection in chain(((a, b, None) for a, b in pairs), inferred):
            if not self.left() or len(seen) >= 512:
                return incomplete()
            if (a, b, projection) in seen:
                continue
            seen.add((a, b, projection))
            label = f"{a} -> {b}" + (" [distinct lookup only]" if projection else "")
            if a not in counts or b not in counts or None in types[a] or types[a] != types[b]:
                why = "out of memory" if short & {a, b} else "check types and row limit"
                lines.append(f"{label} INCOMPLETE ({why})")
                continue
            link = sql.check_link(
                self.adapter,
                self.warehouse,
                table=relations[a.table],
                lookup=sql.MemberLookup(
                    projection or relations[b.table], a.expressions(), b.expressions()
                ),
                **limits(),
            )
            if link.status != "ok" or not link.read.whole:
                why = " (out of memory)" if self._short(link.warehouse_error) else ""
                lines.append(f"{label} INCOMPLETE{why}")
                continue
            null, one, many, zero, reached = (
                link.counts[k] or 0
                for k in (
                    "null_source",
                    "one_match",
                    "multiple_matches",
                    "zero_matches",
                    "targets_reached",
                )
            )
            n = counts[b]["distinct_keys"]
            if a.table != b.table:
                activity.compared.update((a.table, b.table))
            if many or (not projection and counts[b]["repeated_keys"]):
                flag = "FANOUT_RISK"
            elif not projection and b not in unique:
                flag = "INCOMPLETE"
            elif not one:
                flag = "NO_MATCH"
            else:
                if not projection:
                    verified.add((a, b))
                    if a.table != b.table:
                        connected.update([a.table, b.table])
                flag = "PARTIAL_UPSTREAM_OK" if reached < n else "COMPLETE"
                if null or zero:
                    flag = "ORPHANS" if zero else "NULL_SOURCE"
            lines.append(f"{label} [{null},{one},{many},{zero}] reverse={reached}/{n} {flag}")

        carriers: dict[str, list[tuple[str, _Key]]] = defaultdict(list)
        for name, members in groups.items():
            for key in members:
                if key in unique or any((key, b) in verified for b in members):
                    carriers[key.table].append((name, key))
        proposed = set()
        for table, ends in carriers.items():
            for (left, a), (right, b) in combinations(ends, 2):
                if left == right or a == b:
                    continue
                if not self.left() or len(lines) > 1280:
                    return incomplete()
                # Orphans still describe the physical association. Both marginals must
                # count exactly the rows on which the complete pair exists.
                joint = _Key(table, tuple(dict.fromkeys(a.columns + b.columns)))
                pair = profile(joint)
                label = f"{table} {left} / {right} ({a}, {b})"
                if not pair:
                    lines.append(f"{label} {unread(joint)}")
                    continue
                n, nulls = pair["distinct_keys"], pair["blank_keys"]
                rows = pair["rows"] - nulls
                if not rows:
                    lines.append(f"{label} NO_PAIRS null_rows={nulls}")
                    continue
                lhs, rhs = (profile(k, populated=joint) if nulls else counts[k] for k in (a, b))
                if not lhs or not rhs or lhs["rows"] != rows or rhs["rows"] != rows:
                    lines.append(f"{label} {unread(joint)}")
                    continue
                x, y = lhs["distinct_keys"], rhs["distinct_keys"]
                kind = "1:1" if n == x == y else "N:1" if n == x else "1:N" if n == y else "M:N"
                lines.append(
                    f"{label} distinct_pair_cardinality={kind} pairs={n}/{rows} null_rows={nulls}"
                )
                if a in unique:
                    proposed.add((left, right, table))
                if b in unique:
                    proposed.add((right, left, table))
        lines.extend(_routes(folder, proposed))
        if not self.listing.complete or len(counts) < len(keys):
            return incomplete()
        known = {k.table for k in unique} | {a.table for a, _ in verified}
        unseen = tables.keys() - activity.profiled
        unpaired = tables.keys() & activity.profiled - activity.compared
        lines.append(
            f"This batch only: {len(tables.keys() - connected)} isolated, {len(tables.keys() - known)} entityless candidates. Run check for actual YAML gaps."
        )
        lines.append(
            f"Session history: {len(tables.keys() & activity.compared)}/{len(tables)} tables compared. Review remaining plausible groups with solve_links."
        )
        for missing, tag in [(unseen, "Unprofiled"), (unpaired, "Profiled only")]:
            if missing:
                lines.append(f"{tag} ({len(missing)}): " + ", ".join(sorted(missing)))
        # Only name possible follow-up hypotheses. No SQL or new link claims.
        shared: dict[tuple[str, str], list[str]] = defaultdict(list)
        for t in tables.values():
            for col in t.columns:
                if col.name.lower() != "id" and (family := _bucket(col.type)):
                    shared[col.name, family].append(t.name)
        hints = []
        for (column, _), holders in sorted(
            shared.items(),
            key=lambda item: (
                not unseen.intersection(item[1]),
                not sql._key_like(item[0][0]),
                item[0],
            ),
        ):
            if len(holders) > 1 and (
                unseen.intersection(holders)
                or (sql._key_like(column) and any(t not in connected for t in holders))
            ):
                hints.append(f"{column} in {', '.join(holders)}")
        if hints:
            return (
                "\n".join(map(visible, lines))
                + "\n"
                + bounded(
                    "Shared key names (unverified).",
                    "Check ",
                    [visible(h) for h in hints],
                    "Test plausible groups with solve_links.",
                    1400,
                )
            )
        return "\n".join(map(visible, lines))


def _routes(folder: Path, proposed: set[tuple[str, str, str]]) -> list[str]:
    """Flag alternate directed paths without electing one or walking a bridge as a parent."""
    try:
        loaded = load_package(folder)._loaded
    except PackageInvalid:
        loaded = None
    arcs = set()
    if loaded:
        for link in loaded.graph.links:
            if link.arrow == "->":
                table = loaded.models[link.model].table
                arcs.add((link.source, link.target, table))
                if link.cardinality == "one_to_one":
                    arcs.add((link.target, link.source, table))
    graph: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for a, b, table in arcs | proposed:
        graph[a].append((b, table))
    lines = (
        []
        if loaded is not None
        else ["route_impact checked against candidates only (package unavailable)."]
    )
    for a, b, table in sorted(proposed):
        seen = {a}
        todo = [a]
        while todo:
            current = todo.pop()
            for target, via in graph[current]:
                if target not in seen and (current, target, via) != (a, b, table):
                    todo.append(target)
                    seen.add(target)
        if b in seen:
            lines.append(f"route_impact: competing {a} -> {b} via {table}")
    return lines


def gap_reply(folder: Path, names: list[str], activity: Coverage | None) -> str:
    """Prioritize physical tables without comparisons. Never discard a package gap."""
    if activity:
        try:
            package = load_package(folder)
            if sql.package_facts(package) == activity.facts:
                untested = {
                    package._loaded.models[n].table for n in names if n in package._loaded.models
                }
                untested -= activity.compared
                if untested:
                    return bounded(
                        f"{len(names)} isolated or entityless models. {len(untested)} source tables without a session comparison.",
                        "Inspect first: ",
                        sorted(untested),
                        "Use list_tables(table=...) then solve_links on plausible groups before smoke tests. Leave unrelated tables separate.",
                        640,
                    )
        except PackageInvalid:
            pass
    return bounded(
        "Review these models with solve_links before adding keys.",
        "Isolated or entityless: ",
        names,
        "Keep unrelated tables separate.",
        640,
    )


def scoped_links(
    folder: Path, report: CheckReport, seconds: float, args: dict[str, Any]
) -> CheckReport:
    """Keep default discovery separate from the checks that decide validity."""
    reach = report.static.reachability
    if not report.live.ran or not reach or report.summary.failed or report.summary.stopped:
        return report
    scope = sorted(set(reach.isolated_models + reach.entityless_models))
    if not scope:
        return report
    try:
        package = load_package(folder)
        if report.revision != package.revision:
            return report
        zone = package._loaded.timezone
        with opened_connection(package, None, time_zone=zone) as adapter:
            if adapter is None:
                return report
            found = suggest_links(
                package._loaded,
                adapter,
                scope,
                8,
                timeout_s=min(3.0, seconds),
                max_rows=args.get("max_rows", 1_000_000),
                full=args.get("full", False),
            )
    except (ConnectionFailed, PackageInvalid):
        return report
    live = report.live.model_copy(update={"suggestions": found})
    return report.model_copy(update={"live": live})
