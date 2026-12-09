"""Positive and negative evidence for advisory mappings, on each supported test warehouse."""

from semantic_rails import check_package


def test_verifier_candidates_live(verifier_warehouse):
    warehouse = verifier_warehouse
    entities = ["card", "permit", "missing", "invalid", "empty", "scan", "tag"]
    models = {"scans": "table: scans\nkeys:\n  linked: foreign card\n"}
    models["scan_alias"] = "table: scans\nkeys:\n  linked: primary scan\n"
    fields = ["choice", "distinct_code", "permit_no", "nullable_code", "unknown_code", "linked"]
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
        tables[name] = ([("id", "bigint?")], [(v,) for v in values])  # wider than its sources
    models["tags"] = "table: tags\nkeys:\n  id: primary tag\n"
    tables["tags"] = ([("id", "code")], [("1",), ("2",)])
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
        chosen = {"suggest_links": True} | options | bounds
        return check_package(package, **chosen).live.suggestions

    found = discover()
    assert found["advisory"] and not found["truncated"]
    # A target with a blank, a repeated or no key is compared with no column and uses no cap.
    assert (found["examined"], found["skipped"], found["total"]) == (16, 15, 31)
    flaws = dict(blank_codes="blank_keys", bad_codes="repeated_keys", empty_codes="empty")
    assert {b["model"]: b["reason"] for b in found["blocked"]} == flaws
    candidates = {(c["source_column"], c["target_model"]): c for c in found["candidates"]}
    order = list(dict.fromkeys(c["source_column"] for c in found["candidates"]))
    assert (order[0], order[-1]) == ("permit_no", "choice")  # named for the entity; not key-like
    assert {col for col, _ in candidates} == {*fields[:4], "text_code"}
    assert {model for _, model in candidates} == {"cards", "permits", "card_history", "tags"}
    assert candidates["text_code", "tags"]["kind"] == "1:N"  # text of two widths
    assert all(c["advisory"] for c in candidates.values())
    choice = candidates["choice", "cards"]
    assert (choice["kind"], choice["namespace"], choice["entities"]) == (
        "1:N",
        "ambiguous",
        ["card", "permit"],
    )
    assert (choice["rows"], choice["distinct_source"], choice["target_rows"]) == (4, 1, 4)
    assert candidates["choice", "card_history"]["target_rows"] == 1
    partial = candidates["permit_no", "cards"]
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

    prefix = discover(suggest_links=1)  # the column named after the entity comes first
    assert prefix["examined"] == prefix["limit"] == 1 < prefix["total"] and prefix["truncated"]
    [first] = prefix["candidates"]
    assert (first["source_column"], first["target_model"]) == ("permit_no", "permits")
    assert first["namespace"] == "unverified"
    # Without narrowing, the first comparison went to permit_no. Put the whole budget on
    # choice, a lower-priority source, and evaluate ambiguity against every compatible target.
    first = discover(source_column="choice", suggest_links=1)
    assert (first["examined"], first["total"], first["truncated"]) == (1, 6, True)
    assert [(c["source_column"], c["namespace"]) for c in first["candidates"]] == [
        ("choice", "unverified")
    ]
    chosen = discover(source_column="choice")
    assert (chosen["examined"], chosen["skipped"], chosen["total"], chosen["truncated"]) == (
        3,
        3,
        6,
        False,
    )
    assert chosen["candidates"] == [
        c for c in found["candidates"] if c["source_column"] == "choice"
    ]
    # A declared key is still bound, including under an alias of the same physical table.
    assert discover(source_column="linked")["total"] == 0
    warehouse.run(f"INSERT INTO {warehouse.schema}.card_history VALUES (NULL, NULL, '2000-01-01')")
    after = discover()
    assert not any(c["target_model"] == "card_history" for c in after["candidates"])
    assert "card_history" in {b["model"] for b in after["blocked"]}
