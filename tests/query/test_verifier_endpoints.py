"""Endpoint sets compared on the same physical source observations on each warehouse."""

from semantic_rails import check_package

GRAPH = "entities: [account, team]\nlinks:\n  account <-> team: memberships\n"
MODELS = {
    "events": "table: events\nkeys:\n  old_account: foreign account\nmeasures:\n  visits: count()\n",
    "uncertain_events": "table: uncertain_events\nkeys:\n  old_account: foreign account\n",
    "moved_source": "table: old_links\nkeys:\n  account_no: foreign account\n",
    "changing_grain": "table: observations\nkeys:\n  account_no: foreign account\n",
    "accounts": "table: accounts\nkeys:\n  account_no: primary account\n",
    "teams": "table: teams\nkeys:\n  team_no: primary team\n",
    "memberships": "table: old_links\nkeys:\n  account_no: foreign account\n  team_no: foreign team\n",
}
NEW = {
    model: text.replace("old_account", "new_account").replace("old_links", "new_links")
    for model, text in MODELS.items()
}
NEW["changing_grain"] = MODELS["changing_grain"].replace("foreign account", "unique account")
LINK_KEYS = [("account_no", "int"), ("team_no", "int")]
TABLES = {
    "events": (
        [("old_account", "int?"), ("new_account", "int?")],
        [(1, 1), (1, 1), (2, 2), (99, 3), (4, 4), (None, None)],
    ),
    "accounts": ([("account_no", "int")], [(1,), (2,), (3,), (4,), (98,), (98,)]),
    "uncertain_events": ([("old_account", "int"), ("new_account", "int")], [(98, 3)]),
    "observations": ([("account_no", "int")], [(1,), (2,)]),
    "teams": ([("team_no", "int")], [(10,), (20,), (30,)]),
    "old_links": (LINK_KEYS, [(1, 10), (1, 20), (1, 20), (2, 10), (4, 20), (99, 10)]),
    "new_links": (LINK_KEYS, [(1, 10), (1, 30), (2, 10), (2, 10), (3, 20), (4, 99)]),
}


def test_verifier_endpoints_live(verifier_warehouse):
    old = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)
    new = verifier_warehouse.build(graph=GRAPH, models=NEW, tables={})
    options = dict(
        against=old,
        connection=verifier_warehouse.connection,
        only=[],
        full=True,
        snapshot_id="load-3",
    )

    def compare(**overrides):
        report = check_package(new, **(options | overrides))
        return {entry["selector"]: entry for entry in report.compare.data}

    evidence = compare()
    direct, members = (evidence["events -> " + s] for s in ("account", "any(team)"))
    assert direct["status"] == members["status"] == "observed", (direct, members)
    for counter, expected in {
        "source_rows": (6, 6),
        "agreed": (4, 1),
        "observed_endpoint_disagreements": (0, 2),
        "baseline_only": (0, 1),
        "candidate_only": (1, 1),
        "neither": (1, 1),
    }.items():
        assert (direct[counter], members[counter]) == expected, counter
    assert direct["strict_coverage_improvement"] and not members["strict_coverage_improvement"]
    assert direct["tested_scope"] == "complete" and direct["snapshot_id"] == "load-3"
    assert direct["source_grain"] == "physical_source_row"
    for source in ("moved_source", "changing_grain"):
        held = evidence[f"{source} -> account"]
        assert held["status"] == "not_comparable" and "source_rows" not in held
    uncertain = evidence["uncertain_events -> account"]
    assert uncertain["candidate_only"] == uncertain["indeterminate_source_rows"] == 1
    assert not uncertain["strict_coverage_improvement"]
    bounded = compare(full=False, max_rows=3)["events -> any(team)"]
    assert bounded["tested_scope"] == "bounded" and bounded["source_rows"] == 3
    assert "strict_coverage_improvement" not in bounded
    fits = compare(full=False)["events -> account"]  # every row is read without `full`
    assert fits["tested_scope"] == "complete" and fits["strict_coverage_improvement"]
    assert "accounts -> account" not in evidence  # an unchanged route is not read
    assert all(x["status"] == "not_comparable" for x in compare(snapshot_id=None).values())
