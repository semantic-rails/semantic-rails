import pytest

from semantic_rails import ArgumentInvalid, catalog, check_package
from semantic_rails.loader import load_package_texts


def test_catalog_reach_counts_its_listed_groupings_and_identifies_an_isolated_model(pigeon_files):
    result = load_package_texts(
        {**pigeon_files, "models/notes.yml": "table: notes\ndimensions: [note_category]\n"}
    )
    package = result.package
    assert package is not None
    reach = check_package(package, live=False).static.reachability
    measures = catalog(package, kind="measure").entries
    assert reach.reachable_pairs == sum(len(m.dimensions) for m in measures)
    assert reach.possible_pairs == len(measures) * reach.dimensions
    assert reach.isolated_models == reach.unreachable_models == ["notes"]


def test_check_rejects_review_calls_without_a_baseline_and_duplicate_json_fields(pkg):
    with pytest.raises(ArgumentInvalid):
        check_package(pkg, calls=[{"metrics": ["emails_sent"]}])
    with pytest.raises(ArgumentInvalid):
        check_package(pkg, against=pkg, calls=['{"by":[],"by":[]}'])
    with pytest.raises(ArgumentInvalid):
        check_package(pkg, against=pkg, snapshot_id=" ")


def test_link_discovery_requires_positive_budget_before_a_warehouse_probe(pkg, monkeypatch):
    from types import SimpleNamespace

    from semantic_rails import _link_suggestions as discovery

    times = iter([0, 2])
    monkeypatch.setattr(discovery, "time", SimpleNamespace(monotonic=lambda: next(times)))
    report = discovery.suggest_links(
        pkg._loaded, object(), models=None, timeout_s=1, max_rows=1, full=False
    )
    assert report["examined"] == 0 and report["total"] is None and report["truncated"]
    assert report["candidates"] == []
