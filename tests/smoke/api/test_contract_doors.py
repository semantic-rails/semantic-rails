"""The public API: the contract repositories' door, `semantic_rails.contracts` (the smoke tests: it
reads the package folder and the engine's own package data).

Rules held:
- The v1 schema keeps "the adapter-owned `binding`": the door's contract with an adapter's `binding`
  beside `semantic` is still accepted by the schema `load_contract` reads.
- "`diff_semantic_contract` stays in `semantic_rails.contracts` for 0.4.0 and takes a package folder
  ... Where the current side carries no types it compares none and says so in its notes
  (`TYPE_NOT_COMPARED`), as now. `semantic_contract_fingerprint` leaves `__all__`". The package's
  `__all__` holds the six names and not the fingerprint. On Pigeon, which names no connection (so
  the current side carries no types): the contract the door gives compared with itself is no drift;
  the same contract with one column taken out of a row is listed in `drift`; the same contract with
  a `data_type` on every column is no drift, and its notes say `TYPE_NOT_COMPARED`.
- "`load_contract`, `contract_path` and `load_contract_fixture` stay, with
  `semantic_contract.v1.json` (the same `$id` and `$defs.semantic`) and `validation_report.v1.json`
  (the same bytes)." `contract_path` names a file that exists for each of the two, `load_contract`
  gives its JSON, the v1 schema has its `$id` and `$defs.semantic` and is the one the engine ships,
  and the contract `export_semantic_contract` gives is accepted by it.

- Each is called with the file's name as its one argument (`"semantic_contract.v1.json"`,
  `"metric_portability.v1.json"`), and, if that is refused, with the name less `.json`, then less its version
  as well. The first form taken is the one read.
- `contract_path` gives a path (a `str` or a `Path`) to the file; `load_contract` and `load_contract_fixture`
  give the file's JSON as a `dict`. The fixture's keys are read at its top level."""

from __future__ import annotations

import importlib.resources
import json
import pathlib
import shutil

import pytest

from semantic_rails import PackageInvalid, export_contract, load_package

pytestmark = pytest.mark.smoke

CONTRACT_SCHEMA = "semantic_contract.v1.json"
REPORT_SCHEMA = "validation_report.v1.json"
CORPUS = "metric_portability.v1.json"
BINDING = {
    "kind": "dbt",
    "binding_version": 1,
    "packages": [],
}  # an adapter's half (readings above)


def _door(function, name: str):
    """Call one of the three names that "stay" with a file's name, in the forms the readings above take."""
    forms = [name, name.removesuffix(".json"), name.removesuffix(".json").rsplit(".v", 1)[0]]
    last = None
    for form in dict.fromkeys(forms):
        try:
            return function(form)
        except (TypeError, LookupError, ValueError, OSError) as error:
            last = error
    raise AssertionError(f"{function.__name__} took none of {forms}: {last!r}")


def _plain(value) -> bool:
    """A value made only of dict, list, str, int, float, bool and None."""
    if isinstance(value, dict):
        return type(value) is dict and all(
            isinstance(k, str) and _plain(v) for k, v in value.items()
        )
    if isinstance(value, list):
        return type(value) is list and all(_plain(v) for v in value)
    return value is None or type(value) in (str, int, float, bool)


def _find(traversable, name):
    for child in traversable.iterdir():
        if child.is_file() and child.name == name:
            return child
        if child.is_dir():
            found = _find(child, name)
            if found is not None:
                return found
    return None


# ---------------------------------------------------------------- the two exports
def test_export_semantic_contract_returns_a_plain_dict_equal_to_the_contracts_dump(pigeon_dir):
    from semantic_rails.contracts import export_semantic_contract

    out = export_semantic_contract(pigeon_dir)
    assert type(out) is dict and _plain(out)
    assert out == export_contract(pigeon_dir).model_dump(mode="json")


def test_export_metric_portability_returns_a_plain_dict_equal_to_the_metric_documents_dump(
    pigeon_dir,
):
    from semantic_rails.contracts import export_metric_portability

    out = export_metric_portability(pigeon_dir)
    assert type(out) is dict and _plain(out)
    assert out == export_contract(pigeon_dir, format="metrics").model_dump(mode="json")
    assert out["metric_format_version"] == 2


def test_the_two_exports_take_a_string_path_as_well(pigeon_dir):
    from semantic_rails.contracts import export_metric_portability, export_semantic_contract

    assert export_semantic_contract(str(pigeon_dir)) == export_semantic_contract(pigeon_dir)
    assert export_metric_portability(str(pigeon_dir)) == export_metric_portability(pigeon_dir)


def test_export_semantic_contract_given_a_loaded_package_is_the_dump_of_its_contract(pigeon_dir):
    # "The same function as `export_contract`"; the reviewer's note, "for a path and a `Package`"
    from semantic_rails.contracts import export_semantic_contract

    package = load_package(pigeon_dir)
    out = export_semantic_contract(package)
    assert type(out) is dict and _plain(out)
    assert (
        out
        == export_contract(package).model_dump(mode="json")
        == export_semantic_contract(pigeon_dir)
    )


