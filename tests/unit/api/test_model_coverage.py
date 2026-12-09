"""The model's literal date is part of its revision and compiles for every warehouse."""

from typing import get_args

import pytest

from semantic_rails import CallerView, query
from semantic_rails.loader import load_package_texts
from semantic_rails.shapes import Warehouse


def package_texts(warehouse, declaration):
    return {
        "package.yml": f"package: parcels\nwarehouse: {warehouse}\nschema: parcels\n",
        "graph.yml": "entities: []",
        "models/events.yml": f"""table: events
{declaration}
clocks: [sent]
measures:
  parcels: {{is: "sum(units) where units > 0", empty: zero}}
""",
    }


@pytest.mark.parametrize("warehouse", get_args(Warehouse))
def test_declared_coverage_fill_and_filtered_daily_average_compile(warehouse):
    package = load_package_texts(package_texts(warehouse, "as_of: 2026-10-17")).package
    result = query(
        package,
        {
            "metrics": [{"daily": "avg(parcels per day)"}],
            "time": {
                "from": "2026-09",
                "to": "2026-11",
                "grain": "month",
                "fill": "zero",
                "now": "2026-12-31",
            },
        },
        dry_run=True,
    )
    assert result.verdict == "composed", result.message
    assert "2026-10-17" in result.sql
    assert str(result.time.measures[0].declared_through) == "2026-10-17"
    assert result.time.data_through is None
    assert result.time.as_of is None


def test_as_of_date_is_validated_and_changes_the_revision():
    def load(declaration):
        return load_package_texts(package_texts("duckdb", declaration))

    before = load("").package.revision
    assert before == "b7d45ccf7360"  # the package's revision before as_of was supported
    after = load("as_of: 2026-01-24").package.revision
    assert before != after == load("as_of: '2026-01-24'").package.revision
    for invalid in ("missing_column", "'2026-02-30'", "2026"):
        result = load("as_of: " + invalid)
        assert result.package is None
        assert any(f.code == "bad_value" and "YYYY-MM-DD" in f.fix for f in result.findings)


def test_as_of_provenance_on_a_composition_and_a_restricted_view():
    package = load_package_texts(package_texts("duckdb", "as_of: 2026-10-17")).package
    call = {"metrics": [{"twice": "parcels + parcels"}]}
    full = query(package, call, dry_run=True)
    assert [(m.measure, m.coverage_model) for m in full.time.measures] == [("parcels", "events")]
    view = query(package, call, dry_run=True, caller_view=CallerView(sees_sql=False))
    assert str(view.time.as_of) == "2026-10-17"
    assert "coverage_model" not in view.time.measures[0].model_dump()
    assert view.null_reasons["time.measures[].coverage_model"] == "withheld_from_caller"
