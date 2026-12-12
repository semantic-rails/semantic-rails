"""Exercise real package checks and the CLI cache against a small, mutable warehouse."""

import json
import re

import pytest

from semantic_rails import ArgumentInvalid, check_package, load_package

pytestmark = pytest.mark.smoke


@pytest.fixture
def shop(tmp_path):
    import duckdb

    root = tmp_path / "shop"
    (root / "models").mkdir(parents=True)
    (root / "package.yml").write_text(
        "package: shop\nwarehouse: duckdb\nschema: main\nconnection: {path: goods.duckdb}\n"
    )
    (root / "graph.yml").write_text(
        "entities: [purchase, store]\nlinks:\n  purchase -> store: purchases\n"
    )
    (root / "models/stores.yml").write_text(
        "table: stores\nkeys:\n  store_id: primary store\ndimensions: [city]\n"
    )
    (root / "models/purchases.yml").write_text(
        "table: purchases\nkeys:\n  id: primary purchase\n  store_id: foreign store\nmeasures:\n  purchases: count()\n"
    )
    with duckdb.connect(str(root / "goods.duckdb")) as db:
        db.execute("CREATE TABLE stores AS SELECT 1 AS store_id, 'Example' AS city")
        db.execute(
            "CREATE TABLE purchases AS SELECT * FROM (VALUES (2, 1, 1), (3, 1, 2)) t(id, store_id, other_id)"
        )
    return root


def claims(report):
    assert report.live.ran, report
    return [
        i for i in report.live.items if i.check in ("key_unique", "link_orphans", "key_orphans")
    ]


def test_check_reuse_needs_both_cache_and_snapshot(shop, tmp_path, run_cli):
    import duckdb

    cache = tmp_path / "checks"
    opt_in = ("--cache-dir", str(cache), "--snapshot-id", "batch-1")

    def run(*args):
        result = run_cli("check", "--path", str(shop), "--json", *args)
        return [
            i for i in result.json["live"]["items"] if i["check"] in ("key_unique", "link_orphans")
        ]

    for blank in ("", "  \t"):
        bad = run_cli("check", "--path", str(shop), *opt_in[:-1], blank)
        assert bad.code == 1 and "snapshot_id" in bad.stdout
        bad = run_cli("check", "--path", str(shop), "--cache-dir", blank, *opt_in[2:])
        assert bad.code == 1 and "cache_dir" in bad.stdout
        with pytest.raises(ArgumentInvalid, match="cache_dir"):
            check_package(shop, cache_dir=blank, snapshot_id="batch-1")
    for args, missing in (
        (opt_in[:2], "--snapshot-id"),
        (("--recheck",), "--snapshot-id"),
        (("--recheck", *opt_in[2:]), "--cache-dir"),
    ):
        bad = run_cli("check", "--path", str(shop), *args)
        assert bad.code == 1 and missing in bad.stderr
    assert run("--static", *opt_in) == [] and not cache.exists()
    fresh = ((), opt_in[2:])
    for args in (*fresh, opt_in):
        first = run(*args)
        assert len(first) == 3 and all(i["read"]["statements"] > 0 for i in first)
    again = run(*opt_in)
    assert len(again) == 3 and all(i["read"]["statements"] == 0 for i in again)
    assert all("Reused" in i["message"] and i["sql"] == [] and i["examples"] == [] for i in again)
    assert all(i["read"]["statements"] > 0 for i in run(*opt_in, "--recheck"))
    (link,) = run(*opt_in, "--only", "link_orphans")
    assert link["read"]["statements"] > 0
    (history,) = cache.glob("*.json")
    content = json.loads(history.read_bytes())
    assert len(content) == 3 and all(
        re.fullmatch("[0-9a-f]{64}", v) for v in [*content, *content.values()]
    )

    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO stores SELECT * FROM stores")
    assert any(i.status == "fail" for i in claims(check_package(shop, cache_dir=cache)))
    for args in fresh:
        items = run(*args)
        assert {i["check"] for i in items if i["status"] == "fail"} == {
            "key_unique",
            "link_orphans",
        }


