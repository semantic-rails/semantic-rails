"""Runs a conversion, reconciles it with the independent inventory and writes the files."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from .build import Builder, package_files
from .files import write_all
from .inventory import Inventory
from .reading import ASSUMED, EXACT, UNSUPPORTED, Manifest, ManifestError
from .requests import RequestConverter
from .sqlexpr import Untranslatable

STATUSES = (EXACT, ASSUMED, UNSUPPORTED)

NAME_RULE = (
    "A name keeps its MetricFlow spelling, in lower case. The engine gives each name one meaning across metrics, entities, "
    "dimensions and clocks, and reserves the words of its grammar. On a clash the metric keeps the name, then the entity, then "
    "the dimension; the other gets its kind as an ending (`_metric`, `_entity`, `_dim`, `_measure`), and a number if that is taken. "
    "A dimension listed by two tables of one entity gets the later table's name as an ending. A time dimension `d` becomes a "
    "clock `d` where a measure is dated by it, and `d__day` to `d__year` as dimensions."
)

GENERAL = [
    "Joins: both tools keep a row whose lookup finds nothing, with a blank group. A filter that such a row could pass in MetricFlow is left out of the package.",
    "Blanks: a sum or a count over no rows is blank in MetricFlow, so it is `empty: blank` here, and `empty: zero` where the metric says fill_nulls_with: 0.",
    "SQL tests are three-valued and the engine's are not: `!=`, NOT IN and NOT are written with `is not null` beside them.",
    "A row with no date is left out of every answer by period; MetricFlow shows it under a blank period.",
    "Weeks start on Monday and days are cut in UTC (`timezone: UTC`). MetricFlow cuts them in the time zone of its database session: over a column with a time zone the two agree only if that session runs in UTC. If yours does not, set the package's `timezone:` to it.",
]


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> Any:
        return super().increase_indent(flow, False)


def dump(data: Any) -> str:
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1_000_000)


class Conversion:
    def __init__(
        self,
        manifest: dict[str, Any],
        dbt: dict[str, Any] | None = None,
        name: str = "converted",
        warehouse: str = "duckdb",
    ) -> None:
        self.manifest = Manifest(manifest)
        self.builder = Builder(self.manifest, dbt, warehouse)
        self.files = package_files(self.builder, name)
        self.saved = self._saved()
        self.manifest.ledger.settle()
        self.reconcile(Inventory(manifest).found)
        entries = self.manifest.ledger.entries.values()
        self.counts = Counter(e.status for e in entries)

    def reconcile(self, counted: Counter[str]) -> None:
        """Every construct the inventory counts has exactly one entry, and no entry is made up."""
        written = Counter(self.manifest.ledger.entries.keys())
        if counted != written:
            missing = sorted((counted - written).elements())
            extra = sorted((written - counted).elements())
            raise ManifestError(
                f"the report does not account for the input: {sum(counted.values())} constructs counted, "
                f"{sum(written.values())} reported; not reported: {missing[:20]}; reported and not counted: {extra[:20]}"
            )

    def _saved(self) -> dict[str, Any]:
        ledger = self.manifest.ledger
        converter = RequestConverter(self.builder)
        calls: dict[str, Any] = {}
        for query in self.manifest.saved:
            request = {
                "metrics": query.metrics,
                "group_by": query.group_by,
                "order_by": [_order(o) for o in query.order_by],
                "limit": query.limit,
                "where": [f.text for f in query.filters],
            }
            try:
                found = converter.convert(request)
            except Untranslatable as error:
                calls[query.name] = {"not_expressible": str(error)}
                ledger.set(query.path, UNSUPPORTED, str(error), action="write the call by hand")
                continue
            calls[query.name] = {
                "call": found["call"],
                "columns": {v: k for k, v in found["columns"].items()},
            }
            if query.description:
                calls[query.name]["note"] = " ".join(query.description.split())
            if found["checks"]:
                calls[query.name]["check"] = found["checks"]
            ledger.set(
                query.path,
                ASSUMED if found["notes"] else EXACT,
                "; ".join(found["notes"]),
                target="saved_queries.yml",
            )
        return calls

    # ------------------------------------------------------------------------ the report
    def data(self) -> dict[str, Any]:
        builder = self.builder
        entries: list[dict[str, Any]] = [
            {
                k: v
                for k, v in (
                    ("path", e.path),
                    ("kind", e.kind),
                    ("status", e.status),
                    ("target", e.target),
                    ("notes", e.notes),
                    ("action", e.action),
                    ("source", e.source),
                )
                if v
            }
            for _, e in sorted(self.manifest.ledger.entries.items())
        ]
        kinds: dict[str, dict[str, int]] = {}
        for entry in entries:
            counted = kinds.setdefault(entry["kind"], dict.fromkeys(STATUSES, 0))
            counted[entry["status"]] += 1
        metrics = {}
        for name in sorted(builder.metrics):
            read = self.manifest.ledger.entries[builder.metrics[name].path]
            row: dict[str, Any] = {"status": read.status}
            if name in builder.results:
                result = builder.results[name]
                row |= {
                    "name": result.name,
                    "formula": result.formula,
                    "notes": read.notes,
                    "behaviour": result.behaviour,
                }
            else:
                row |= {"reason": builder.failed[name], "action": read.action}
            metrics[name] = row
        return {
            "counts": {"total": len(entries), **{s: self.counts[s] for s in STATUSES}},
            "kinds": dict(sorted(kinds.items())),
            "name_rule": NAME_RULE,
            "renamed": sorted(builder.renames, key=lambda r: (r["kind"], r["where"], r["from"])),
            "general": GENERAL,
            "metrics": metrics,
            "constructs": entries,
        }

    def markdown(self) -> str:
        data = self.data()
        counts = data["counts"]
        lines = [
            "# Conversion report",
            "",
            f"{counts['total']} constructs in the MetricFlow manifest: {counts[EXACT]} exact, {counts[ASSUMED]} translated with a stated "
            f"assumption, {counts[UNSUPPORTED]} unsupported. A second, independent count of the manifest gives the same list.",
            "",
            "| Construct | Exact | Assumed | Unsupported |",
            "|---|---:|---:|---:|",
            *(
                f"| {kind} | {row[EXACT]} | {row[ASSUMED]} | {row[UNSUPPORTED]} |"
                for kind, row in data["kinds"].items()
            ),
            "",
            "## Metrics",
            "",
        ]
        for status, title in (
            (UNSUPPORTED, "Left out"),
            (ASSUMED, "Translated with an assumption"),
            (EXACT, "Exact"),
        ):
            chosen = {n: r for n, r in data["metrics"].items() if r["status"] == status}
            if not chosen:
                continue
            lines += [f"### {title} ({len(chosen)})", ""]
            for name, row in chosen.items():
                if status == UNSUPPORTED:
                    lines += [
                        f"- `{name}`: {_md(row['reason'])}.",
                        f"  - To do: {_md(row['action'])}.",
                    ]
                    continue
                shown = f"`{name}`" + (f" as `{row['name']}`" if row["name"] != name else "")
                lines.append(f"- {shown}: `{_code(row['formula'])}`")
                lines += [
                    f"  - Assumes: {_md(n)}." if status == ASSUMED else f"  - {_md(n)}."
                    for n in row["notes"]
                ]
                lines += [f"  - Behaviour: {_md(n)}." for n in row["behaviour"]]
            lines.append("")
        lines += [
            "## True of every metric",
            "",
            *(f"- {_md(text)}" for text in data["general"]),
            "",
        ]
        lines += ["## Names", "", data["name_rule"], ""]
        if data["renamed"]:
            lines += ["| Kind | Model | MetricFlow | Package | Why |", "|---|---|---|---|---|"]
            lines += [
                f"| {r['kind']} | {r['where']} | `{r['from']}` | `{r['to']}` | {_md(r['why'])} |"
                for r in data["renamed"]
            ]
        else:
            lines.append("No name changed.")
        others = [
            e
            for e in data["constructs"]
            if e["status"] != EXACT
            and not (e["path"].startswith("metric:") and "/" not in e["path"])
        ]
        documents = [e for e in others if e["kind"] in ("documentation", "metadata")]
        others = [e for e in others if e not in documents]
        for status, title in (
            (UNSUPPORTED, "Other constructs left out"),
            (ASSUMED, "Other constructs with an assumption"),
        ):
            chosen_entries = [e for e in others if e["status"] == status]
            if chosen_entries:
                lines += ["", f"## {title}", ""]
                for entry in chosen_entries:
                    lines.append(
                        f"- `{_code(entry['path'])}`: {_md('; '.join(entry.get('notes', [])))}."
                    )
                    if entry.get("action"):
                        lines.append(f"  - To do: {_md(entry['action'])}.")
        if documents:
            lines += [
                "",
                "## Labels, descriptions and metadata not carried over",
                "",
                "No number depends on them.",
                "",
            ]
            reasons = Counter(e["notes"][0] if e.get("notes") else "" for e in documents)
            lines += [
                f"- {count} times: {_md(reason)}." for reason, count in sorted(reasons.items())
            ]
        return "\n".join(lines).rstrip() + "\n"

    def write(self, out: Path, more: dict[str, str] | None = None) -> None:
        """Writes the package, the report, the saved queries and `more`, all or nothing: `files.write_all`
        refuses a folder that holds anything the converter did not write."""
        files = {f"package/{path}": dump(content) for path, content in self.files.items()}
        files["report.md"] = self.markdown()
        files["report.json"] = json.dumps(self.data(), indent=1, ensure_ascii=False) + "\n"
        files["saved_queries.yml"] = dump(self.saved)
        write_all(out, files | (more or {}))


def _order(item: str) -> str:
    """`-metric`, `metric`, or the call form with .descending(True)."""
    if ".descending(" in item:
        head, _, tail = item.partition(".descending(")
        return ("-" if tail.strip().lower().startswith("true") else "") + _plain(head)
    return ("-" if item.startswith("-") else "") + _plain(item.lstrip("-"))


def _plain(item: str) -> str:
    if "(" not in item:
        return item
    import ast

    tree = ast.parse(item, mode="eval").body
    if not isinstance(tree, ast.Call) or not isinstance(tree.func, ast.Name) or tree.keywords:
        raise Untranslatable(f"the order {item}")
    return "__".join(str(ast.literal_eval(a)).lower() for a in tree.args)


def _md(text: str) -> str:
    return text.replace("|", "\\|").replace("<", "&lt;").rstrip(".")


def _code(text: str) -> str:
    return text.replace("`", "'")
