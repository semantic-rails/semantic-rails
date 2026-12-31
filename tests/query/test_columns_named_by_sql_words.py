"""A column may be named by any word of SQL, and `profile` reads it as itself. The words are the ones
that the warehouse itself lists, so a version that adds one is tested with it."""

from __future__ import annotations

import pytest

from semantic_rails import profile

LISTED = {
    "duckdb": "SELECT DISTINCT keyword_name FROM duckdb_keywords()",
    "postgres": "SELECT word FROM pg_get_keywords()",
}


@pytest.mark.parametrize("verifier_warehouse", list(LISTED), indirect=True)
def test_profile_reads_a_column_named_by_any_word(verifier_warehouse):
    words = [word for (word,) in verifier_warehouse.run(LISTED[verifier_warehouse.name])]
    assert len(words) > 400
    tables = {}
    for start in range(0, len(words), 100):
        columns = [(f'"{word}"', "int?") for word in words[start : start + 100]]
        tables[f"words_{start}"] = (columns, [[7] * len(columns), [None] * len(columns)])
    shop = verifier_warehouse.build(graph="entities: [word]\n", models={}, tables=tables)
    for table, (columns, _) in tables.items():
        seen = profile(shop, table, connection=verifier_warehouse.connection)
        assert seen.status == "ok", seen.warehouse_error
        read = {c.name: (c.blank, [(v.value, v.count) for v in c.values]) for c in seen.columns}
        assert read == {name.strip('"'): (1, [(7, 1)]) for name, _ in columns}