def test_changed_binding_missing_history_and_changed_snapshot(shop, tmp_path):
    cache = tmp_path / "cache"

    def check(snapshot_id="one", **opts):
        return claims(check_package(shop, snapshot_id=snapshot_id, cache_dir=cache, **opts))

    assert all(i.read.statements for i in check())
    model = shop / "models/purchases.yml"
    model.write_text("# A comment\n" + model.read_text())
    assert not any(i.read.statements for i in check())
    model.write_text(model.read_text().replace("store_id:", "other_id:"))
    changed = check()
    assert [i.check for i in changed if not i.reused] == ["link_orphans"]
    (link,) = [i for i in changed if i.check == "link_orphans"]
    assert link.status == "warn" and link.counts["orphan_rows"] == 1
    assert not next(i for i in changed if i.subject.file == "models/stores.yml").read.statements
    assert [i.check for i in check() if i.read.statements] == ["link_orphans"]
    assert all(i.read.statements for i in check(snapshot_id="next"))
    (history,) = cache.glob("*.json")
    history.write_text("{incomplete")
    assert all(i.read.statements for i in check(snapshot_id="next"))
    assert all(i.read.statements for i in check(connection={"path": str(shop / "goods.duckdb")}))
    assert all(i.read.statements for i in claims(check_package(shop)))


@pytest.fixture
def link(shop, tmp_path):
    def read(**opts):
        report = check_package(shop, snapshot_id="one", cache_dir=tmp_path / "cache", **opts)
        (item,) = [i for i in claims(report) if i.check == "link_orphans"]
        return item

    return read


def test_swapping_roles_and_failed_refresh_invalidate_a_link(shop, link):
    model = shop / "models/purchases.yml"
    old = model.read_text()
    assert link().status == "ok"
    model.write_text(
        old.replace("primary purchase", "foreign store").replace(
            "store_id: foreign store", "store_id: primary purchase"
        )
    )
    assert link().counts["orphan_rows"] == 2
    model.write_text(old)
    assert link().status == "ok"
    model.write_text(old.replace("store_id:", "missing_id:"))
    assert link(only=["link_orphans"]).status != "ok"
    model.write_text(old)
    assert not link().reused


def test_failure_and_samples_are_never_reused(shop, tmp_path):
    import duckdb

    def check(**opts):
        return claims(check_package(shop, snapshot_id="one", cache_dir=tmp_path / "cache", **opts))

    for _ in range(2):
        sampled = check(max_rows=1)
        assert any(i.reason == "sampled" and i.read.statements for i in sampled)
    assert all(i.status == "ok" for i in check())
    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO stores SELECT * FROM stores")
    for options in ({"recheck": True}, {}):
        measured = check(**options)
        assert {i.check for i in measured if i.status == "fail"} == {"key_unique", "link_orphans"}


