"""The typed result: the shapes of reports.py (Catalog, Values, CheckReport, Profile) and
PackageInvalid.

- the values example; as_of is "now" or null.
- PackageInvalid carries one report, and its message is render_text(report).
- the check item example; a subject's `entity` only on route_divergence; each check's examples dump
  only the keys that check gives (key_orphans' member_key included); the nine check names, six
  statuses and five reasons; live.reason's four values. A sixth reason, `clock_not_a_date`, joins
  the five and the model's `Literal`.
- Pigeon's check report, clean and with faults, validates and dumps back equal (snapshots:
  snapshot_grain and snapshot_gaps, with their closing days).
- TestsSummary's "pass" is read by its alias.
- Profile's "schema" by its alias; Pigeon's profile validates."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from semantic_rails import render_text
from semantic_rails.refusal import NotPermitted
from semantic_rails.reports import (
    Catalog,
    CatalogEntry,
    CheckExample,
    CheckItem,
    CheckLive,
    CheckReport,
    CheckSubject,
    ListRefusal,
    MeasureEntry,
    PackageInvalid,
    Profile,
    TestsSummary,
    Values,
)

MODELS = {"Catalog": Catalog, "Values": Values, "CheckReport": CheckReport, "Profile": Profile}


def ordered(value) -> str:
    return json.dumps(value, ensure_ascii=False)


# The keys it adds to an entry, by kind
ADDED_KEYS = {"measure": ("dimensions",), "metric": ("dimensions", "clocks")}
COMMON = ["name", "kind", "description", "tags", "cannot_reach"]  # Less `caveat`
METRIC_ENTRY = {
    "name": "delivery_rate",
    "kind": "metric",
    "description": None,
    "tags": [],
    "dimensions": [
        "account.account_name",
        "account.plan",
        "account.region",
        "billing.country",
        "billing.role",
        "campaign.campaign_name",
        "campaign.channel",
        "owner.country",
        "owner.role",
        "status",
        "user.country",
        "user.role",
    ],
    "clocks": ["sent_at"],
    "cannot_reach": [],
}


def as_drawn(catalog: dict) -> dict:
    out = dict(catalog)
    out["entries"] = [
        {k: v for k, v in e.items() if k not in ADDED_KEYS.get(e["kind"], ())}
        for e in catalog["entries"]
    ]
    return out


def same_catalog(dump: dict, j: dict) -> bool:
    return dump == j and ordered(as_drawn(dump)) == ordered(as_drawn(j))


# ----------------------------------------------------------------
def test_the_catalog_example_dumps_back_equal_key_for_key_and_in_order(ex):
    # Every value comes back.
    j = ex.catalog_1_3()
    assert same_catalog(Catalog.model_validate(j).model_dump(mode="json"), j)


def test_the_values_example_dumps_back_equal_key_for_key_and_in_order(ex):
    j = ex.values_1_4()
    assert ordered(Values.model_validate(j).model_dump(mode="json")) == ordered(j)


def test_the_check_item_example_dumps_back_equal_key_for_key_and_in_order(ex):
    j = ex.check_item_5_3()
    assert ordered(CheckItem.model_validate(j).model_dump(mode="json")) == ordered(j)


@pytest.mark.parametrize(
    "name",
    [
        "catalog 1.3",
        "values 1.4",
        "check report pigeon",
        "check report faulted",
        "check report package invalid",
        "profile table",
        "profile listing",
    ],
)
def test_every_report_built_from_the_reference_validates_and_dumps_back_equal(report_json, name):
    kind, j = report_json(name)
    dump = MODELS[kind].model_validate(j).model_dump(mode="json")
    if kind == "Catalog":
        assert same_catalog(dump, j)
    else:
        assert ordered(dump) == ordered(j)


# ---------------------------------------------------------------- the catalog
def test_a_measure_entry_is_a_measure_entry_with_class_by_its_alias_and_its_drawn_keys_in_order(ex):
    c = Catalog.model_validate(ex.catalog_1_3())
    assert isinstance(c.entries[0], MeasureEntry)
    keys = list(c.model_dump(mode="json")["entries"][0])
    assert [k for k in keys if k != "dimensions"] == [
        "name",
        "kind",
        "description",
        "tags",
        "class",
        "allows",
        "may_be_added_up",
        "clocks",
        "entities",
        "cannot_reach",
    ]
    assert keys.count("dimensions") == 1


def test_a_measures_entry_carries_its_dimensions_as_a_list_of_names(ex):
    # "A measure's entry gains `dimensions: list[str]`"
    j = ex.catalog_1_3()
    entry = Catalog.model_validate(j).model_dump(mode="json")["entries"][0]
    assert entry["dimensions"] == j["entries"][0]["dimensions"]
    j["entries"][0]["dimensions"] = "status"
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


@pytest.mark.parametrize("kind", ["dimension", "attribute", "entity", "role", "clock"])
def test_an_entry_of_any_of_the_other_five_kinds_dumps_the_five_common_fields_only(ex, kind):
    # "The entries of the other six kinds carry the six common fields only".
    j = ex.catalog_1_3()
    j["entries"] = [
        {"name": "account.plan", "kind": kind, "description": None, "tags": [], "cannot_reach": []}
    ]
    c = Catalog.model_validate(j)
    assert isinstance(c.entries[0], CatalogEntry)
    assert list(c.model_dump(mode="json")["entries"][0]) == COMMON


def test_a_metrics_entry_carries_dimensions_and_clocks_beside_the_common_fields(ex):
    # "A metric's entry gains `dimensions: list[str]` and `clocks: list[str]`"
    j = ex.catalog_1_3()
    j["entries"] = [dict(METRIC_ENTRY)]
    entry = Catalog.model_validate(j).model_dump(mode="json")["entries"][0]
    assert entry == METRIC_ENTRY
    assert [k for k in entry if k not in ADDED_KEYS["metric"]] == COMMON


@pytest.mark.parametrize("key", ["dimensions", "clocks"])
def test_a_metrics_dimensions_and_clocks_are_lists_of_names(ex, key):
    j = ex.catalog_1_3()
    j["entries"] = [{**METRIC_ENTRY, key: "sent_at"}]
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


@pytest.mark.parametrize("kind", ["dimension", "attribute", "entity", "role", "clock"])
@pytest.mark.parametrize("key", ["dimensions", "clocks"])
def test_an_entry_of_the_other_five_kinds_takes_no_dimensions_and_no_clocks(ex, kind, key):
    # "The other five kinds are unchanged"
    j = ex.catalog_1_3()
    j["entries"] = [
        {
            "name": "account.plan",
            "kind": kind,
            "description": None,
            "tags": [],
            key: [],
            "cannot_reach": [],
        }
    ]
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


def test_an_entry_of_another_kind_with_a_measure_field_is_refused(ex):
    j = ex.catalog_1_3()
    j["entries"] = [{**METRIC_ENTRY, "class": "intensive"}]
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


def test_a_catalog_kind_outside_the_seven_is_refused(ex):
    j = ex.catalog_1_3()
    j["entries"] = [
        {"name": "accounts", "kind": "model", "description": None, "tags": [], "cannot_reach": []}
    ]
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


@pytest.mark.parametrize(
    "kind", ["measure", "metric", "dimension", "attribute", "entity", "role", "clock"]
)
def test_no_catalog_entry_takes_a_caveat(ex, kind):
    # "No `Catalog` entry has a caveat"
    j = ex.catalog_1_3()
    if kind == "metric":
        j["entries"] = [dict(METRIC_ENTRY)]
    elif kind != "measure":
        j["entries"] = [
            {
                "name": "account.plan",
                "kind": kind,
                "description": None,
                "tags": [],
                "cannot_reach": [],
            }
        ]
    Catalog.model_validate(j)  # the entry itself is sound
    j["entries"][0]["caveat"] = None
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


@pytest.mark.parametrize(
    "cls", ["event_count", "additive_flow", "snapshot", "intensive", "distinct", "non_additive"]
)
def test_a_measure_entry_class_is_one_of_the_references_six(ex, cls):
    j = ex.catalog_1_3()
    j["entries"][0]["class"] = cls
    assert Catalog.model_validate(j).entries[0].class_ == cls


@pytest.mark.parametrize("cls", ["additive", "count", "balance"])
def test_a_measure_entry_class_outside_the_six_is_refused(ex, cls):
    j = ex.catalog_1_3()
    j["entries"][0]["class"] = cls
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


def test_a_measure_entry_class_is_read_by_its_alias_only(ex):
    j = ex.catalog_1_3()
    j["entries"][0]["class_"] = j["entries"][0].pop("class")
    with pytest.raises(ValidationError):
        Catalog.model_validate(j)


@pytest.mark.parametrize(
    "code",
    [
        "unknown_kind",
        "not_defined",
        "not_an_attribute",
        "two_baselines",
        "baseline_invalid",
        "base_ref_not_found",
        "not_permitted",
        "unsupported",
    ],
)
def test_each_list_refusal_code_is_accepted(code):
    assert ListRefusal.model_validate({"code": code, "message": "m", "fix": "f"}).code == code


def test_a_list_refusal_code_outside_the_eight_is_refused():
    with pytest.raises(ValidationError):
        ListRefusal.model_validate({"code": "not_found", "message": "m", "fix": "f"})


# "`ListRefusal` gains one field, `not_permitted: NotPermitted | None = None`, the object a query
# refusal carries".
NOT_PERMITTED = {
    "cause": "cannot_reach",
    "entity": "user",
    "names": ["account.plan"],
    "fix": "<fix>",
}
REFUSED_PAGE = {
    "name": "account.plan",
    "count_of": None,
    "as_of": None,
    "values": [],
    "total": 0,
    "offset": 0,
    "limit": 50,
    "warehouse_error": None,
    "refusal": {
        "code": "not_permitted",
        "message": "<message>",
        "fix": "<fix>",
        "not_permitted": NOT_PERMITTED,
    },
}


def test_a_list_refusal_written_without_not_permitted_has_it_null():
    refusal = ListRefusal.model_validate({"code": "not_defined", "message": "m", "fix": "f"})
    assert refusal.not_permitted is None
    assert refusal.model_dump(mode="json") == {
        "code": "not_defined",
        "message": "m",
        "fix": "f",
        "not_permitted": None,
    }


def test_a_list_refusal_carries_the_object_a_query_refusal_carries():
    refusal = ListRefusal.model_validate(REFUSED_PAGE["refusal"])
    assert isinstance(refusal.not_permitted, NotPermitted)
    assert refusal.not_permitted == NotPermitted.model_validate(NOT_PERMITTED)
    assert refusal.model_dump(mode="json")["not_permitted"] == NOT_PERMITTED


def test_a_list_refusals_not_permitted_object_is_closed_like_the_querys():
    with pytest.raises(ValidationError):
        ListRefusal.model_validate(
            {
                "code": "not_permitted",
                "message": "m",
                "fix": "f",
                "not_permitted": dict(NOT_PERMITTED, cause="row_condition"),
            }
        )


def test_a_values_page_refused_for_the_callers_view_dumps_back_equal():
    # "`values` empty, `total` 0"; `count_of` is "null on a refusal"
    assert Values.model_validate(REFUSED_PAGE).model_dump(mode="json") == REFUSED_PAGE


# ---------------------------------------------------------------- values
@pytest.mark.parametrize("as_of", ["now", None])
def test_values_as_of_is_now_or_null(ex, as_of):
    j = ex.values_1_4()
    j["as_of"] = as_of
    assert Values.model_validate(j).as_of == as_of


def test_values_as_of_another_moment_is_refused(ex):
    j = ex.values_1_4()
    j["as_of"] = "2026-06-30"
    with pytest.raises(ValidationError):
        Values.model_validate(j)


@pytest.mark.parametrize("message", ["no such database", None], ids=["message", "message withheld"])
def test_the_text_of_a_page_that_could_not_be_listed_says_so_and_gives_no_count(ex, message):
    # `values` is empty and `total` 0 there because nothing was counted: "0 values" would read as
    # a list that is empty
    j = ex.values_1_4()
    j.update(
        values=[],
        total=0,
        warehouse_error={"kind": "connection_failed", "message": message, "code": None},
    )
    first, said = render_text(Values.model_validate(j)).splitlines()
    assert first == "account.plan: failed. The values could not be listed."
    assert said == (
        "The warehouse said: no such database"
        if message
        else "The warehouse's own message is withheld from this caller."
    )


def test_the_text_of_a_page_with_no_value_still_gives_its_count(ex):
    j = ex.values_1_4()
    j.update(values=[], total=0)
    assert render_text(Values.model_validate(j)).splitlines() == [
        "account.plan: 0 values, each with how many accounts hold it.",
        "No values on this page.",
    ]


# ---------------------------------------------------------------- the check report
def test_a_subject_dumps_entity_only_when_it_is_set():
    plain = CheckSubject.model_validate(
        {"file": "graph.yml", "line": 15, "text": "email_sends -> account: through user"}
    )
    assert list(plain.model_dump(mode="json")) == ["file", "line", "text"]
    route = CheckSubject.model_validate(
        {"file": "models/email_sends.yml", "line": None, "text": None, "entity": "account"}
    )
    assert route.model_dump(mode="json") == {
        "file": "models/email_sends.yml",
        "line": None,
        "text": None,
        "entity": "account",
    }


@pytest.mark.parametrize(
    "check, example",
    [
        ("key_unique", {"key": 138, "rows": 2}),
        ("link_orphans", {"key": 9001, "rows": 4}),
        ("key_orphans", {"key": 9001, "rows": 4, "member_key": 3}),
        ("key_orphans, member key null", {"key": 9002, "rows": 3, "member_key": None}),
        ("snapshot_grain", {"key": 17, "date": "2026-01-15", "rows": 2}),
        ("snapshot_gaps", {"key": 17, "date": "2026-01-15"}),
        ("route_divergence", {"first": 3, "second": 4, "rows": 1}),
        (
            "valid_overlaps",
            {"key": 3, "first": ["2026-01-01", None], "second": ["2026-02-01", None]},
        ),
    ],
)
def test_a_check_example_dumps_only_the_keys_its_check_gives(check, example):
    assert CheckExample.model_validate(example).model_dump(mode="json") == example


def test_a_key_of_several_columns_is_a_list_in_key_line_order():
    e = CheckExample.model_validate({"key": [3, "2026-01-15"], "rows": 2})
    assert e.model_dump(mode="json") == {"key": [3, "2026-01-15"], "rows": 2}


@pytest.mark.parametrize(
    "check",
    [
        "columns_exist",
        "key_types",
        "key_unique",
        "link_orphans",
        "key_orphans",
        "route_divergence",
        "snapshot_grain",
        "snapshot_gaps",
        "valid_overlaps",
        "load_dates",
    ],
)
def test_each_of_the_ten_checks_is_accepted(ex, check):
    j = ex.check_item_5_3()
    j["check"] = check
    assert CheckItem.model_validate(j).check == check


@pytest.mark.parametrize("check", ["check_link", "compare_routes", "key_orphan"])
def test_a_check_name_outside_the_ten_is_refused(ex, check):
    j = ex.check_item_5_3()
    j["check"] = check
    with pytest.raises(ValidationError):
        CheckItem.model_validate(j)


@pytest.mark.parametrize("status", ["ok", "warn", "fail", "not_measured", "stopped", "failed"])
def test_each_of_the_six_statuses_is_accepted(ex, status):
    j = ex.check_item_5_3()
    j["status"] = status
    assert CheckItem.model_validate(j).status == status


@pytest.mark.parametrize(
    "reason",
    [
        "sampled",
        "package_error",
        "missing_column",
        "no_member_table",
        "derived_column",
        "clock_not_a_date",
    ],
)
def test_each_not_measured_reason_is_accepted(ex, reason):
    j = ex.check_item_5_3()
    j.update({"status": "not_measured", "reason": reason})
    assert CheckItem.model_validate(j).reason == reason


@pytest.mark.parametrize(
    "reason", ["static", "package_error", "no_connection", "connection_failed"]
)
def test_each_reason_the_live_checks_did_not_run_is_accepted(reason):
    live = CheckLive.model_validate(
        {"ran": False, "reason": reason, "seconds": 0.0, "items": [], "warehouse_error": None}
    )
    assert live.reason == reason


def test_tests_summary_pass_is_read_by_its_alias_only():
    s = TestsSummary.model_validate({"pass": 1, "fail": 0, "failed": 0, "not_run": 0})
    assert s.model_dump(mode="json") == {"pass": 1, "fail": 0, "failed": 0, "not_run": 0}
    with pytest.raises(ValidationError):
        TestsSummary.model_validate({"pass_": 1, "fail": 0, "failed": 0, "not_run": 0})


# ---------------------------------------------------------------- the profile
def test_profile_schema_is_read_by_its_alias_only(ex):
    j = ex.profile_table()
    assert list(Profile.model_validate(j).model_dump(mode="json"))[2] == "schema"
    j["schema_"] = j.pop("schema")
    with pytest.raises(ValidationError):
        Profile.model_validate(j)


@pytest.mark.parametrize("status", ["ok", "stopped", "failed"])
def test_a_profile_status_is_ok_stopped_or_failed(ex, status):
    j = ex.profile_table()
    j["status"] = status
    assert Profile.model_validate(j).status == status


# ---------------------------------------------------------------- PackageInvalid
def test_package_invalid_carries_its_report(ex):
    report = CheckReport.model_validate(ex.check_report_package_invalid())
    err = PackageInvalid(report)
    assert err.report is report


def test_package_invalid_message_is_the_report_text(ex):
    report = CheckReport.model_validate(ex.check_report_package_invalid())
    assert str(PackageInvalid(report)) == render_text(report)


def test_package_invalid_is_an_exception_not_a_model():
    assert issubclass(PackageInvalid, Exception)
