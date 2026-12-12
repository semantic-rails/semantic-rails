"""The public API: `catalog`.

Rules held, on Pigeon, in memory:
- Every name a caller may use is listed in call words, under one of the seven kinds; no entry names a
  model or a table; entries are sorted by kind, then name; `total` is the number kept.
- A measure's entry carries `class`, `allows` (in the order the operations are listed),
  `may_be_added_up`, `clocks` and `entities`, written before `cannot_reach`; on Pigeon `emails_sent`
  is an event count that allows every operation but `conversion`. A measure's `entities` are the
  entities its table holds a plain key of, then its roles by name.
- No entry has a `caveat`, so the common fields are five: `name`, `kind`, `description`, `tags`,
  `cannot_reach`. The five kinds that are neither a measure nor a metric carry them only; `tags` is
  empty on Pigeon.
- "A name is in a measure's list exactly when `by: [<name>]` beside that measure alone is answered
  with no ask-back and no refusal", for names of the two-part form (`<entity>.<attribute>`,
  `<role>.<attribute>`) and the table's own bare dimensions; "a longer chain is not listed". So a
  role a reached table holds is listed where it routes plainly: `owner.country` beside the SMS, the
  balances and, by the package's route, the email sends, and beside the email sends not at all once
  the `routes` line is gone. A measure read only inside a metric's `for:` entry is left out of the
  metric's intersection and of its union. "A hidden bare dimension, a hidden clock, and a name
  reached only through a hidden entity or role are left out, in a measure's lists and in a
  metric's."
- A hidden name asked by `name` is the refusal `not_defined`, with `not_permitted` null: "a hidden
  name is absent from the catalog and nothing says it exists".
- `search` keeps entries whose name or description holds the word, letter case ignored;
  `kind` keeps one kind; `name` returns that one entry.
- `kind="x"` is the refusal `unknown_kind`, whose fix names the seven kinds; a `name` that matches no
  listed name is the refusal `not_defined`; both leave `entries` empty.
- `cannot_reach` is empty with no view and on every entry under a condition on account, and holds
  `user` on the entries whose table cannot reach user under a condition on user.
- A hidden name is never listed, and neither is a metric that reads one, at any depth: in its
  formula, in a metric it reads, in its `where`, its `for` or its `per`. Such a metric is treated
  exactly as a name listed in `hidden_names`. An `internal: true` helper is unchanged: unlisted, not
  hidden, so a metric that reads it is still listed. A view with a fault raises `ArgumentInvalid`
  from `catalog` and `values`.
- Two calls with the same arguments give equal catalogs."""

from __future__ import annotations

import pytest

from semantic_rails import (
    ArgumentInvalid,
    CallerView,
    Catalog,
    RowCondition,
    catalog,
    query,
    values,
)

KINDS = ["measure", "metric", "dimension", "attribute", "entity", "role", "clock"]
MEASURES = {
    "accounts",
    "users",
    "emails_sent",
    "emails_delivered",
    "sending_accounts",
    "sms_sent",
    "sms_cost",
    "credit_balance",
}
METRICS = {"delivery_rate", "avg_account_balance", "avg_daily_balance"}
ENTITIES = {"account", "user", "campaign"}
TABLE_ONLY_NAMES = ("email_sends", "sms_sends", "credit_balances_daily", "campaigns", "pigeon.")
ALLOWS_EVENT_COUNT = [
    "sum",
    "avg",
    "min",
    "max",
    "median",
    "percentile",
    "previous",
    "ytd",
    "qtd",
    "mtd",
    "running",
    "rolling",
    "share",
]
MEASURE_ENTRY_KEYS = [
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
COMMON_KEYS = ["name", "kind", "description", "tags", "cannot_reach"]
# The keys it adds, by kind
ADDED_KEYS = {"measure": ("dimensions",), "metric": ("dimensions", "clocks")}
ON_USER = CallerView(
    row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})}
)
ON_ACCOUNT = CallerView(
    row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})}
)


def _entries(cat) -> list[dict]:
    return cat.model_dump(mode="json")["entries"]


def _by_name(cat, kind=None) -> dict[str, dict]:
    return {e["name"]: e for e in _entries(cat) if kind is None or e["kind"] == kind}


# ---------------------------------------------------------------- the whole list
def test_the_catalog_is_a_catalog_of_the_package(pkg):
    cat = catalog(pkg)
    assert isinstance(cat, Catalog)
    assert (cat.package, cat.revision, cat.refusal) == ("pigeon", pkg.revision, None)
    assert cat.total == len(cat.entries)


def test_every_entry_is_one_of_the_seven_kinds(pkg):
    assert {e["kind"] for e in _entries(catalog(pkg))} <= set(KINDS)


def test_entries_are_sorted_by_kind_then_name(pkg):
    keys = [(e["kind"], e["name"]) for e in _entries(catalog(pkg))]
    assert keys == sorted(keys)


def test_every_measure_metric_and_entity_of_pigeon_is_listed_under_its_kind(pkg):
    cat = catalog(pkg)
    assert set(_by_name(cat, "measure")) == MEASURES
    assert set(_by_name(cat, "metric")) == METRICS
    assert set(_by_name(cat, "entity")) == ENTITIES


