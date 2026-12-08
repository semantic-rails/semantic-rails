"""The smoke tests, with no warehouse: nothing here opens one.

Rules held:
- `load_package(path)` takes a `Path` or a string, gives the revision and facts `load_package_texts`
  gives for the same files, and two loads of one folder are equal.
- A folder with an error raises `PackageInvalid`, whose report holds every finding in
  `static.findings`, `live.ran` false with reason `package_error`, and `compare` and `tests` null.
- With no `connection` argument and no `connection:` map, a run of `query` is `failed`, kind
  `warehouse_error`, code null, with a message, the compiled SQL kept, the routing, and `rows` null
  with reason `failed`.
- With no connection found, `export_contract` (whose default reads column types) reads nothing and
  leaves `data_type` out.
- `export_contract` given a path loads it as `load_package` does, and a path that does not load
  raises `PackageInvalid` as `load_package` does, with the same findings.
- `export_contract(format="metrics")` returns the metric document, the same with the default
  `physical_types`, without it and from a path; its dump is accepted by
  `metric_portability.v2.json`, read from the engine's own package data ("The JSON schema of the
  model ships as `semantic_rails/contracts/metric_portability.v2.json`")."""

from __future__ import annotations

import importlib.resources
import json
import shutil

import pytest

from semantic_rails import PackageInvalid, export_contract, load_package, query

CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"},
}
ENTRY_61 = {
    "measure": "emails_sent",
    "entity": "account",
    "asked_by": "account.plan",
    "used": "user.account",
    "chosen_by": "package_route",
    "ways": [
        {
            "send": "user.account.plan",
            "chain": ["user", "account"],
            "steps": ["own key", "many to one"],
        },
        {
            "send": "campaign.account.plan",
            "chain": ["campaign", "account"],
            "steps": ["own key", "many to one"],
        },
    ],
    "by_name": [],
    "to_set_one": None,
}


