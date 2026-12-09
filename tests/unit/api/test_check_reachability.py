from types import SimpleNamespace

import pytest

from semantic_rails import ArgumentInvalid, Finding, catalog, check_package, render_text
from semantic_rails import _link_suggestions as discovery
from semantic_rails.architect_mcp._replies import check_reply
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
    assert reach.isolated_models == reach.unreachable_models == reach.entityless_models == ["notes"]
    assert reach.models_without_measures == ["campaigns", "notes"]


def test_check_rejects_review_calls_without_a_baseline_and_duplicate_json_fields(pkg):
    with pytest.raises(ArgumentInvalid):
        check_package(pkg, calls=[{"metrics": ["emails_sent"]}])
    with pytest.raises(ArgumentInvalid):
        check_package(pkg, against=pkg, calls=['{"by":[],"by":[]}'])
    with pytest.raises(ArgumentInvalid):
        check_package(pkg, against=pkg, snapshot_id=" ")
    with pytest.raises(ArgumentInvalid):
        check_package(pkg, suggest_links=-1)


def test_link_discovery_requires_positive_budget_before_a_warehouse_probe(pkg, monkeypatch):
    times = iter([0, 2])
    monkeypatch.setattr(discovery, "time", SimpleNamespace(monotonic=lambda: next(times)))
    report = discovery.suggest_links(
        pkg._loaded, object(), None, timeout_s=1, max_rows=1, full=False
    )
    assert report["examined"] == 0 and report["total"] is None and report["truncated"]
    assert report["candidates"] == []


def test_link_types_pair_across_widths_and_names_set_the_order():
    bucket = discovery._bucket
    assert bucket("VARCHAR(16)") == bucket("character varying") == bucket("String") == "text"
    assert bucket("INT") == bucket("bigint") == bucket("Nullable(Int64)") == "integer"
    assert bucket("UInt64") == bucket("UBIGINT") == "unsigned"
    assert bucket("NUMBER(38,0)") == bucket("Decimal(9, 2)") == "decimal"
    apart = ("Float64", "LowCardinality(String)", "UUID", "Date", "Int8", "UInt8", "Bool")
    assert len({bucket(t) for t in apart}) == len(apart) and bucket("JSON") is None
    tables = {m: SimpleNamespace(relation=m) for m in ("orders", "customers")}
    targets = {"integer": [discovery._Target("customers", "id", "customer")]}
    sources = {("orders", c): ("integer", 1) for c in ("amount", "batch_key", "customer_ref")}
    order = [column for _, column, _ in discovery._ordered(sources, targets, tables)]
    assert order == ["customer_ref", "batch_key", "amount"]


def test_check_text_and_trimmed_architect_reply_keep_ranked_advice_and_completeness(pkg):
    report = check_package(pkg, against=pkg, live=False)
    base = dict(
        source_model="orders",
        target_model="members",
        target_column="id",
        entity="member",
        kind="1:N",
        coverage="all_examined",
        namespace="single",
        null_source=0,
        zero_matches=0,
        multiple_matches=0,
        one_match=12,
        rows=12,
    )
    candidates = [
        dict(base, source_column="partial", coverage="partial"),
        dict(base, source_column="uncertain", namespace="ambiguous"),
    ]
    candidates += [dict(base, source_column=f"ref_{i}") for i in range(18)]
    suggestions = dict(total=20, examined=20, skipped=0, blocked=[], candidates=candidates)
    finding = Finding(
        code="bad_value",
        severity="error",
        file="models/members.yml",
        line=2,
        problem="The measure is invalid.",
        fix="Declare a measure.",
    )
    report = report.model_copy(
        update={
            "static": report.static.model_copy(update={"findings": [finding] * 40}),
            "live": report.live.model_copy(update={"suggestions": suggestions}),
        }
    )
    full = render_text(report)
    trimmed = check_reply(report, again="call check again")
    for text in (full, trimmed):
        assert len(text) <= 2000
        assert "Catalog:" in text and "isolated models, 0 entityless models" in text
        assert "Advisory links: 20 candidates" in text and "Compared:" in text
        shown = text.count("  advisory link:")
        assert 0 < shown <= 15
        assert (
            "orders.ref_0 -> members.id (entity=member, 1:N, all_examined, single, "
            "null_source=0, zero_matches=0, one_match=12, multiple_matches=0)" in text
        )
        assert "orders.partial" not in text and "orders.uncertain" not in text
    assert "more in the JSON report" in full
    assert f'"suggestion_offset": {trimmed.count("  advisory link:")}' in trimmed
    assert "findings not shown" in trimmed and "models/members.yml" in trimmed

    candidates[2]["source_column"] = "extra_long_" * 200
    report = report.model_copy(update={"package": "long_name" * 300})
    page = check_reply(report, again="call check again")
    assert "extra_long_" in page and "one_match=12" in page
    assert '"suggestion_offset": 1' in page and len(page) <= 2000
    suggestions.update(candidates=[], truncated=True, total=None, limit=5, examined=0)
    assert "check table access and timeout" in check_reply(report, again="call check again")