def test_attributes_are_listed_as_entity_dot_attribute(pkg):
    names = set(_by_name(catalog(pkg), "attribute"))
    assert {
        "account.plan",
        "account.region",
        "account.account_name",
        "user.country",
        "user.role",
        "campaign.channel",
        "campaign.campaign_name",
    } <= names


def test_dimensions_of_tables_without_an_entity_of_their_own_are_listed(pkg):
    assert {"status", "segments"} <= set(_by_name(catalog(pkg), "dimension"))


def test_roles_and_clocks_are_listed_by_their_own_names(pkg):
    cat = catalog(pkg)
    assert {n.split(".")[0] for n in _by_name(cat, "role")} == {"owner", "billing"}
    assert set(_by_name(cat, "clock")) == {"sent_at", "created_at", "balance_date"}


@pytest.mark.parametrize("role", ["owner", "billing"])
def test_a_role_a_call_groups_by_is_an_entry_under_its_own_name(pkg, role):
    cat = catalog(pkg, name=role)
    assert cat.refusal is None
    assert [(e.name, e.kind) for e in cat.entries] == [(role, "role")]
    assert query(pkg, {"metrics": ["accounts"], "by": [role]}, dry_run=True).verdict == "defined"


@pytest.mark.parametrize("hidden", ["owner", "user"])
def test_a_hidden_role_is_no_entry_and_no_call_groups_by_it(pkg, hidden):
    view = _hide(hidden)
    cat = catalog(pkg, name="owner", caller_view=view)
    assert cat.entries == [] and cat.refusal is not None and cat.refusal.code == "not_defined"
    reply = query(pkg, {"metrics": ["accounts"], "by": ["owner"]}, dry_run=True, caller_view=view)
    assert reply.verdict == "not_available"


def test_no_entry_names_a_model_or_a_table(pkg):
    text = str(catalog(pkg).model_dump(mode="json"))
    for name in TABLE_ONLY_NAMES:
        assert name not in text, name
    for e in _entries(catalog(pkg)):
        if e["name"] in ("accounts", "users"):  # a measure's name that is also a table's
            assert e["kind"] == "measure"


def test_tags_are_empty_on_every_pigeon_entry(pkg):
    assert all(e["tags"] == [] for e in _entries(catalog(pkg)))


# ---------------------------------------------------------------- a measure's entry
def test_each_entry_writes_the_keys_of_its_kind_in_the_references_order(pkg):
    # A measure's five extra fields come before cannot_reach, and every other kind carries the
    # common fields only.
    for e in _entries(catalog(pkg)):
        added = ADDED_KEYS.get(e["kind"], ())
        drawn = [k for k in e if k not in added]
        assert drawn == (MEASURE_ENTRY_KEYS if e["kind"] == "measure" else COMMON_KEYS), e["name"]
        assert sorted(k for k in e if k in added) == sorted(added), e["name"]


def test_no_entry_has_a_caveat(pkg):
    # "No `Catalog` entry has a caveat"
    for e in _entries(catalog(pkg)):
        assert "caveat" not in e, e["name"]


def test_emails_sent_is_an_event_count_that_allows_every_operation_but_conversion(pkg):
    e = _by_name(catalog(pkg, name="emails_sent"))["emails_sent"]
    assert (e["kind"], e["class"], e["allows"]) == ("measure", "event_count", ALLOWS_EVENT_COUNT)
    assert e["may_be_added_up"] == {"across_groups": True, "across_periods": True}
    assert e["clocks"] == ["sent_at"]
    assert (e["description"], e["tags"], e["cannot_reach"]) == (None, [], [])


@pytest.mark.parametrize(
    "name, entities",
    [
        ("emails_sent", {"user", "campaign"}),
        ("emails_delivered", {"user", "campaign"}),
        ("sending_accounts", {"user", "campaign"}),
        ("sms_sent", {"account"}),
        ("sms_cost", {"account"}),
        ("credit_balance", {"account"}),
        ("users", {"user", "account"}),
        ("accounts", {"account", "owner", "billing"}),
    ],
)
def test_a_measures_entities_are_those_its_table_holds_a_plain_key_of_and_its_roles(
    pkg, name, entities
):
    assert set(_by_name(catalog(pkg, kind="measure"))[name]["entities"]) == entities


def test_a_measures_roles_come_after_its_entities_and_by_name(pkg):
    # On the one Pigeon table with roles: account_id is a plain key of account; owner_user_id and
    # billing_user_id are role keys (pigeon/models/accounts.yml)
    e = _by_name(catalog(pkg, name="accounts"))["accounts"]
    assert list(e["entities"]) == ["account", "billing", "owner"]
    assert all(isinstance(how, str) and how for how in e["entities"].values())


@pytest.mark.parametrize(
    "name, cls",
    [
        ("emails_sent", "event_count"),
        ("emails_delivered", "event_count"),
        ("accounts", "event_count"),
        ("users", "event_count"),
        ("sms_sent", "event_count"),
        ("sms_cost", "additive_flow"),
        ("credit_balance", "snapshot"),
        ("sending_accounts", "distinct"),
    ],
)
def test_each_pigeon_measure_carries_the_class_the_reference_infers(pkg, name, cls):
    assert _by_name(catalog(pkg, kind="measure"))[name]["class"] == cls


