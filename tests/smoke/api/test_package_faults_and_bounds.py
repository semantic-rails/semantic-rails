"""The public API, on Pigeon's DuckDB file (the smoke tests: it writes package folders and runs
DuckDB).

Rules held:
- "`profile` and `check_package` raise nothing but `ArgumentInvalid` and `PackageInvalid` ... A
  table that is not in the schema is a `Profile` with `status` `"failed"` and a message naming the
  table as asked; a `package.yml` that cannot be read is `PackageInvalid`. Neither is a `KeyError`
  or a `ValueError`." (`ArgumentInvalid` is a `ValueError`, so "not a `ValueError`" is read as no
  other one.)
- "The file a package's `connection:` map names by `path`, when it sits in the package folder, is
  not a package file: the loader does not report it (or its `.wal`) as `file_not_read`." Any other
  file there still is.
- "A package with a load error gets no live check. `check_package` returns the report with
  `live.ran` false and `live.reason` `"package_error"`"; through an executor, nothing is sent to it.
- "Above `max_rows`, `snapshot_gaps` and `valid_overlaps` are `not_measured` with reason `sampled`,
  not counted from a sample." Pigeon has a snapshot table (credit_balances_daily) and no dated
  table, so `snapshot_gaps` is the item read; `full=True` reads the table whole and measures it.
- "A composed `count_distinct(...)` is reported as a measure of its anchored table whose name is the
  column's own name: its `unmatched` entries carry that name in `measure`."
- "`check_package` reports, it does not raise, whenever there is a folder to report on. On a folder
  whose `package.yml` cannot be read it returns its report with that load error, `live.ran` false
  and `live.reason` `"package_error"`. It raises `PackageInvalid` only when the path names no folder
  it can read. `profile` ... raises `PackageInvalid`". So every `check_package` below that is given
  a folder returns its report.
- "`WarehouseError.kind` takes a third value, `connection_failed`, set when the engine could not
  open the connection and so sent nothing". A package whose DuckDB `path` names a folder that does
  not exist: `query` is `failed` with that kind and no rows, `values` carries it with no values, and
  nothing is made at the path.

Readings taken: a table under `max_rows` is not sampled, so the bound is set to 10 rows, fewer than
Pigeon's daily balance table holds. A bad `package.yml` raises `PackageInvalid` from `profile`; from
`check_package` given the folder it is the report."""

from __future__ import annotations

import importlib.util
import pathlib
import shutil

import pytest

from semantic_rails import (
    ArgumentInvalid,
    CheckReport,
    PackageInvalid,
    Profile,
    Values,
    check_package,
    load_package,
    profile,
    query,
    values,
)

pytestmark = pytest.mark.smoke

DATA = pathlib.Path(__file__).resolve().parents[1] / "_data"
PIGEON_DB = DATA / "pigeon.duckdb"
MISSING_TABLE = "no_such_table_7d2f"


def _needs_duckdb():
    if importlib.util.find_spec("duckdb") is None:
        pytest.fail("the smoke tests need duckdb")


@pytest.fixture
def local(pigeon_dir, tmp_path) -> pathlib.Path:
    """A copy of Pigeon whose DuckDB file sits in the package folder, named by a relative `path`."""
    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    shutil.copyfile(PIGEON_DB, root / "pigeon.duckdb")
    yml = root / "package.yml"
    yml.write_text(
        yml.read_text(encoding="utf-8").rstrip("\n") + "\nconnection:\n  path: pigeon.duckdb\n",
        encoding="utf-8",
    )
    return root


def _findings(report: CheckReport) -> list[dict]:
    return report.model_dump(mode="json")["static"]["findings"]


# ----------------------------------------------------------------
def test_profile_of_a_table_not_in_the_schema_is_a_failed_profile_naming_the_table(local):
    package = load_package(local)
    _needs_duckdb()
    got = profile(package, MISSING_TABLE)
    assert isinstance(got, Profile)
    assert got.status == "failed"
    assert MISSING_TABLE in got.message


@pytest.fixture
def unreadable(local) -> pathlib.Path:
    (local / "package.yml").write_text("package: [pigeon\nwarehouse: duckdb\n", encoding="utf-8")
    return local


def test_profile_of_a_folder_whose_package_yml_cannot_be_read_raises_package_invalid(unreadable):
    with pytest.raises(PackageInvalid):
        profile(unreadable)


def test_check_package_of_a_folder_whose_package_yml_cannot_be_read_returns_its_report_with_the_load_error(
    unreadable,
):
    report = check_package(unreadable)
    assert isinstance(report, CheckReport)
    assert [
        f["code"]
        for f in _findings(report)
        if f["file"] == "package.yml" and f["severity"] == "error"
    ]
    assert (report.live.ran, report.live.reason) == (False, "package_error")


@pytest.mark.parametrize(
    "call, may_raise",
    [
        (lambda p: profile(p, MISSING_TABLE), True),
        (lambda p: profile(p), True),
        (lambda p: check_package(p), False),
    ],
    ids=["profile_missing_table", "profile", "check_package"],
)
def test_neither_raises_a_key_error_or_a_value_error_of_its_own(unreadable, call, may_raise):
    # `check_package` given the folder raises nothing at all, `profile` raises `PackageInvalid`
    try:
        call(unreadable)
    except (PackageInvalid, ArgumentInvalid):
        assert may_raise


