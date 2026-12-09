"""A package edit can change a physical route while every public name survives."""

from dataclasses import replace

import pytest
import yaml

from semantic_rails._compatibility import _table, compare_packages
from semantic_rails.loader import load_package_texts

LINKS = {"parcel -> zone": "parcels", "zone <-> label": "zone_labels"}
DEPOT_LABELS = {"depot <-> label": "depot_labels"}
DEPOT_ZONE = {"depot -> zone": "depots"}


@pytest.fixture
def models():
    return {
        "scans": {
            "keys": {"parcel_key": "foreign parcel", "depot_id": "foreign depot"},
            "derived": {"parcel_key": "recorded_id"},
            "measures": {"scans": "count()"},
        },
        "parcels": {"keys": {"parcel_id": "primary parcel", "zone_id": "foreign zone"}},
        "depots": {"keys": {"depot_id": "primary depot", "zone_id": "foreign zone"}},
        "zones": {"keys": {"zone_id": "primary zone"}},
        "labels": {"keys": {"label_id": "primary label"}},
        "zone_labels": {"keys": {"zone_id": "foreign zone", "label_id": "foreign label"}},
        "depot_labels": {"keys": {"depot_id": "foreign depot", "label_id": "foreign label"}},
    }


def _load(models, links=LINKS, routes=None):
    graph = dict(entities=["parcel", "depot", "zone", "label"], links=links, routes=routes or {})
    files = {f"models/{m}.yml": yaml.safe_dump({"table": m, **v}) for m, v in models.items()}
    files["package.yml"] = "package: shipping\nwarehouse: duckdb\nschema: ship\n"
    files["graph.yml"] = yaml.safe_dump(graph)
    result = load_package_texts(files)
    assert result.package is not None, result.findings
    return result.package


def _calls(*by):
    return [{"metrics": ["scans"], "by": [reference]} for reference in by]


def _changes(report):
    return {row["selector"]: row for row in report["changes"]}


def test_physical_keys_and_tables_change_behind_the_same_route_names(models):
    baseline = _load(models)
    models["parcels"]["keys"]["tracking_id"] = models["parcels"]["keys"].pop("parcel_id")
    models["scans"]["keys"]["origin_id"] = models["scans"]["keys"].pop("depot_id")
    models["scans"]["derived"]["parcel_key"] = "routed_id"
    models["depot_labels"]["table"] = "warehouse.depot_tags"
    report, pairs = compare_packages(baseline, _load(models), _calls("zone"))
    changes = _changes(report)
    for label in ("scans -> zone", "scans -> depot", "call[0]"):
        assert changes[label]["kind"] == "physical_route_changed"
        assert label in report["patch"]["remaining"]
    change = changes["scans -> zone"]
    assert change["before"]["route"][0]["columns"] == ["recorded_id"]
    assert change["after"]["route"][0]["columns"] == ["routed_id"]
    assert change["before"]["route"][-1]["on"] == ["parcel_id"]
    assert change["after"]["route"][-1]["on"] == ["tracking_id"]
    assert changes["depot_labels -> label"]["after"]["route"][0]["table"] == "warehouse.depot_tags"
    assert {pair[0] for pair in pairs} >= {"scans -> zone", "scans -> depot", "call[0]"}
    assert report["patch"]["routes"] == {}


def test_short_selector_becomes_ambiguous_while_every_previously_supported_default_survives(models):
    report, _ = compare_packages(
        _load(models), _load(models, LINKS | DEPOT_LABELS), _calls("any(label)", "zone.any(label)")
    )
    changes = _changes(report)
    assert changes["scans -> any(label)"]["kind"] == changes["call[0]"]["kind"] == "ambiguous"
    assert changes["call[0]"]["before"]["verdict"] == "defined"
    assert changes["call[0]"]["after"]["verdict"] == "more_than_one_meaning"
    assert "call[1]" not in changes
    assert all(s.startswith("call[") or " -> any(" in s for s in changes)
    assert changes["labels -> any(depot)"]["kind"] == "newly_enabled"
    assert {"scans -> any(label)", "call[0]"} <= set(report["patch"]["remaining"])