def test_allows_follows_the_order_operations_are_listed_in(pkg):
    order = ALLOWS_EVENT_COUNT + ["conversion"]
    for e in _entries(catalog(pkg, kind="measure")):
        assert e["allows"] == sorted(e["allows"], key=order.index), e["name"]


def test_a_metric_carries_its_description(pkg):
    e = _by_name(catalog(pkg, name="avg_daily_balance"))["avg_daily_balance"]
    assert e["kind"] == "metric" and e["description"]


# ---------------------------------------------------------------- the filters
@pytest.mark.parametrize("kind", KINDS)
def test_kind_keeps_only_that_kind(pkg, kind):
    cat = catalog(pkg, kind=kind)
    assert cat.refusal is None
    assert cat.entries and {e["kind"] for e in _entries(cat)} == {kind}


@pytest.mark.parametrize("word", ["DELIVER", "deliver", "Deliver"])
def test_search_keeps_entries_holding_the_word_in_any_letter_case(pkg, word):
    cat = catalog(pkg, search=word)
    names = set(_by_name(cat))
    assert {"emails_delivered", "delivery_rate"} <= names
    for e in _entries(cat):
        hay = " ".join(x for x in (e["name"], e["description"]) if x).lower()
        assert "deliver" in hay


def test_search_reads_the_description_too(pkg):
    assert "avg_daily_balance" in _by_name(catalog(pkg, search="average day"))


def test_name_returns_that_one_entry(pkg):
    cat = catalog(pkg, name="delivery_rate")
    assert [e["name"] for e in _entries(cat)] == ["delivery_rate"]
    assert cat.total == 1 and cat.refusal is None


def test_an_unknown_kind_is_the_refusal_unknown_kind_naming_the_seven_kinds(pkg):
    cat = catalog(pkg, kind="x")
    assert (cat.entries, cat.total) == ([], 0)
    assert cat.refusal.code == "unknown_kind"
    for kind in KINDS:
        assert kind in cat.refusal.fix


def test_a_name_that_is_not_listed_is_the_refusal_not_defined(pkg):
    cat = catalog(pkg, name="hours_to_first_email")
    assert (cat.entries, cat.total, cat.refusal.code) == ([], 0, "not_defined")
    assert cat.refusal.fix


def test_a_tag_no_entry_carries_keeps_nothing(pkg):
    assert catalog(pkg, tag=["no_such_tag"]).entries == []


# ---------------------------------------------------------------- the caller's view
def test_cannot_reach_is_empty_on_every_entry_with_no_view(pkg):
    assert all(e["cannot_reach"] == [] for e in _entries(catalog(pkg)))


def test_cannot_reach_is_empty_on_every_entry_under_a_condition_on_account(pkg):
    assert all(e["cannot_reach"] == [] for e in _entries(catalog(pkg, caller_view=ON_ACCOUNT)))


@pytest.mark.parametrize(
    "name, cannot_reach",
    [
        ("sms_cost", ["user"]),
        ("sms_sent", ["user"]),
        ("accounts", ["user"]),
        ("credit_balance", ["user"]),
        ("emails_sent", []),
        ("emails_delivered", []),
        ("sending_accounts", []),
        ("users", []),
    ],
)
def test_cannot_reach_names_user_on_measures_whose_table_cannot_reach_it(pkg, name, cannot_reach):
    e = _by_name(catalog(pkg, caller_view=ON_USER))[name]
    assert e["cannot_reach"] == cannot_reach


@pytest.mark.parametrize(
    "hidden, kind",
    [
        ("sms_cost", "measure"),
        ("delivery_rate", "metric"),
        ("account.region", "attribute"),
        ("campaign", "entity"),
    ],
)
def test_a_hidden_name_is_never_listed(pkg, hidden, kind):
    view = CallerView(hidden_names=frozenset({hidden}))
    assert hidden not in _by_name(catalog(pkg, caller_view=view))
    assert hidden in _by_name(catalog(pkg, kind=kind))


def test_a_hidden_name_asked_by_name_is_not_returned(pkg):
    cat = catalog(
        pkg, name="sms_cost", caller_view=CallerView(hidden_names=frozenset({"sms_cost"}))
    )
    assert cat.entries == []


# ---------------------------------------------------------------- What a hidden name hides
def _hide(*names: str) -> CallerView:
    return CallerView(hidden_names=frozenset(names))


# (the one name hidden, every metric that reads it and so is left out too)
HIDES = [
    (
        "emails_delivered",
        {"delivery_rate", "delivery_rate_change"},
    ),  # a measure; a metric over the metric
    (
        "emails_sent",
        {"delivery_rate", "delivery_rate_change", "eu_emails", "emails_from_sms_accounts"},
    ),
    ("credit_balance", {"avg_account_balance", "avg_daily_balance"}),
    ("delivery_rate", {"delivery_rate_change"}),  # a metric a metric reads
    ("account.region", {"eu_emails"}),  # an attribute in a where
    ("sms_sent", {"emails_from_sms_accounts"}),  # the measure of a for entry
]