@pytest.mark.parametrize(
    "path",
    ["no_such_folder_5e1a", "package.yml"],
    ids=["a folder that does not exist", "a file, not a folder"],
)
def test_check_package_raises_package_invalid_only_when_the_path_names_no_folder_it_can_read(
    local, path
):
    # "It raises `PackageInvalid` only when the path names no folder it can read"
    with pytest.raises(PackageInvalid) as caught:
        check_package(local / path)
    assert isinstance(caught.value.report, CheckReport)


# ----------------------------------------------------------------
def test_the_duckdb_file_the_connection_names_in_the_package_folder_is_not_file_not_read(local):
    (local / "pigeon.duckdb.wal").write_bytes(b"")
    report = check_package(local, live=False)
    named = [f for f in _findings(report) if f["code"] == "file_not_read"]
    assert named == []
    assert load_package(local).name == "pigeon"


def test_another_file_in_the_package_folder_is_still_file_not_read(local):
    (local / "notes.duckdb").write_bytes(b"")
    report = check_package(local, live=False)  # A folder to report on, so no raise
    named = [f for f in _findings(report) if f["code"] == "file_not_read"]
    # A Finding has `problem`, not `message` (the audit put the key right)
    assert len(named) == 1 and "notes.duckdb" in (named[0]["file"] or "") + named[0]["problem"]
    assert named[0]["line"] is None


# ----------------------------------------------------------------
class _Recorder:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return []


def test_a_package_with_a_load_error_gets_no_live_check_and_nothing_is_sent(local):
    models = local / "models" / "users.yml"
    models.write_text(
        models.read_text(encoding="utf-8").replace(
            "dimensions: [country, role]", "dimensions: [country, role]\nunknown_word: 1"
        ),
        encoding="utf-8",
    )
    recorder = _Recorder()
    report = check_package(local, connection=recorder)  # A folder to report on, so no raise
    assert (report.live.ran, report.live.reason) == (False, "package_error")
    assert report.live.items == []
    assert recorder.calls == []


# ----------------------------------------------------------------
def _snapshot_gaps(report: CheckReport) -> list:
    return [i for i in report.live.items if i.check == "snapshot_gaps"]


def test_above_max_rows_snapshot_gaps_is_not_measured_with_reason_sampled(local):
    package = load_package(local)
    _needs_duckdb()
    items = _snapshot_gaps(check_package(package, max_rows=2))
    assert items
    assert [(i.status, i.reason) for i in items] == [("not_measured", "sampled")] * len(items)


def test_with_full_snapshot_gaps_is_measured(local):
    package = load_package(local)
    _needs_duckdb()
    items = _snapshot_gaps(check_package(package, max_rows=10, full=True))
    assert items
    assert all(i.status in ("ok", "warn", "fail") for i in items), [
        (i.status, i.reason) for i in items
    ]


# ----------------------------------------------------------------
def test_the_unmatched_entries_of_a_composed_count_carry_the_columns_name(local):
    package = load_package(local)
    _needs_duckdb()
    call = {
        "metrics": ["emails_sent", {"n": "count_distinct(account)"}],
        "time": {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"},
    }
    result = query(package, call)
    assert result.verdict == "composed", (result.verdict, result.reason, result.warehouse_error)
    measures = {u.measure for u in result.unmatched or []}
    assert "n" in measures
    assert measures <= {"emails_sent", "n"}
    assert "n" not in {e.measure for e in result.routing}


# ----------------------------------------------------------------
@pytest.fixture
def no_such_folder(pigeon_dir, tmp_path) -> tuple[pathlib.Path, pathlib.Path]:
    """A copy of Pigeon whose DuckDB `path` names a file in a folder that does not exist. Returns (the package,
    the folder that does not exist)."""
    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    missing = tmp_path / "no_such_folder_2c7d"
    yml = root / "package.yml"
    yml.write_text(
        yml.read_text(encoding="utf-8").rstrip("\n")
        + f"\nconnection:\n  path: {missing / 'pigeon.duckdb'}\n",
        encoding="utf-8",
    )
    return root, missing


CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"},
}


def test_a_query_whose_connection_cannot_be_opened_is_failed_with_kind_connection_failed(
    no_such_folder,
):
    # "Set when the engine could not open the connection and so sent nothing"
    root, missing = no_such_folder
    package = load_package(root)
    _needs_duckdb()
    result = query(package, CALL_61)
    assert (result.verdict, result.warehouse_error.kind) == ("failed", "connection_failed"), (
        result.verdict,
        result.reason,
        result.warehouse_error,
    )
    assert result.rows is None
    assert not missing.exists()  # nothing was made at the path


def test_values_whose_connection_cannot_be_opened_carries_kind_connection_failed(no_such_folder):
    root, missing = no_such_folder
    package = load_package(root)
    _needs_duckdb()
    page = values(package, "account.plan")
    assert isinstance(page, Values)
    assert page.warehouse_error is not None and page.warehouse_error.kind == "connection_failed"
    assert page.values == []
    assert not missing.exists()