def test_pins_are_verified_across_defaults_selectors_and_calls_and_leave_candidate_intact(models):
    baseline = _load(models, {"parcel -> zone": "parcels", **DEPOT_LABELS})
    candidate = _load(models, LINKS | DEPOT_LABELS | DEPOT_ZONE)
    calls = _calls("zone", "any(label)")
    report, pairs = compare_packages(baseline, candidate, calls)
    patch = report["patch"]
    assert patch["routes"] == {"scans -> zone": "through parcel"}
    assert {"scans -> zone", "call[0]"} <= set(patch["repaired"])
    # With no default to zone the candidate starts at the depot. Restoring zone lets
    # the short selector start there as well, so it now needs qualification.
    assert {"scans -> any(label)", "call[1]"} <= set(patch["introduced"])
    assert "call[1]" not in _changes(report)  # first broken by the proposed patch
    assert "call[1]" not in patch["remaining"]
    assert not candidate._loaded.graph.routes
    assert pairs == []  # no route is travelled both before and after and changed
    assert compare_packages(baseline, candidate, calls)[0] == report


def test_existing_authored_choice_and_removed_source_are_reported(models):
    baseline = _load(models)
    candidate = _load(models, LINKS | DEPOT_ZONE, {"scans -> zone": "through depot"})
    report, _ = compare_packages(baseline, candidate)
    assert report["patch"]["routes"] == {}
    assert "scans -> zone" in report["patch"]["remaining"]
    del models["scans"]
    report, _ = compare_packages(baseline, _load(models), [{"metrics": ["scans"]}])
    changes = _changes(report)
    assert changes["scans -> zone"]["kind"] == changes["call[0]"]["kind"] == "broken"


def test_only_a_changed_route_or_scope_asks_for_endpoint_evidence(models):
    pkg = _load(models)
    calls = [{}, {"time": {}}, {"metrics": ["scans"], "by": ["zone"]}, {"metrics": ["x"], "y": 1}]
    assert compare_packages(pkg, pkg, calls) == (compare_packages(pkg, pkg, calls)[0], [])
    assert _table(replace(pkg._loaded, schema=None), pkg._loaded.models["scans"]) == "scans"
    models["depots"]["keys"]["depot_id"] = "unique depot"  # the same routes from another grain
    report, pairs = compare_packages(pkg, _load(models), calls)
    assert report["changes"] == []
    assert pairs and all(name.startswith("depots -> ") for name, _, _ in pairs)
    models["zones"]["table"] = "zones_v2"  # the same route to members held elsewhere
    names = {name for name, _, _ in compare_packages(pkg, _load(models), calls)[1]}
    assert {"scans -> zone", "call[2]"} <= names and "scans -> parcel" not in names


def test_listing_and_composed_calls_compare_their_routes_and_ask_for_no_evidence(models):
    calls = [{"by": ["parcel"]}, {"metrics": [{"twice": "scans * 2"}], "by": ["zone"]}]
    baseline = _load(models)
    assert compare_packages(baseline, baseline, calls)[0]["changes"] == []
    models["parcels"]["keys"]["tracking_id"] = models["parcels"]["keys"].pop("parcel_id")
    report, pairs = compare_packages(baseline, _load(models), calls)
    listing, composed = (_changes(report)[f"call[{i}]"] for i in (0, 1))
    assert listing["kind"] == composed["kind"] == "physical_route_changed"
    assert (listing["before"]["verdict"], composed["before"]["verdict"]) == ("defined", "composed")
    read = listing["after"]["route"]["readings"][0]
    assert (read["source"], read["readings"][0][0]["columns"]) == ("ship.parcels", ["tracking_id"])
    assert composed["after"]["route"]["readings"][0]["readings"][0][-1]["on"] == ["tracking_id"]
    assert not {"call[0]", "call[1]"} & {name for name, _, _ in pairs}


def test_historical_call_does_not_borrow_current_endpoint_evidence(models):
    models["scans"]["clocks"] = ["scanned_at"]
    models["assignments"] = {
        "keys": {"parcel_id": "unique parcel", "zone_id": "foreign zone"},
        "valid": ["valid_from", "valid_to"],
    }
    links = LINKS | {"parcel -> zone": "assignments"}
    old = _load(models, links)
    models["assignments"]["keys"]["depot_zone"] = models["assignments"]["keys"].pop("zone_id")
    report, pairs = compare_packages(old, _load(models, links), _calls("zone"))
    assert _changes(report)["call[0]"]["kind"] == "physical_route_changed"
    assert "effective time" in _changes(report)["call[0]"]["data_evidence"]
    labels = {name for name, _, _ in pairs}
    assert "scans -> zone" in labels and "call[0]" not in labels
