"""Positive and negative evidence for advisory mappings, on each supported test warehouse."""

from semantic_rails import _link_suggestions as suggestions
from semantic_rails import check_package


def test_verifier_candidates_live(verifier_warehouse, monkeypatch):
    warehouse = verifier_warehouse
    entities = ["card", "permit", "missing", "invalid", "empty", "scan"]
    models = {"scans": "table: scans\nkeys:\n  linked: foreign card\n"}
    models["scan_alias"] = "table: scans\nkeys:\n  linked: primary scan\n"
    fields = ["choice", "distinct_code", "partial_code", "nullable_code", "unknown_code", "linked"]
    tables = {
        "scans": (
            [(f, "int?") for f in fields] + [("text_code", "text")],
            [
                (1, 1, 1, 3, 80, 1, "1"),
                (1, 2, 1, 2, 80, 1, "1"),
                (1, 3, 99, None, 80, 2, "2"),
                (1, 4, None, 4, 80, 2, "2"),
            ],
        )
    }
    keys = {
        "cards": ("card", [1, 2, 3, 4]),
        "permits": ("permit", [1]),
        "blank_codes": ("missing", [1, None]),
        "bad_codes": ("invalid", [1, 55, 55]),
        "empty_codes": ("empty", []),
    }
    for name, (entity, values) in keys.items():
        models[name] = f"table: {name}\nkeys:\n  id: primary {entity}\n"
        tables[name] = ([("id", "int?")], [(v,) for v in values])
    models["card_history"] = (
        "table: card_history\nkeys:\n  id: unique card\nvalid: [begins, ends]\n"
    )
    tables["card_history"] = (
        [("id", "int?"), ("begins", "date?"), ("ends", "date?")],
        [(1, None, "2000-01-01"), (1, "2000-01-01", None)],
    )
    package = warehouse.build(
        graph=f"entities: [{', '.join(entities)}]", models=models, tables=tables
    )
    options = dict(connection=warehouse.connection, only=[], models=["scans"])
    assert check_package(package, **options).live.suggestions is None

    def discover(**bounds):
        return check_package(package, suggest_links=True, **options, **bounds).live.suggestions

    found = discover()
    assert (
        found["advisory"] and not found["truncated"] and found["examined"] == found["total"] == 30
    )
    candidates = {(c["source_column"], c["target_model"]): c for c in found["candidates"]}
    assert {col for col, _ in candidates} == {
        "choice",
        "distinct_code",
        "partial_code",
        "nullable_code",
    }
    assert {model for _, model in candidates} == {"cards", "permits", "card_history"}
    assert all(c["advisory"] for c in candidates.values())
    choice = candidates["choice", "cards"]
    assert (choice["kind"], choice["namespace"], choice["entities"]) == (
        "1:N",
        "ambiguous",
        ["card", "permit"],
    )
    assert (choice["rows"], choice["distinct_source"], choice["target_rows"]) == (4, 1, 4)
    assert candidates["choice", "card_history"]["target_rows"] == 1
    partial = candidates["partial_code", "cards"]
    assert [
        partial[k] for k in ("null_source", "zero_matches", "one_match", "multiple_matches")
    ] == [1, 1, 2, 0]
    assert partial["coverage"] == "partial"
    assert candidates["distinct_code", "cards"]["kind"] == "unique"
    assert candidates["nullable_code", "cards"]["kind"] == "unverified"
    assert candidates["nullable_code", "cards"]["namespace"] == "single"
    bounded = discover(max_rows=2)["candidates"]
    assert all(c["tested_scope"] == "bounded" and c["kind"] != "unique" for c in bounded)
    assert "cards" not in {c["target_model"] for c in bounded}

    monkeypatch.setattr(suggestions, "PAIR_LIMIT", 3)
    prefix = discover()
    assert prefix["examined"] == 3 < prefix["total"] and prefix["truncated"]
    assert prefix["candidates"] and all(
        c["namespace"] == "unverified" for c in prefix["candidates"]
    )
    assert discover() == prefix
    assert any(c["target_model"] == "card_history" for c in prefix["candidates"])
    warehouse.run(f"INSERT INTO {warehouse.schema}.card_history VALUES (NULL, NULL, '2000-01-01')")
    assert not any(c["target_model"] == "card_history" for c in discover()["candidates"])