def test_export_semantic_contract_of_a_path_that_does_not_load_raises_package_invalid(
    pigeon_dir, tmp_path
):
    # "A path that does not load raises `PackageInvalid` as `load_package` does"; the door is the
    # dump of `export_contract(path)`
    from semantic_rails.contracts import export_semantic_contract

    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    (root / "graph.yml").write_text("entities: [account\n", encoding="utf-8")
    with pytest.raises(PackageInvalid) as exported:
        export_semantic_contract(root)
    with pytest.raises(PackageInvalid) as loaded:
        load_package(root)
    assert exported.value.report.static.findings == loaded.value.report.static.findings


# ---------------------------------------------------------------- the schemas that stay
@pytest.mark.parametrize("name", [CONTRACT_SCHEMA, REPORT_SCHEMA])
def test_contract_path_names_a_file_that_load_contract_reads(name):
    from semantic_rails.contracts import contract_path, load_contract

    path = pathlib.Path(_door(contract_path, name))
    assert path.is_file(), path
    assert path.name == name
    loaded = _door(load_contract, name)
    assert type(loaded) is dict
    assert loaded == json.loads(path.read_text(encoding="utf-8"))


def test_the_v1_contract_schema_keeps_its_id_and_its_semantic_definition():
    from semantic_rails.contracts import contract_path, load_contract

    schema = _door(load_contract, CONTRACT_SCHEMA)
    assert isinstance(schema.get("$id"), str) and schema["$id"]
    assert isinstance(schema.get("$defs", {}).get("semantic"), dict)
    shipped = _find(importlib.resources.files("semantic_rails.contracts"), CONTRACT_SCHEMA)
    assert shipped is not None
    assert json.loads(shipped.read_text(encoding="utf-8")) == schema
    assert pathlib.Path(_door(contract_path, CONTRACT_SCHEMA)).read_bytes() == shipped.read_bytes()


def test_the_contract_export_semantic_contract_gives_is_accepted_by_the_schema_load_contract_reads(
    pigeon_dir,
):
    from semantic_rails.contracts import export_semantic_contract, load_contract

    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(export_semantic_contract(pigeon_dir), _door(load_contract, CONTRACT_SCHEMA))


def test_the_v1_schema_accepts_the_contract_with_an_adapters_binding(pigeon_dir):
    # "`schemas/semantic_contract.v1.json` ... the adapter-owned `binding`. No field is added,
    # removed or renamed"; the reviewer's note: "the v1 schema accepting an adapter's `binding`
    # (held only by the two repositories)"
    from semantic_rails.contracts import export_semantic_contract, load_contract

    jsonschema = pytest.importorskip("jsonschema")
    out = export_semantic_contract(pigeon_dir)
    assert "binding" not in out  # the engine never writes the adapter's half
    jsonschema.validate(dict(out, binding=BINDING), _door(load_contract, CONTRACT_SCHEMA))


# ---------------------------------------------------------------- the names
def test_the_contract_names_all_holds_the_five_names_and_not_the_fingerprint():
    # "`diff_semantic_contract` stays in `semantic_rails.contracts` ...
    # `semantic_contract_fingerprint` leaves `__all__`"; the five names
    import semantic_rails.contracts as contracts

    names = set(contracts.__all__)
    assert {
        "export_semantic_contract",
        "export_metric_portability",
        "load_contract",
        "contract_path",
        "load_contract_fixture",
    } <= names
    assert "semantic_contract_fingerprint" not in names


def _note_codes(report: dict) -> str:
    return json.dumps(report.get("notes"))


# ---------------------------------------------------------------- the corpus
@pytest.fixture(scope="module")
def corpus():
    from semantic_rails.contracts import load_contract_fixture

    fixture = _door(load_contract_fixture, CORPUS)
    assert type(fixture) is dict
    return fixture


def test_the_corpus_is_issued_again_for_the_0_4_0_package_portable_customers(corpus):
    assert corpus["package_id"] == "portable_customers"
    assert corpus["namespace"] == "portable_customers"
    assert corpus["expected_metric_ids"] == ["metric.customer_count"]


def test_the_corpus_holds_the_three_files_of_its_package_as_text_in_place_of_framework_input(
    corpus,
):
    assert "framework_input" not in corpus
    files = corpus["package_files"]
    assert isinstance(files, dict)
    assert all(
        isinstance(path, str) and isinstance(text, str) and text for path, text in files.items()
    )
    assert sorted(pathlib.PurePosixPath(path).as_posix() for path in files) == [
        "graph.yml",
        "models/customers.yml",
        "package.yml",
    ]


def test_the_corpus_expects_the_value_3(corpus):
    # "The corpus's `expected_value` is 3"
    assert corpus["expected_value"] == 3


def test_the_corpus_package_loads_and_its_metric_document_holds_the_expected_ids(corpus, tmp_path):
    from semantic_rails.contracts import export_metric_portability

    root = tmp_path / "portable_customers"
    for path, text in corpus["package_files"].items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    package = load_package(root)
    assert package.name == corpus["package_id"]
    document = export_metric_portability(root)
    assert (document["package"]["id"], document["package"]["namespace"]) == (
        corpus["package_id"],
        corpus["namespace"],
    )
    # The one measure `customer_count`, so the document's ids are the expected ids exactly
    assert [row["id"] for row in document["metrics"]] == corpus["expected_metric_ids"]
    assert [(row["name"], row["kind"]) for row in document["metrics"]] == [
        ("customer_count", "measure")
    ]
