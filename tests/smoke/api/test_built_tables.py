"""The public API, on tables built in a copy of Pigeon's DuckDB file (the smoke tests: it writes a
DuckDB file and package folders, and runs DuckDB).

Rules held:
- "A lookup that reads two tables at one step (an entity's member table for one attribute and a
  dated side table for another) reports a key the member table lacks as `no_member`, and a key the
  dated table has no row for at that moment, or no row at all, as `no_version`. So one measure, step
  and case is one entry." The SMS table gains one row for an account no `accounts` row holds (it has
  a row in the dated table), and one account that sends SMS inside the window has no row in the
  dated table; grouped by `account.region` and `account.tier`, `sms_sent` gets one `no_member` entry
  and one `no_version` entry, at one step, each with rows, and no (measure, step, case) twice.
- "So `time.measures[]` gives `window_applied` true for the base measure and false for the converted
  one, and gives `data_through` for both". A conversion of sign-ups to purchases per user, run on
  rows built for it.
- "Above `max_rows`, `snapshot_gaps` and `valid_overlaps` are `not_measured` with reason `sampled`".
  The dated table of the first package has 600 rows; `max_rows=10`. (`snapshot_gaps` is
  `smoke/api/test_package_faults_and_bounds.py`'s.)

No expected number is set: the tests read which cases are there, never how many rows each counts."""

from __future__ import annotations

import importlib.util
import pathlib
import shutil

import pytest

from semantic_rails import check_package, load_package, query

pytestmark = pytest.mark.smoke

