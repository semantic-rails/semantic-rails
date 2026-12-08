"""The public API: calls made at once from several threads, each under its own caller's view (the smoke
tests: it builds a small DuckDB file, starts threads, and runs DuckDB).

Rules held:
- "The eight public functions may be called from several threads of one process at once ... and each
  call's result is what it would be alone"; a `Package` "is safe to share between threads and
  callers". One package is loaded once; twenty calls wait at one barrier and run at once, four for
  each of five views of account: region `EU`, `NA`, `APAC`, the list `[EU, NA]`, and no view.
- Under a condition the answer is the one a caller with no condition would get from a warehouse
  without the rows the condition hides; a value is bound per call. So each call made at once gets
  exactly the rows the same call gets made alone, and, since the five calls made alone give five
  different answers, no call gets another's rows.
- Each reply's `caller_view` is its own: `row_conditions_applied` `["account"]` under a view with a
  condition on account, and the whole field null with no view; the same as made alone."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import shutil
import threading

import pytest

from semantic_rails import CallerView, RowCondition, load_package, query

pytestmark = pytest.mark.smoke

DATA = pathlib.Path(__file__).resolve().parents[1] / "_data"
PIGEON = DATA / "pigeon"
CALL = {
    "metrics": ["sms_sent"],
    "by": ["account"],
    "time": {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"},
}
VIEWS = {"EU": "EU", "NA": "NA", "APAC": "APAC", "EU and NA": ["EU", "NA"], "no view": None}
ROUNDS = 4


def _needs_duckdb():
    if importlib.util.find_spec("duckdb") is None:
        pytest.fail("the smoke tests need duckdb")


def _view(value) -> CallerView | None:
    if value is None:
        return None
    return CallerView(
        row_conditions={"account": RowCondition(where="region = :region", params={"region": value})}
    )


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    _needs_duckdb()
    import duckdb

    root = tmp_path_factory.mktemp("views_at_once")
    db = root / "small.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create schema pigeon")
    con.execute(
        "create table pigeon.accounts (account_id integer, owner_user_id integer, billing_user_id integer, "
        "created_at timestamp, account_name varchar, plan varchar, region varchar)"
    )
    con.execute(
        "insert into pigeon.accounts select i, null, null, timestamp '2025-01-01 00:00:00', "
        "'account ' || i, 'pro', ['EU', 'EU', 'NA', 'NA', 'APAC', 'APAC'][i] from range(1, 7) as t(i)"
    )
    con.execute(
        "create table pigeon.sms_sends (sms_id bigint, account_id integer, sent_at timestamp, "
        "segments integer, cost_usd decimal(10, 4))"
    )
    con.execute(
        "insert into pigeon.sms_sends select row_number() over (), a.account_id, "
        "timestamp '2026-01-05 10:00:00' + n * interval 1 day, 1, 0.05 "
        "from pigeon.accounts as a, range(a.account_id * 2) as t(n)"
    )
    con.close()
    folder = root / "pigeon"
    shutil.copytree(PIGEON, folder)
    yml = folder / "package.yml"
    yml.write_text(
        yml.read_text(encoding="utf-8").rstrip("\n") + f"\nconnection:\n  path: {db}\n",
        encoding="utf-8",
    )
    return load_package(folder)


def _alone(package) -> dict:
    out = {name: query(package, CALL, caller_view=_view(value)) for name, value in VIEWS.items()}
    for name, result in out.items():
        assert result.verdict == "defined", (
            name,
            result.verdict,
            result.reason,
            result.warehouse_error,
        )
    rows = {json.dumps(result.rows, default=str) for result in out.values()}
    assert len(rows) == len(VIEWS), (
        "the five views must give five different answers, or nothing is shown"
    )
    return out


def _at_once(package) -> list[tuple[str, object]]:
    jobs = [name for _ in range(ROUNDS) for name in VIEWS]
    barrier = threading.Barrier(len(jobs), timeout=120)
    results: list = [None] * len(jobs)

    def run(i: int, name: str) -> None:
        try:
            barrier.wait()
            results[i] = query(package, CALL, caller_view=_view(VIEWS[name]))
        except BaseException as error:  # noqa: BLE001 - reported below, per call
            results[i] = error

    threads = [threading.Thread(target=run, args=(i, name)) for i, name in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=300)
    assert not any(thread.is_alive() for thread in threads), "a call made at once never returned"
    return list(zip(jobs, results, strict=False))


def test_calls_made_at_once_under_views_with_different_values_each_get_their_own_rows(package):
    alone = _alone(package)
    for name, got in _at_once(package):
        assert not isinstance(got, BaseException), (name, repr(got))
        assert got.verdict == alone[name].verdict, name
        assert got.rows == alone[name].rows, name


def test_each_call_made_at_once_echoes_its_own_row_conditions_applied(package):
    alone = _alone(package)
    for name, result in alone.items():
        if VIEWS[name] is None:
            assert result.caller_view is None, name
        else:
            assert result.caller_view.row_conditions_applied == ["account"], name
    for name, got in _at_once(package):
        assert not isinstance(got, BaseException), (name, repr(got))
        assert got.caller_view == alone[name].caller_view, name
