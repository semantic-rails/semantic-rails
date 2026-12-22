"""`catalog(package, tables_read=True)`: each entry's own `tables_read`.

Rules held, over every example and case package:

- An entry's `tables_read` is what a dry run that names it alone reports; for a measure or a
  metric that has to be told its clock, what the dry runs by every one of its clocks report. It is
  None exactly where no such dry run is answered.
- No column of it is one the package's own lineage, walked with no call, does not hold.
- Under a caller's view it is what the caller's own dry run reports, so nothing the reply would
  withhold is in it.
- Asked for or not, the rest of the catalog is the same, and it is in no entry unless asked for.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from semantic_rails import CallerView, Package, catalog, load_package, query
from semantic_rails.contracts.producer import package_lineage

ROOT = Path(__file__).resolve().parents[3]
FOLDERS = sorted(
    file.parent for at in ("examples", "tests/cases") for file in (ROOT / at).rglob("package.yml")
)
PIGEON = ROOT / "examples" / "pigeon"


def _dry(package: Package, call: dict, view: CallerView | None = None) -> dict | None:
    return query(package, call, caller_view=view, dry_run=True).tables_read


def _by_dry_runs(package: Package, entry, view: CallerView | None = None) -> dict | None:
    if entry.kind not in ("measure", "metric"):
        return _dry(package, {"by": [entry.name]}, view)
    asked = {"metrics": [entry.name]}
    alone = _dry(package, asked, view)
    if alone is not None:
        return alone
    dated = [_dry(package, {**asked, "time": {"clock": clock}}, view) for clock in entry.clocks]
    if not dated or None in dated:
        return None
    columns = set.intersection(*({(t, c) for t in d for c in d[t]} for d in dated))
    tables = set.intersection(*(set(d) for d in dated))
    return {t: sorted(c for at, c in columns if at == t) for t in sorted(tables)}


@pytest.mark.parametrize("folder", FOLDERS, ids=lambda folder: folder.name)
def test_every_entry_reads_what_its_own_dry_run_reads(folder):
    package = load_package(folder)
    whole = package_lineage(package._loaded)
    entries = catalog(package, tables_read=True).entries
    assert entries
    for entry in entries:
        if entry.kind == "clock":
            assert entry.tables_read, entry.name
        else:
            assert entry.tables_read == _by_dry_runs(package, entry), (entry.kind, entry.name)
        for table, columns in (entry.tables_read or {}).items():
            assert whole[table] >= set(columns), (entry.kind, entry.name)


def test_a_measure_of_several_clocks_reads_what_every_clock_reads():
    package = load_package(ROOT / "tests" / "cases" / "packages" / "fx_clocks")
    entries = {(e.kind, e.name): e for e in catalog(package, tables_read=True).entries}
    orders = entries["measure", "orders"]
    assert len(orders.clocks) > 1
    assert _dry(package, {"metrics": ["orders"]}) is None  # it has to be told its clock
    assert orders.tables_read is not None and set(orders.tables_read) == {"fx.orders"}
    assert not set(orders.clocks) & set(orders.tables_read["fx.orders"])
    assert entries["clock", "ordered_at"].tables_read == {"fx.orders": ["ordered_at"]}


def test_it_is_in_no_entry_unless_asked_for_and_changes_nothing_else():
    package = load_package(PIGEON)
    plain = catalog(package)
    asked = catalog(package, tables_read=True)
    assert "tables_read" not in plain.model_dump_json()
    assert all(entry.tables_read is None for entry in plain.entries)
    dumped = asked.model_dump(mode="json", by_alias=True)
    for entry in dumped["entries"]:
        entry.pop("tables_read", None)
    assert dumped == plain.model_dump(mode="json", by_alias=True)


def test_it_follows_the_other_arguments():
    package = load_package(PIGEON)
    (entry,) = catalog(package, name="account.plan", tables_read=True).entries
    assert entry.tables_read == {"pigeon.accounts": ["account_id", "plan"]}
    with pytest.raises(TypeError):
        catalog(package, tables_read="yes")  # type: ignore[arg-type]


@pytest.mark.parametrize("hidden", ["account", "sent_at", "sms_cost", "user.country", "billing"])
def test_under_a_view_it_is_what_the_callers_own_dry_run_reports(hidden):
    package = load_package(PIGEON)
    view = CallerView(hidden_names=frozenset({hidden}))
    entries = catalog(package, caller_view=view, tables_read=True).entries
    assert hidden not in {entry.name for entry in entries}
    for entry in entries:
        if entry.kind != "clock":
            assert entry.tables_read == _by_dry_runs(package, entry, view), entry.name


def test_a_caller_who_may_not_see_sql_is_given_none():
    package = load_package(PIGEON)
    entries = catalog(package, caller_view=CallerView(sees_sql=False), tables_read=True).entries
    assert entries and all(entry.tables_read is None for entry in entries)
