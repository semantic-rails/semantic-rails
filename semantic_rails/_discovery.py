"""Source-column matches for visible entries only. No warehouse reads."""

from __future__ import annotations

from semantic_rails._catalog import Entry, Suppliers
from semantic_rails._hidden import hidden_columns, hidden_names, line_hidden
from semantic_rails.caller_view import CallerView
from semantic_rails.contracts._walk import _measure_columns, _real_columns
from semantic_rails.package_model import LoadedPackage


def inspect_entries(
    package: LoadedPackage,
    view: CallerView | None,
    suppliers: Suppliers,
    entries: list[Entry],
    name: str | None,
    search: str | None,
) -> list[Entry]:
    word = (search or "").casefold()
    hidden = hidden_names(package, view)
    withheld = hidden_columns(package, hidden) if hidden else {}
    for model in package.models.values():
        table = model.table.split(".")[-1]
        if table in withheld:
            for column in tuple(withheld[table]):
                withheld[table].update(_real_columns(model, column))

    def sources(entry: Entry) -> set[str]:
        if entry.cannot_reach or (view and not view.sees_sql):
            return set()
        if entry.kind == "measure":
            measure = package.measures[entry.name]
            if line_hidden(package, measure.name, hidden):
                return set()
            models = {measure.model}
            columns = _measure_columns(package, package.models[measure.model], measure.tree)
        elif entry.kind in ("dimension", "clock", "attribute") or "." in entry.name:
            models = suppliers.get((entry.kind, entry.name), set())
            columns = {entry.name.split(".")[-1]}
        else:
            return set()
        result = set(columns)
        for key in models:
            owner = package.models[key]
            for column in columns:
                result.update(_real_columns(owner, column))
        for key in models:
            if result.intersection(withheld.get(package.models[key].table.split(".")[-1], ())):
                return set()
        return set() if result.intersection(hidden) else result

    found = []
    for entry in entries:
        hits = sorted(c for c in sources(entry) if word in c.casefold())
        if (
            not hits
            and word not in entry.name.casefold()
            and word not in (entry.description or "").casefold()
        ):
            continue
        details = []
        if hits and hits != [entry.name.split(".")[-1]]:
            details.append("from " + ", ".join(hits[:5]))
        if name and entry.kind == "measure" and not entry.cannot_reach:
            measure = package.measures[name]
            if (view is None or view.sees_sql) and not hidden:
                details.append(measure.text)
        found.append(entry.model_copy(update={"details": details}) if details else entry)
    return found