def _keys(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from _keys(v)


@pytest.fixture(scope="module")
def pkg(pigeon_load):
    return pigeon_load.package


# ---------------------------------------------------------------- load_package
def test_load_package_reads_the_folder_into_the_same_definitions(pigeon_dir, pkg):
    loaded = load_package(pigeon_dir)
    assert (loaded.name, loaded.revision, loaded.warehouse, loaded.timezone, loaded.findings) == (
        pkg.name,
        pkg.revision,
        pkg.warehouse,
        pkg.timezone,
        pkg.findings,
    )


def test_load_package_takes_a_string_path_too(pigeon_dir):
    assert load_package(str(pigeon_dir)).revision == load_package(pigeon_dir).revision


def test_two_loads_of_the_same_folder_are_equal(pigeon_dir):
    assert load_package(pigeon_dir).model_dump(mode="json") == load_package(pigeon_dir).model_dump(
        mode="json"
    )


def test_a_package_with_an_error_raises_package_invalid_carrying_every_finding(
    pigeon_dir, tmp_path
):
    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    # two faults in two files: a key the model file does not have, and a metric over no definition
    (root / "models" / "users.yml").write_text(
        (root / "models" / "users.yml").read_text(encoding="utf-8") + "colour: blue\n",
        encoding="utf-8",
    )
    (root / "metrics" / "emails.yml").write_text(
        (root / "metrics" / "emails.yml").read_text(encoding="utf-8")
        + "ghost_rate: ghosts / emails_sent\n",
        encoding="utf-8",
    )
    with pytest.raises(PackageInvalid) as info:
        load_package(root)
    report = info.value.report
    files = {f.file for f in report.static.findings if f.severity == "error"}
    assert {"models/users.yml", "metrics/emails.yml"} <= files
    assert (report.live.ran, report.live.reason) == (False, "package_error")
    assert (report.compare, report.tests) == (None, None)


# ---------------------------------------------------------------- no connection found
def test_with_no_connection_found_a_run_is_failed_with_a_warehouse_error_and_keeps_its_sql(pkg):
    out = query(pkg, CALL_61).model_dump(mode="json")
    assert (out["verdict"], out["reason"], out["rows"]) == ("failed", None, None)
    assert (out["warehouse_error"]["kind"], out["warehouse_error"]["code"]) == (
        "warehouse_error",
        None,
    )
    assert out["warehouse_error"]["message"]
    assert isinstance(out["sql"], str) and out["sql"]
    assert out["null_reasons"]["rows"] == "failed"
    assert out["routing"] == [ENTRY_61]


def test_export_contract_with_no_connection_found_reads_nothing_and_has_no_data_type_key(pkg):
    out = export_contract(pkg).model_dump(mode="json")
    assert "data_type" not in set(_keys(out))
    assert out["contract_format_version"] == 1


# ---------------------------------------------------------------- export_contract and a path
# "`export_contract` given a path loads it as `load_package` does, and a path that does not load
# raises `PackageInvalid` as `load_package` does."
@pytest.mark.parametrize("as_text", [False, True], ids=["a Path", "a string"])
def test_export_contract_given_a_path_gives_the_contract_of_the_loaded_package(
    pigeon_dir, pkg, as_text
):
    path = str(pigeon_dir) if as_text else pigeon_dir
    assert export_contract(path, physical_types=False).model_dump(mode="json") == export_contract(
        pkg, physical_types=False
    ).model_dump(mode="json")


def test_export_contract_given_a_path_that_does_not_load_raises_package_invalid_as_load_package_does(
    pigeon_dir, tmp_path
):
    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    (root / "metrics" / "emails.yml").write_text(
        (root / "metrics" / "emails.yml").read_text(encoding="utf-8")
        + "ghost_rate: ghosts / emails_sent\n",
        encoding="utf-8",
    )
    with pytest.raises(PackageInvalid) as exported:
        export_contract(root, physical_types=False)
    with pytest.raises(PackageInvalid) as loaded:
        load_package(root)
    report = exported.value.report
    assert "metrics/emails.yml" in {f.file for f in report.static.findings if f.severity == "error"}
    assert (report.live.ran, report.live.reason) == (False, "package_error")
    assert [(f.code, f.file, f.line) for f in report.static.findings] == [
        (f.code, f.file, f.line) for f in loaded.value.report.static.findings
    ]


# ---------------------------------------------------------------- format="metrics"
def test_format_metrics_gives_the_same_document_whether_or_not_column_types_are_asked_for(
    pkg, pigeon_dir
):
    # Pigeon has no `connection:` map, so with the default `physical_types` no connection is found;
    # the document needs none, and a path gives what the loaded package gives
    from semantic_rails.contracts.model import MetricCatalog

    documents = [
        export_contract(pkg, format="metrics", **kwargs)
        for kwargs in ({}, {"physical_types": False}, {"physical_types": True})
    ]
    documents.append(export_contract(pigeon_dir, format="metrics"))
    assert all(isinstance(d, MetricCatalog) for d in documents)
    dumps = [d.model_dump(mode="json") for d in documents]
    assert dumps[0]["metric_format_version"] == 2
    assert all(d == dumps[0] for d in dumps)


# ---------------------------------------------------------------- the v1 schema
SCHEMA_NAME = "semantic_contract.v1.json"  # schemas/semantic_contract.v1.json


def _find(traversable, name):
    for child in traversable.iterdir():
        if child.is_file() and child.name == name:
            return child
        if child.is_dir():
            found = _find(child, name)
            if found is not None:
                return found
    return None


def test_the_contract_dump_is_accepted_by_the_v1_schema_the_engine_ships(pkg):
    dump = export_contract(pkg, physical_types=False).model_dump(mode="json")
    schema_file = _find(importlib.resources.files("semantic_rails.contracts"), SCHEMA_NAME)
    assert schema_file is not None, (
        f"{SCHEMA_NAME} is not in semantic_rails.contracts' package data"
    )
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(dump, json.loads(schema_file.read_text(encoding="utf-8")))


METRICS_SCHEMA_NAME = "metric_portability.v2.json"


def test_the_metric_document_is_accepted_by_the_v2_schema_the_engine_ships(pkg):
    # "The JSON schema of the model ships as `semantic_rails/contracts/metric_portability.v2.json`"
    dump = export_contract(pkg, format="metrics", physical_types=False).model_dump(mode="json")
    schema_file = _find(importlib.resources.files("semantic_rails.contracts"), METRICS_SCHEMA_NAME)
    assert schema_file is not None, (
        f"{METRICS_SCHEMA_NAME} is not in semantic_rails.contracts' package data"
    )
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(dump, json.loads(schema_file.read_text(encoding="utf-8")))