@pytest.mark.parametrize("hidden, metrics", HIDES, ids=[h for h, _ in HIDES])
def test_hiding_a_name_leaves_every_metric_that_reads_it_out_of_the_catalog(
    pkg_with_reading_metrics, hidden, metrics
):
    listed = set(_by_name(catalog(pkg_with_reading_metrics, caller_view=_hide(hidden))))
    assert hidden not in listed
    assert not metrics & listed


@pytest.mark.parametrize("hidden, metrics", HIDES, ids=[h for h, _ in HIDES])
def test_a_metric_that_reads_nothing_hidden_is_still_listed(
    pkg_with_reading_metrics, hidden, metrics
):
    every_metric = set(_by_name(catalog(pkg_with_reading_metrics, kind="metric")))
    listed = set(
        _by_name(catalog(pkg_with_reading_metrics, kind="metric", caller_view=_hide(hidden)))
    )
    assert listed == every_metric - metrics - {hidden}
    assert listed  # no one name hides every metric of the package


def test_hiding_an_entity_hides_the_metrics_that_run_per_it_or_filter_on_it(
    pkg_with_reading_metrics,
):
    listed = set(_by_name(catalog(pkg_with_reading_metrics, caller_view=_hide("account"))))
    assert not {"avg_account_balance", "emails_from_sms_accounts"} & listed
    assert "delivery_rate" in listed


def test_a_metric_hidden_by_what_it_reads_is_listed_exactly_as_if_it_were_named_in_hidden_names(
    pkg_with_reading_metrics,
):
    # "A hidden metric is treated exactly as a name listed in hidden_names"
    by_reading = catalog(pkg_with_reading_metrics, caller_view=_hide("emails_delivered"))
    by_name = catalog(
        pkg_with_reading_metrics,
        caller_view=_hide("emails_delivered", "delivery_rate", "delivery_rate_change"),
    )
    assert by_reading.model_dump(mode="json") == by_name.model_dump(mode="json")


def test_a_metric_hidden_by_what_it_reads_is_not_returned_when_asked_by_name(pkg):
    # the view it is compared with hides the same measure and names the metric too: with the measure left
    # visible, the closest names a refusal offers could rightly differ (emails_delivered is close to
    # delivery_rate), and the two replies would not be the same reply
    by_reading = catalog(pkg, name="delivery_rate", caller_view=_hide("emails_delivered"))
    by_name = catalog(
        pkg, name="delivery_rate", caller_view=_hide("emails_delivered", "delivery_rate")
    )
    assert by_reading.entries == []
    assert by_reading.model_dump(mode="json") == by_name.model_dump(mode="json")


def test_an_internal_helper_is_unlisted_and_the_metric_that_reads_it_is_still_listed(
    pkg_with_internal_emails_sent,
):
    # "An internal: true helper is unchanged: it is not hidden, only unlisted"
    for view in (None, CallerView(), _hide("sms_cost")):
        listed = set(_by_name(catalog(pkg_with_internal_emails_sent, caller_view=view)))
        assert "emails_sent" not in listed
        assert "delivery_rate" in listed


FAULTY_VIEW = CallerView(
    row_conditions={"store": RowCondition(where="region = :region", params={"region": "W"})}
)


def test_a_fault_in_the_view_given_to_catalog_raises_argument_invalid(pkg):
    # Catalog has no verdict, so a view with a fault raises ArgumentInvalid; its findings have file
    # and line null
    with pytest.raises(ArgumentInvalid) as caught:
        catalog(pkg, caller_view=FAULTY_VIEW)
    assert caught.value.findings
    assert all((f.file, f.line) == (None, None) for f in caught.value.findings)


def test_a_fault_in_the_view_given_to_values_raises_argument_invalid(pkg):
    # Values, like catalog, raises ArgumentInvalid for a view with a fault
    with pytest.raises(ArgumentInvalid):
        values(pkg, "account.plan", caller_view=FAULTY_VIEW)


# ---------------------------------------------------------------- Dimensions and clocks
# What Pigeon's files give. The attributes of each entity are the dimensions its primary table
# lists; a role's attributes are its entity's.
ATTRIBUTES = {
    "account": ["account_name", "plan", "region"],
    "user": ["country", "role"],
    "campaign": ["campaign_name", "channel"],
}
ROLE_OF = {"owner": "user", "billing": "user"}  # the two role keys of models/accounts.yml
ROLES = {"owner", "billing"}
REACH = {
    "emails_sent": (
        ["status"],
        {"user", "campaign", "account"} | ROLES,
        set(),
    ),  # account: the package's route
    "emails_delivered": (["status"], {"user", "campaign", "account"} | ROLES, set()),
    "sending_accounts": (["status"], {"user", "campaign", "account"} | ROLES, set()),
    "sms_sent": (["segments"], {"account"} | ROLES, {"user", "campaign"}),
    "sms_cost": (["segments"], {"account"} | ROLES, {"user", "campaign"}),
    "credit_balance": ([], {"account"} | ROLES, {"user", "campaign"}),
    "users": (["country", "role"], {"user", "account"}, {"campaign"}),
    "accounts": (["account_name", "plan", "region"], {"account"} | ROLES, {"user", "campaign"}),
}
# The test of whole entities lets them be in its list or not, and the "exactly when" test below
# holds its list to what a call is answered
ROLES_NOT_DRAWN = {"users": ROLES}
# Metric -> every measure that groups or dates its value: those it reads at any depth, less a
# measure read only inside a `for:` entry
METRIC_READS = {
    "delivery_rate": ["emails_delivered", "emails_sent"],
    "avg_account_balance": ["credit_balance"],
    "avg_daily_balance": ["credit_balance"],
    "sms_per_account": ["sms_sent", "accounts"],
    "emails_per_sms": ["emails_sent", "sms_sent"],
    "rate_change": ["emails_delivered", "emails_sent"],  # through delivery_rate, twice
    "emails_of_accounts_with_users": ["emails_sent"],  # `users` is read in its `for:` entry only
}
# every name of the two-part form a call could write on Pigeon
TWO_PART_NAMES = sorted(
    f"{prefix}.{attribute}"
    for prefix in [*ATTRIBUTES, *ROLE_OF]
    for attribute in ATTRIBUTES[ROLE_OF.get(prefix, prefix)]
)


