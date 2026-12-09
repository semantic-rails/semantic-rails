"""Owners and labels in a reply: a key is written only when it has a value.

- A record with no owner and no label dumps exactly the keys it had before those keys existed, in
  the same order, so a reader that takes no other key still reads it.
- A record with one dumps that key, after the others.
- A dump with the keys left out and one with them null both read back as null.
"""

from __future__ import annotations

import pytest

from semantic_rails.findings import Finding
from semantic_rails.reports import CatalogEntry
from semantic_rails.result import DefinitionUsed

DEFINITION = {"name": "emails_sent", "kind": "measure", "expr": "count()", "internal": False}
FINDING = {
    "code": "unknown_key",
    "severity": "error",
    "file": "models/users.yml",
    "line": 3,
    "problem": "A key the format does not have.",
    "fix": "remove it",
}
ENTRY = {"name": "status", "kind": "dimension", "description": None, "tags": [], "cannot_reach": []}
RECORDS = [(DefinitionUsed, DEFINITION), (Finding, FINDING), (CatalogEntry, ENTRY)]
IDS = ["definition", "finding", "catalog entry"]


@pytest.mark.parametrize(("shape", "written"), RECORDS, ids=IDS)
def test_a_record_with_no_owner_dumps_the_keys_it_had_before(shape, written):
    dumped = shape.model_validate(written).model_dump(mode="json")
    assert dumped == written and list(dumped) == list(written)


@pytest.mark.parametrize(("shape", "written"), RECORDS, ids=IDS)
def test_an_owner_that_is_set_is_written_after_the_other_keys(shape, written):
    record = shape.model_validate({**written, "technical_owner": "data-team"})
    dumped = record.model_dump(mode="json")
    assert list(dumped) == [*written, "technical_owner"]
    assert dumped["technical_owner"] == "data-team"
    assert shape.model_validate(dumped) == record


@pytest.mark.parametrize(("shape", "written"), RECORDS, ids=IDS)
def test_a_key_left_out_and_a_null_key_both_read_back_as_null(shape, written):
    left_out = shape.model_validate(written)
    assert left_out == shape.model_validate({**written, "technical_owner": None})
    assert left_out.technical_owner is None


def test_the_json_text_of_a_record_leaves_an_unset_key_out_too():
    assert "owner" not in DefinitionUsed.model_validate(DEFINITION).model_dump_json()