DATA = pathlib.Path(__file__).resolve().parents[1] / "_data"
PIGEON_DB = DATA / "pigeon.duckdb"
PIGEON = DATA / "pigeon"
NO_MEMBER = 999_999  # an account no `accounts` row holds
TIME = {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"}

TIERS_MODEL = (
    "table: account_tiers\nkeys:\n  account_id: unique account\nvalid: [valid_from, valid_to]\n"
    "dimensions: [tier]\n"
)
CONVERSION_MODELS = {
    "models/signups.yml": (
        "table: signups\nkeys:\n  signup_id: primary signup\n  user_id: foreign user\n"
        "clocks: [signed_up_at]\nmeasures:\n  signups: count()\n"
    ),
    "models/purchases.yml": (
        "table: purchases\nkeys:\n  purchase_id: primary purchase\n  user_id: foreign user\n"
        "clocks: [purchased_at]\ndimensions: [source]\nmeasures:\n  purchases: count()\n"
    ),
    "metrics/conversion.yml": "purchase_rate: conversion(signups, purchases per user, within 7 days)\n",
}


def _needs_duckdb():
    if importlib.util.find_spec("duckdb") is None:
        pytest.fail("the smoke tests need duckdb")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A copy of Pigeon's DuckDB file, named so its catalog is not `pigeon` (the schema's name), with four
    changes, and two packages on it: `tiers` (Pigeon and a dated side table of account) and `conversions`
    (Pigeon, sign-ups and purchases). Returns (the folder, the account that sends SMS and has no dated row)."""
    _needs_duckdb()
    import duckdb

    root = tmp_path_factory.mktemp("built_tables")
    db = root / "built.duckdb"
    shutil.copyfile(PIGEON_DB, db)
    con = duckdb.connect(str(db))
    # The rows counted are the rows the measure counts, so the account left out of the dated table
    # must send SMS inside the window (an account whose SMS all fall before it gives a no_version
    # entry of 0 rows). The first account of the account list with an SMS well inside January to
    # March 2026, whichever way the window's end is read.
    no_version = con.execute(
        "select min(s.account_id) from pigeon.sms_sends as s "
        "join pigeon.accounts as a on a.account_id = s.account_id "
        "where s.sent_at >= timestamp '2026-01-02' "
        "and s.sent_at < timestamp '2026-02-27'"
    ).fetchone()[0]
    assert no_version is not None
    con.execute(
        "create table pigeon.account_tiers as "
        "select account_id, case when account_id % 2 = 0 then 'gold' else 'blue' end as tier, "
        "date '2020-01-01' as valid_from, cast(null as date) as valid_to "
        f"from pigeon.accounts where account_id <> {no_version}"
    )
    con.execute(
        f"insert into pigeon.account_tiers values ({NO_MEMBER}, 'blue', date '2020-01-01', null)"
    )
    con.execute(
        "insert into pigeon.sms_sends select * replace "
        f"({NO_MEMBER} as account_id, timestamp '2026-02-15 12:00:00' as sent_at) "
        "from pigeon.sms_sends limit 1"
    )
    con.execute(
        "create table pigeon.signups as select user_id as signup_id, user_id, "
        "timestamp '2026-01-05 09:00:00' + (user_id % 80) * interval 1 day as signed_up_at "
        "from pigeon.users"
    )
    con.execute(
        "create table pigeon.purchases as select user_id as purchase_id, user_id, "
        "signed_up_at + interval 2 day as purchased_at, 'web' as source "
        "from pigeon.signups where user_id % 3 = 0"
    )
    con.close()
    for name in ("tiers", "conversions"):
        package = root / name
        shutil.copytree(PIGEON, package)
        yml = package / "package.yml"
        yml.write_text(
            yml.read_text(encoding="utf-8").rstrip("\n") + f"\nconnection:\n  path: {db}\n",
            encoding="utf-8",
        )
    (root / "tiers" / "models" / "account_tiers.yml").write_text(TIERS_MODEL, encoding="utf-8")
    graph = root / "conversions" / "graph.yml"
    graph.write_text(
        graph.read_text(encoding="utf-8").replace(
            "entities: [account, user, campaign]",
            "entities: [account, user, campaign, signup, purchase]",
            1,
        ),
        encoding="utf-8",
    )
    for path, text in CONVERSION_MODELS.items():
        (root / "conversions" / path).write_text(text, encoding="utf-8")
    return root, no_version


# ----------------------------------------------------------------
def test_one_step_reading_two_tables_gives_one_no_member_and_one_no_version_entry(built):
    root, _ = built
    package = load_package(root / "tiers")
    result = query(
        package, {"metrics": ["sms_sent"], "by": ["account.region", "account.tier"], "time": TIME}
    )
    assert result.verdict == "defined", (result.verdict, result.reason, result.warehouse_error)
    entries = [(u.measure, u.step, u.case) for u in result.unmatched or []]
    assert len(entries) == len(set(entries)), entries  # one measure, step and case: one entry
    cases = {
        u.case: u
        for u in result.unmatched
        if u.measure == "sms_sent" and u.case in ("no_member", "no_version")
    }
    assert set(cases) == {"no_member", "no_version"}, entries
    assert cases["no_member"].step == cases["no_version"].step  # "at one step"
    assert all((u.rows or 0) > 0 for u in cases.values()), [
        u.model_dump(mode="json") for u in cases.values()
    ]


# ----------------------------------------------------------------
def test_a_conversion_gives_data_through_for_both_measures_and_the_window_to_the_base_only(built):
    root, _ = built
    package = load_package(root / "conversions")
    result = query(package, {"metrics": ["purchase_rate"], "time": TIME})
    assert result.verdict == "defined", (result.verdict, result.reason, result.warehouse_error)
    measures = {m.measure: m for m in result.time.measures}
    assert {"signups", "purchases"} <= set(measures), list(measures)
    assert (measures["signups"].window_applied, measures["purchases"].window_applied) == (
        True,
        False,
    )
    assert measures["signups"].data_through is not None
    assert measures["purchases"].data_through is not None


# ----------------------------------------------------------------
def test_above_max_rows_valid_overlaps_is_not_measured_with_reason_sampled(built):
    root, _ = built
    package = load_package(root / "tiers")
    items = [
        i for i in check_package(package, max_rows=2).live.items if i.check == "valid_overlaps"
    ]
    assert items
    assert [(i.status, i.reason) for i in items] == [("not_measured", "sampled")] * len(items)


def test_with_full_valid_overlaps_is_measured(built):
    root, _ = built
    package = load_package(root / "tiers")
    items = [
        i
        for i in check_package(package, max_rows=2, full=True).live.items
        if i.check == "valid_overlaps"
    ]
    assert items
    assert all(i.status in ("ok", "warn", "fail") for i in items), [
        (i.status, i.reason) for i in items
    ]


# ----------------------------------------------------------------
CLOCK_TYPES = {
    "integer": "cast(balance_date - date '2025-07-01' as integer)",
    "text": "cast(balance_date as varchar)",
}


@pytest.fixture(scope="module")
def undated_snapshots(tmp_path_factory):
    """A copy of Pigeon's DuckDB file with two snapshot tables of account, each dated by a clock `day_key` that
    is no date: a whole number, and text. Returns {clock type: the package folder}."""
    _needs_duckdb()
    import duckdb

    root = tmp_path_factory.mktemp("undated_snapshots")
    db = root / "built.duckdb"
    shutil.copyfile(PIGEON_DB, db)
    con = duckdb.connect(str(db))
    for kind, clock in CLOCK_TYPES.items():
        con.execute(
            f"create table pigeon.balances_by_{kind} as select account_id, {clock} as day_key, "
            "balance_usd from pigeon.credit_balances_daily"
        )
    con.close()
    packages = {}
    for kind in CLOCK_TYPES:
        package = root / kind
        shutil.copytree(PIGEON, package)
        yml = package / "package.yml"
        yml.write_text(
            yml.read_text(encoding="utf-8").rstrip("\n") + f"\nconnection:\n  path: {db}\n",
            encoding="utf-8",
        )
        (package / "models" / f"balances_by_{kind}.yml").write_text(
            f"table: balances_by_{kind}\nkeys:\n  account_id: foreign account\nclocks: [day_key]\n"
            "snapshot: {of: account, every: day_key}\nmeasures:\n  balance_by_day_key: last(balance_usd) as usd\n",
            encoding="utf-8",
        )
        packages[kind] = package
    return packages


def _items_of(report, check: str, kind: str) -> list:
    return [
        i
        for i in report.live.items
        if i.check == check and i.subject.file == f"models/balances_by_{kind}.yml"
    ]


@pytest.mark.parametrize("kind", list(CLOCK_TYPES))
def test_snapshot_gaps_on_a_clock_that_is_no_date_is_not_measured_clock_not_a_date_and_sends_nothing(
    undated_snapshots, kind
):
    report = check_package(load_package(undated_snapshots[kind]), full=True)
    items = _items_of(report, "snapshot_gaps", kind)
    assert items, [(i.check, i.subject.file) for i in report.live.items]
    for item in items:
        assert (item.status, item.reason) == ("not_measured", "clock_not_a_date"), (
            item.status,
            item.reason,
        )
        assert item.read.statements == 0 and not item.sql
        assert "day_key" in item.message  # "its message names the clock"


@pytest.mark.parametrize("kind", list(CLOCK_TYPES))
def test_snapshot_grain_runs_on_a_clock_of_any_type(undated_snapshots, kind):
    report = check_package(load_package(undated_snapshots[kind]), full=True)
    items = _items_of(report, "snapshot_grain", kind)
    assert items
    assert all(i.status in ("ok", "warn", "fail") for i in items), [
        (i.status, i.reason) for i in items
    ]