def _dimensions(cat, name: str) -> list[str]:
    return _by_name(cat)[name]["dimensions"]


def _names_of(prefix: str) -> set[str]:
    return {f"{prefix}.{a}" for a in ATTRIBUTES[ROLE_OF.get(prefix, prefix)]}


@pytest.mark.parametrize("name", list(REACH))
def test_a_measures_dimensions_are_a_sorted_list_of_names(pkg, name):
    dims = _dimensions(catalog(pkg, kind="measure"), name)
    assert isinstance(dims, list) and all(isinstance(d, str) for d in dims)
    assert dims == sorted(dims)  # "Both lists are sorted by name"
    assert len(dims) == len(set(dims))


@pytest.mark.parametrize("name", list(REACH))
def test_a_measures_bare_dimensions_are_the_ones_its_own_table_lists(pkg, name):
    # "its own table's listed dimensions, by their bare names": those, and no other table's
    own, _, _ = REACH[name]
    assert sorted(
        d for d in _dimensions(catalog(pkg, kind="measure"), name) if "." not in d
    ) == sorted(own)


@pytest.mark.parametrize("name", list(REACH))
def test_a_measures_dimensions_hold_every_attribute_of_every_entity_and_role_it_reaches_without_a_choice(
    pkg, name
):
    # "`<entity>.<attribute>` (or `<role>.<attribute>`) for every attribute of every entity or role its table
    # reaches by a plain way that needs no choice (its own key, the package's route, or the only way)"
    _, reached, _ = REACH[name]
    dims = set(_dimensions(catalog(pkg, kind="measure"), name))
    for prefix in reached:
        assert _names_of(prefix) <= dims, prefix


@pytest.mark.parametrize("name", list(REACH))
def test_a_measures_dimensions_hold_nothing_of_an_entity_its_table_reaches_by_no_plain_way(
    pkg, name
):
    # Accounts reach user "by name" only (owner, billing, any(user)); the SMS and balance tables
    # reach neither user nor campaign. A call that wrote such a name would be refused or asked back
    _, _, not_reached = REACH[name]
    dims = _dimensions(catalog(pkg, kind="measure"), name)
    assert not [d for d in dims if d.split(".")[0] in not_reached]
    assert not [d for d in dims if "any(" in d]


@pytest.mark.parametrize("name", list(REACH))
def test_a_measures_dimensions_are_exactly_its_bare_dimensions_and_whole_entities(pkg, name):
    # every dotted name is `<entity>.<attribute>` or `<role>.<attribute>`, one dot, and an entity or role is
    # in the list with every one of its attributes or with none
    own, reached, _ = REACH[name]
    dims = _dimensions(catalog(pkg, kind="measure"), name)
    dotted = [d for d in dims if "." in d]
    assert all(d.count(".") == 1 for d in dotted)  # "A longer chain is not listed"
    prefixes = {d.split(".")[0] for d in dotted}
    assert reached <= prefixes <= reached | ROLES_NOT_DRAWN.get(name, set())
    expected = set(own)
    for prefix in prefixes:
        expected |= _names_of(prefix)
    assert dims == sorted(expected)


def test_a_table_that_holds_its_own_roles_lists_no_more_than_its_entities_and_those_roles(pkg):
    assert _dimensions(catalog(pkg, name="accounts"), "accounts") == sorted(
        ["account_name", "plan", "region"]
        + [n for p in ("account", "owner", "billing") for n in _names_of(p)]
    )


def test_an_entity_reached_by_more_than_one_way_with_no_routes_line_is_left_out(pkg_without_routes):
    # "An entity reached by more than one way with no `routes` line is left out, because a call that used it
    # would be asked which": the email sends reach account through user and through campaign. (Not asked of
    # sending_accounts: without the line every call for it is asked back, whatever it groups by)
    for name in ("emails_sent", "emails_delivered"):
        dims = _dimensions(catalog(pkg_without_routes, kind="measure"), name)
        assert dims == sorted({"status"} | _names_of("user") | _names_of("campaign")), name


def test_a_table_with_one_way_keeps_its_entity_when_the_package_has_no_routes_line(
    pkg_without_routes,
):
    # "(its own key, the package's route, or the only way)": the SMS table holds account's key itself
    assert _names_of("account") <= set(
        _dimensions(catalog(pkg_without_routes, kind="measure"), "sms_sent")
    )