def test_interrupted_selective_refresh_invalidates_only_that_claim(shop, tmp_path, monkeypatch):
    from semantic_rails._live_checks import _Run

    def check(**opts):
        return claims(check_package(shop, snapshot_id="one", cache_dir=tmp_path / "cache", **opts))

    def interrupt(*args):
        raise RuntimeError("interrupted")

    assert all(i.status == "ok" for i in check())
    with monkeypatch.context() as patch:
        patch.setattr(_Run, "_measure_unique", interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            check(only=["key_unique"], models=["purchases"])
    assert [i.subject.file for i in check() if not i.reused] == ["models/purchases.yml"]


def test_bigquery_credentials_path_scopes_history(shop, tmp_path, monkeypatch):
    from dataclasses import replace

    from semantic_rails._check_history import CheckHistory

    package = replace(
        load_package(shop)._loaded,
        warehouse="bigquery",
        connection={"credentials_file_env": "CHECK_TEST_IDENTITY"},
    )

    def scope(name):
        monkeypatch.setenv("CHECK_TEST_IDENTITY", str(tmp_path / name))
        return CheckHistory(tmp_path, package, snapshot_id="one", refresh=False, partial=False)

    first = scope("first.json")
    second = scope("second.json")
    assert first.path == second.path and first.environment != second.environment
    assert re.fullmatch("[0-9a-f]{64}", first.environment)


def test_environment_change_and_drift_are_distinct(shop, tmp_path, monkeypatch):
    import shutil

    import duckdb

    from semantic_rails import render_text

    cache = tmp_path / "checks"
    package = shop / "package.yml"
    package.write_text(package.read_text().replace("path: goods.duckdb", "path_env: STORE_FILE"))
    (shop / "goods.duckdb").rename(tmp_path / "goods.duckdb")
    shutil.copyfile(tmp_path / "goods.duckdb", tmp_path / "other.duckdb")
    with duckdb.connect(str(tmp_path / "other.duckdb")) as db:
        db.execute("INSERT INTO stores SELECT * FROM stores")
    monkeypatch.setenv("STORE_FILE", str(tmp_path / "goods.duckdb"))
    first = check_package(shop, snapshot_id="one", cache_dir=cache)
    assert all(i.status == "ok" and not i.reused for i in claims(first))
    again = check_package(shop, snapshot_id="one", cache_dir=cache)
    assert all(i.reused and i.read.statements == 0 for i in claims(again))
    assert "Reused 3 previous checks" in render_text(again)
    assert "recheck=True" in render_text(again)
    assert all("recheck=True" in i.message for i in claims(again))
    monkeypatch.setenv("STORE_FILE", str(tmp_path / "other.duckdb"))
    changed = check_package(shop, snapshot_id="one", cache_dir=cache)
    assert all(not i.reused for i in claims(changed))
    assert any(i.status == "fail" for i in claims(changed))


def test_deleted_link_cannot_recover_older_success(shop, tmp_path):
    def check():
        return claims(check_package(shop, snapshot_id="one", cache_dir=tmp_path / "checks"))

    graph = shop / "graph.yml"
    original = graph.read_text()
    check()
    graph.write_text(original.split("links:")[0])
    assert any(i.check == "key_orphans" and not i.reused for i in check())
    graph.write_text(original)
    assert [i.check for i in check() if not i.reused] == ["link_orphans"]


def test_unique_row_grain_is_checked_as_a_tuple(shop, tmp_path):
    import duckdb

    (shop / "graph.yml").write_text("entities: [store]\n")
    model = shop / "models/purchases.yml"
    model.write_text(
        "table: purchases\nunique:\n  - store_id\n  - other_id\nkeys:\n  store_id: foreign store\n"
        "measures:\n  purchases: count()\n"
    )

    def grain(**kwargs):
        report = check_package(shop, snapshot_id="one", cache_dir=tmp_path / "checks", **kwargs)
        (item,) = [
            i
            for i in claims(report)
            if i.subject.file == "models/purchases.yml" and i.check == "key_unique"
        ]
        return item

    whole = grain()
    assert whole.status == "ok" and whole.counts["distinct_keys"] == 2
    assert grain().reused
    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO purchases VALUES (4, 1, NULL)")
    assert grain(recheck=True).status == "warn"
    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO purchases VALUES (5, 1, 2)")
    repeated = grain()
    assert repeated.status == "fail" and repeated.counts["repeated_keys"] == 1
    assert repeated.subject.line == 2 and repeated.counts["blank_keys"] == 1
    model.write_text(model.read_text().replace("other_id", "absent"))
    assert grain().reason == "missing_column"


def test_repeating_primary_key_as_row_grain_does_not_repeat_the_scan(shop):
    model = shop / "models/purchases.yml"
    model.write_text("unique: [id]\n" + model.read_text())
    items = claims(check_package(shop, only=["key_unique"], models=["purchases"]))
    assert len(items) == 1 and items[0].status == "ok"


def test_changing_the_projection_rechecks_parent_and_link(shop, tmp_path):
    import duckdb

    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO stores VALUES (1, 'Other')")
    model = shop / "models/stores.yml"

    def check(columns):
        model.write_text(
            f"table: stores\ndistinct: [{columns}]\nkeys: {{store_id: primary store}}\n"
        )
        report = check_package(shop, snapshot_id="same", cache_dir=tmp_path / "cache")
        return [
            i for i in report.live.items if i.subject.file in ("models/stores.yml", "graph.yml")
        ]

    first = check("store_id")
    assert all(i.status == "ok" for i in first)
    second = check("store_id")
    assert {i.check for i in second if i.reused} == {"key_unique", "link_orphans"}
    changed = check("store_id, city")
    assert {i.check for i in changed if i.status == "fail"} == {"key_unique", "link_orphans"}
    missing = check("store_id, absent")
    assert any(i.check == "columns_exist" and i.status == "fail" for i in missing)
    assert {i.check for i in missing if i.reason == "missing_column"} == {
        "key_unique",
        "link_orphans",
    }


def test_optional_link_missing_keys_and_changed_declaration(shop, link):
    import duckdb

    graph = shop / "graph.yml"
    graph.write_text("entities: [purchase, store]\nlinks:\n  purchase ->? store:\n")
    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO purchases VALUES (4, NULL, 3)")
    item = link()
    assert item.status == "ok" and item.counts["blank"] == 1
    assert "models/purchases.yml" in item.message and link().reused
    graph.write_text(graph.read_text().replace("store:", "store: purchases.yml"))
    assert link().reused
    graph.write_text(graph.read_text().replace("->?", "->"))
    required = link()
    assert not required.reused and required.status == "warn"
    graph.write_text(graph.read_text().replace(" -> ", " ->? "))
    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO purchases VALUES (5, 999, 4)")
    missing = link()
    assert missing.status == "warn" and missing.counts["orphan_rows"] == 1
    with duckdb.connect(str(shop / "goods.duckdb")) as db:
        db.execute("INSERT INTO stores SELECT * FROM stores")
    assert link().status == "fail"