@pytest.mark.parametrize("name", ["emails_sent", "sms_cost", "sms_sent", "accounts", "users"])
def test_a_two_part_name_is_in_a_measures_dimensions_exactly_when_a_call_that_groups_by_it_is_answered(
    pkg, name
):
    # "A name is in a measure's list exactly when `by: [<name>]` beside that measure alone is
    # answered with no ask-back and no refusal".
    listed = [d for d in _dimensions(catalog(pkg, kind="measure"), name) if "." in d]
    answered = [
        n
        for n in TWO_PART_NAMES
        if query(pkg, {"metrics": [name], "by": [n]}, dry_run=True).verdict == "defined"
    ]
    assert listed == answered


def test_without_the_routes_line_the_same_holds_and_no_role_of_the_account_is_named_from_the_email_sends(
    pkg_without_routes,
):
    # rule 5: "the role follows the way rule 4 picks"; with no `routes` line rule 4 picks none for the email
    # sends, which reach account two ways, so `owner.country` beside them is asked back and is not listed
    listed = [
        d
        for d in _dimensions(catalog(pkg_without_routes, kind="measure"), "emails_sent")
        if "." in d
    ]
    answered = [
        n
        for n in TWO_PART_NAMES
        if query(pkg_without_routes, {"metrics": ["emails_sent"], "by": [n]}, dry_run=True).verdict
        == "defined"
    ]
    assert listed == answered
    assert not [d for d in listed if d.split(".")[0] in ROLES | {"account"}]


@pytest.mark.parametrize("name", ["emails_sent", "sms_sent", "credit_balance"])
def test_a_role_a_reached_table_holds_is_listed_where_it_routes_plainly(pkg, name):
    # "So a role a reached table holds (`owner.country`) is listed when its two-part form routes
    # plainly from the measure's table".
    assert {"owner.country", "owner.role", "billing.country", "billing.role"} <= set(
        _dimensions(catalog(pkg, kind="measure"), name)
    )


def test_a_chain_longer_than_two_parts_is_not_listed_though_a_call_that_writes_it_is_answered(pkg):
    # "A longer chain is not listed"; a caller may write `user.account.plan`
    dims = _dimensions(catalog(pkg, name="emails_sent"), "emails_sent")
    assert not {"user.account.plan", "campaign.account.plan", "account.owner.country"} & set(dims)
    reply = query(pkg, {"metrics": ["emails_sent"], "by": ["campaign.account.plan"]}, dry_run=True)
    assert reply.verdict == "defined"


@pytest.mark.parametrize("name", ["emails_sent", "sms_cost", "accounts", "users"])
def test_every_name_in_a_measures_dimensions_is_answered_when_a_call_groups_by_it(pkg, name):
    # "the names a call may write in `by` for it and be answered without being asked back"
    for dimension in _dimensions(catalog(pkg, kind="measure"), name):
        reply = query(pkg, {"metrics": [name], "by": [dimension]}, dry_run=True)
        assert (reply.verdict, reply.reason) == ("defined", None), dimension


@pytest.mark.parametrize("name", list(METRIC_READS))
def test_a_metrics_dimensions_are_the_names_every_measure_it_reads_has_in_its_own_list(
    pkg_with_two_table_metrics, name
):
    # "A metric's `dimensions` are the names every measure it reads, at any depth, has in its own list: the
    # intersection"; "Both lists are sorted by name"
    cat = catalog(pkg_with_two_table_metrics)
    lists = [set(_dimensions(cat, measure)) for measure in METRIC_READS[name]]
    assert _dimensions(cat, name) == sorted(set.intersection(*lists))


@pytest.mark.parametrize("name", list(METRIC_READS))
def test_a_metrics_clocks_are_the_clocks_of_every_measure_it_reads_taken_together(
    pkg_with_two_table_metrics, name
):
    # "A metric's `clocks` are the clocks its measures are dated by, taken together: the union, sorted"
    entries = _by_name(catalog(pkg_with_two_table_metrics))
    union = set().union(*(entries[measure]["clocks"] for measure in METRIC_READS[name]))
    assert entries[name]["clocks"] == sorted(union)


@pytest.mark.parametrize(
    "name, clocks",
    [
        ("delivery_rate", ["sent_at"]),
        ("avg_account_balance", ["balance_date"]),
        ("avg_daily_balance", ["balance_date"]),
        ("sms_per_account", ["created_at", "sent_at"]),
        ("emails_per_sms", ["sent_at"]),
        ("rate_change", ["sent_at"]),
        ("emails_of_accounts_with_users", ["sent_at"]),
    ],
)
def test_each_metric_is_dated_by_the_clocks_of_the_tables_it_reads(
    pkg_with_two_table_metrics, name, clocks
):
    # the clocks pigeon/models/*.yml list: sent_at on the email sends and on the SMS table, created_at on the
    # account list, balance_date on the daily balances
    assert _by_name(catalog(pkg_with_two_table_metrics, kind="metric"))[name]["clocks"] == clocks


def test_a_metric_over_two_tables_keeps_only_what_both_can_be_grouped_by(
    pkg_with_two_table_metrics,
):
    # "A bare dimension is in it only when every one of those tables lists it": segments is the SMS table's
    # alone, plan the account list's alone; both tables reach account
    cat = catalog(pkg_with_two_table_metrics, kind="metric")
    for name in ("sms_per_account", "emails_per_sms"):
        dims = _dimensions(cat, name)
        assert _names_of("account") <= set(dims), name
        assert not [d for d in dims if "." not in d], name
        assert not [d for d in dims if d.split(".")[0] in ("user", "campaign")], name


def test_a_measure_read_only_inside_a_for_entry_neither_groups_nor_dates_the_metric(
    pkg_with_two_table_metrics,
):
    # "A measure read only inside a `for:` entry of a metric does not group or date the metric's
    # value: it is left out of the intersection and of the union." The metric is emails_sent for
    # accounts with users: `users` is the user list's, which reaches no campaign, lists no status
    # and is dated by created_at; had it counted, each of the three would show
    entries = _by_name(catalog(pkg_with_two_table_metrics))
    metric = entries["emails_of_accounts_with_users"]
    assert metric["dimensions"] == entries["emails_sent"]["dimensions"]
    assert {"status", "campaign.channel", "user.country"} <= set(metric["dimensions"])
    assert metric["clocks"] == ["sent_at"] and "created_at" in entries["users"]["clocks"]


def test_a_metric_over_one_table_keeps_that_tables_bare_dimension(pkg):
    # both measures of delivery_rate are the email sends', which list status
    dims = _dimensions(catalog(pkg, name="delivery_rate"), "delivery_rate")
    assert "status" in dims and _names_of("account") | _names_of("user") | _names_of(
        "campaign"
    ) <= set(dims)


@pytest.mark.parametrize("name", ["delivery_rate", "sms_per_account"])
def test_every_name_in_a_metrics_dimensions_is_answered_when_a_call_groups_by_it(
    pkg_with_two_table_metrics, name
):
    for dimension in _dimensions(catalog(pkg_with_two_table_metrics, kind="metric"), name):
        reply = query(
            pkg_with_two_table_metrics, {"metrics": [name], "by": [dimension]}, dry_run=True
        )
        assert (reply.verdict, reply.reason) == ("defined", None), dimension


@pytest.mark.parametrize("kind", ["dimension", "attribute", "entity", "role", "clock"])
def test_the_other_five_kinds_gain_no_dimensions_and_no_clocks(pkg, kind):
    # "the other five kinds are unchanged"
    for e in _entries(catalog(pkg, kind=kind)):
        assert "dimensions" not in e and "clocks" not in e, e["name"]


def test_a_measures_clocks_are_unchanged(pkg):
    # "`clocks` on a measure's entry is unchanged": the clocks its table lists
    entries = _by_name(catalog(pkg, kind="measure"))
    assert {
        n: entries[n]["clocks"]
        for n in ("emails_sent", "sms_cost", "accounts", "users", "credit_balance")
    } == {
        "emails_sent": ["sent_at"],
        "sms_cost": ["sent_at"],
        "accounts": ["created_at"],
        "users": ["created_at"],
        "credit_balance": ["balance_date"],
    }


@pytest.mark.parametrize(
    "hidden, gone, kept",
    [
        (
            "account.region",
            {"account.region"},
            {"account.plan", "account.account_name"},
        ),  # one attribute
        (
            "campaign",
            {"campaign.campaign_name", "campaign.channel"},
            {"user.country", "account.plan"},
        ),  # an entity
    ],
)
def test_a_hidden_name_is_left_out_of_a_measures_and_a_metrics_dimensions(pkg, hidden, gone, kept):
    # "A name the caller's view hides is left out, as everywhere, and so is a name that only a hidden name
    # reaches": the attributes of a hidden entity are reached through it alone
    cat = catalog(pkg, caller_view=_hide(hidden))
    for name in ("emails_sent", "delivery_rate"):
        dims = set(_dimensions(cat, name))
        assert not gone & dims, name
        assert kept <= dims, name


def test_a_hidden_bare_dimension_is_left_out_of_a_measures_and_a_metrics_dimensions(
    pkg_with_two_table_metrics,
):
    cat = catalog(pkg_with_two_table_metrics, caller_view=_hide("status"))
    for name in ("emails_sent", "emails_of_accounts_with_users"):
        dims = _dimensions(cat, name)
        assert "status" not in dims, name
        assert {"account.plan", "user.country", "campaign.channel"} <= set(dims), name


def test_a_hidden_clock_is_left_out_of_a_measures_and_a_metrics_clocks(pkg_with_two_table_metrics):
    # sent_at is the email sends' clock and the SMS table's; created_at, the account list's, is not hidden
    entries = _by_name(catalog(pkg_with_two_table_metrics, caller_view=_hide("sent_at")))
    assert {n: entries[n]["clocks"] for n in ("emails_sent", "sms_cost", "accounts")} == {
        "emails_sent": [],
        "sms_cost": [],
        "accounts": ["created_at"],
    }
    assert {n: entries[n]["clocks"] for n in ("emails_per_sms", "sms_per_account")} == {
        "emails_per_sms": [],
        "sms_per_account": ["created_at"],
    }


def test_a_name_reached_only_through_a_hidden_entity_is_left_out(pkg):
    # With user hidden, the names written through it (`user.country`, `user.role`) are left out, and
    # what the email sends list themselves and reach by their campaign key stays. Yet the email
    # sends reach account, by the route, through user alone. So those names may be listed or not,
    # and nothing the list has with no view may be added
    plain = catalog(pkg)
    cat = catalog(pkg, caller_view=_hide("user"))
    for name in ("emails_sent", "delivery_rate"):
        dims = _dimensions(cat, name)
        assert dims == sorted(dims) and len(dims) == len(set(dims)), name
        assert not _names_of("user") & set(dims), name
        assert {"campaign.campaign_name", "campaign.channel", "status"} <= set(dims), name
        assert set(dims) <= set(_dimensions(plain, name)) - _names_of("user"), name


def test_a_name_reached_only_through_a_hidden_role_is_left_out(pkg):
    # owner is a role key of the account list: hiding the role takes its two names and no other
    cat = catalog(pkg, caller_view=_hide("owner"))
    assert _dimensions(cat, "accounts") == sorted(
        ["account_name", "plan", "region"]
        + [n for p in ("account", "billing") for n in _names_of(p)]
    )
    for name in ("sms_sent", "emails_sent", "delivery_rate"):
        dims = set(_dimensions(cat, name))
        assert not _names_of("owner") & dims, name
        assert _names_of("billing") | _names_of("account") <= dims, name


# ---------------------------------------------------------------- The catalog's refusal
@pytest.mark.parametrize("hidden", ["sms_cost", "account.region", "delivery_rate"])
def test_a_hidden_name_asked_by_name_is_not_defined_and_never_not_permitted(pkg, hidden):
    # "`Catalog.refusal` never carries either new code: a hidden name is absent from the catalog and
    # nothing says it exists." So the refusal is the one a name the package never defined gets
    cat = catalog(pkg, name=hidden, caller_view=_hide(hidden))
    assert cat.entries == [] and cat.total == 0
    assert (cat.refusal.code, cat.refusal.not_permitted) == ("not_defined", None)


@pytest.mark.parametrize(
    "view", [None, ON_USER, ON_ACCOUNT], ids=["no view", "on user", "on account"]
)
def test_a_catalog_that_lists_is_not_refused_under_a_row_condition(pkg_on_bigquery, view):
    # Neither new code is the catalog's. `catalog` talks to no warehouse and binds nothing, so a row
    # condition on a warehouse that binds nothing stops no listing (it fills `cannot_reach`)
    cat = catalog(pkg_on_bigquery, caller_view=view)
    assert cat.refusal is None and cat.entries


def test_the_dimensions_are_the_same_with_no_view_and_with_a_view_that_hides_nothing(pkg):
    assert catalog(pkg, caller_view=CallerView()).model_dump(mode="json") == catalog(
        pkg
    ).model_dump(mode="json")


# ---------------------------------------------------------------- stateless
def test_two_catalogs_with_the_same_arguments_are_equal(pkg):
    assert catalog(pkg, search="email").model_dump(mode="json") == catalog(
        pkg, search="email"
    ).model_dump(mode="json")


# ----------------------------------------------------------------
@pytest.mark.parametrize("hide", ["account.plan", "account"])
def test_a_hidden_attribute_is_left_out_of_dimensions_in_its_bare_spelling_too(pkg, hide):
    # "When a caller's view hides `account.plan`, or hides the entity `account`, the bare `plan` of the table
    # `accounts` ... is hidden too: ... the catalog's `dimensions` leave it out."
    assert "plan" in _dimensions(catalog(pkg, name="accounts"), "accounts")
    cat = catalog(pkg, kind="measure", caller_view=CallerView(hidden_names=frozenset([hide])))
    dims = {d for entry in _entries(cat) for d in entry.get("dimensions", [])}
    assert "plan" not in dims and "account.plan" not in dims


def test_exact_lookup_does_not_route_unrelated_measures_or_cache_caller_restrictions(
    pigeon_files, pkg, monkeypatch
):
    from semantic_rails import _catalog
    from semantic_rails.loader import load_package_texts

    full = catalog(pkg)
    fresh = load_package_texts(dict(pigeon_files), root="pigeon").package
    seen = set()
    original = _catalog._grouped_by

    def record(package, measure, reach):
        seen.add(measure.name)
        return original(package, measure, reach)

    monkeypatch.setattr(_catalog, "_grouped_by", record)
    restricted = CallerView(hidden_names=frozenset({"account.plan", "sms_cost"}))
    assert not catalog(fresh, name="sms_cost", caller_view=restricted).entries
    assert not seen
    entry = catalog(fresh, name="emails_sent", caller_view=restricted).entries[0]
    assert "account.plan" not in entry.dimensions and seen == {"emails_sent"}
    assert "account.plan" in catalog(fresh, name="emails_sent").entries[0].dimensions
    catalog(fresh, name="delivery_rate")
    assert seen == {"emails_sent", "emails_delivered"}
    assert catalog(fresh) == full
    assert catalog(fresh, caller_view=ON_USER) == catalog(pkg, caller_view=ON_USER)
