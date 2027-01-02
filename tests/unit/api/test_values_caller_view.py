"""The public API: what `values` returns when the caller's view stops it.

Rules held, on Pigeon, with a small fake executor that records what it is sent, or with no
connection at all where the refusal is the warehouse's:
- "A hidden attribute, or one whose table cannot reach a filtered entity: `code` `"not_permitted"`, the object
  filled (`cause` `hidden_name` or `cannot_reach`, `entity`, `names` holding the attribute as asked, `fix`),
  `values` empty, `total` 0, nothing sent."
- "A row condition on a warehouse, or through an executor, that binds nothing: `code` `"unsupported"`,
  `not_permitted` null, `values` empty, `total` 0, nothing sent."
- "On every other refusal `not_permitted` is null."
- The page that refuses is still a page: `name` is the attribute as asked, `count_of` is null ("null
  on a refusal"), `offset` and `limit` are as used, and no warehouse error is reported, since
  nothing was sent. No value of the caller's condition is in it."""

from __future__ import annotations

import json

import pytest

from semantic_rails import ArgumentInvalid, CallerView, RowCondition, Values, query, values
from semantic_rails.refusal import NotPermitted

SECRET = "condition-value-51c07e"  # a value of the caller's row condition
ON_USER = CallerView(
    row_conditions={"user": RowCondition(where="country = :country", params={"country": SECRET})}
)
ON_ACCOUNT = CallerView(
    row_conditions={"account": RowCondition(where="region = :region", params={"region": SECRET})}
)
FAULT = {
    "store": RowCondition(where="region = :region", params={"region": "West"})
}  # no such entity


class Recording:
    """A fake executor: it records every statement it is sent and raises, so no page can be made of rows."""

    def __init__(self, *, supports_parameters=None):
        self.calls: list[tuple[str, object]] = []
        if supports_parameters is not None:  # absent unless given: "read as false when absent"
            self.supports_parameters = supports_parameters

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        raise RuntimeError("the fake executor answers nothing")


def hide(*names: str, **kw) -> CallerView:
    return CallerView(hidden_names=frozenset(names), **kw)


def refused_page(page, attribute: str, code: str) -> dict:
    """Returns its dump."""
    assert isinstance(page, Values)
    assert (page.name, page.count_of) == (attribute, None)
    assert (page.values, page.total, page.warehouse_error) == ([], 0, None)
    assert (page.offset, page.limit) == (0, 50)
    assert page.refusal is not None and page.refusal.code == code
    assert page.refusal.message and page.refusal.fix
    out = page.model_dump(mode="json")
    assert SECRET not in json.dumps(out)
    return out


def not_permitted(page, attribute: str, cause: str, entity) -> None:
    out = refused_page(page, attribute, "not_permitted")
    carried = page.refusal.not_permitted
    assert isinstance(carried, NotPermitted)
    assert (carried.cause, carried.entity, carried.names) == (cause, entity, [attribute])
    assert carried.fix
    assert set(out["refusal"]["not_permitted"]) == {"cause", "entity", "names", "fix"}


# ---------------------------------------------------------------- not_permitted
@pytest.mark.parametrize("supports", [True, None], ids=["binds", "binds nothing"])
def test_a_hidden_attribute_is_not_permitted_and_nothing_is_sent(pkg, supports):
    fake = Recording(supports_parameters=supports)
    page = values(pkg, "account.plan", connection=fake, caller_view=hide("account.plan"))
    not_permitted(page, "account.plan", "hidden_name", None)
    assert fake.calls == []


@pytest.mark.parametrize("attribute", ["account.plan", "campaign.channel"])
def test_an_attribute_whose_table_cannot_reach_a_filtered_entity_is_not_permitted_and_nothing_is_sent(
    pkg, attribute
):
    # Worked: under a condition on user, "`values account.plan` | `not_permitted`, cause
    # `cannot_reach`, entity `user`"; "Only `users` and `email_sends` reach user", so the campaign
    # list cannot
    fake = Recording(supports_parameters=True)
    page = values(pkg, attribute, connection=fake, caller_view=ON_USER)
    not_permitted(page, attribute, "cannot_reach", "user")
    assert fake.calls == []


def test_the_object_is_the_one_a_query_refusal_carries(pkg):
    # "The list refusal carries the same `not_permitted` object a query refusal does"; "the object a
    # query refusal carries". The account list under a condition on user, listed and counted: the
    # same class, cause and entity; `names` is what each was asked
    page = values(
        pkg, "account.plan", connection=Recording(supports_parameters=True), caller_view=ON_USER
    )
    reply = query(pkg, {"metrics": ["accounts"]}, dry_run=True, caller_view=ON_USER)
    listed, counted = page.refusal.not_permitted, reply.not_permitted
    assert type(listed) is type(counted)
    assert (
        (listed.cause, listed.entity) == (counted.cause, counted.entity) == ("cannot_reach", "user")
    )
    assert (listed.names, counted.names) == (["account.plan"], ["accounts"])


def test_a_refusal_for_the_view_needs_no_connection(pkg):
    not_permitted(
        values(pkg, "account.plan", caller_view=ON_USER), "account.plan", "cannot_reach", "user"
    )


# ---------------------------------------------------------------- unsupported
@pytest.mark.parametrize(
    "attribute, view",
    [("account.plan", ON_ACCOUNT), ("account.region", ON_ACCOUNT), ("user.country", ON_USER)],
    ids=["account.plan", "account.region", "user.country"],
)
def test_on_a_warehouse_that_binds_nothing_a_listing_under_a_row_condition_is_unsupported(
    pkg_on_athena, attribute, view
):
    # each attribute's table reaches the filtered entity, so only the binding stops the listing
    out = refused_page(values(pkg_on_athena, attribute, caller_view=view), attribute, "unsupported")
    assert out["refusal"]["not_permitted"] is None


@pytest.mark.parametrize("supports", [None, False], ids=["absent", "false"])
@pytest.mark.parametrize("package", ["pkg", "pkg_on_athena"])
def test_through_an_executor_that_binds_nothing_a_listing_under_a_row_condition_is_unsupported(
    request, package, supports
):
    fake = Recording(supports_parameters=supports)
    out = refused_page(
        values(
            request.getfixturevalue(package), "user.country", connection=fake, caller_view=ON_USER
        ),
        "user.country",
        "unsupported",
    )
    assert out["refusal"]["not_permitted"] is None
    assert fake.calls == []


@pytest.mark.parametrize("package", ["pkg", "pkg_on_athena"])
def test_unsupported_is_only_for_a_listing_that_would_otherwise_have_run(request, package):
    # "`unsupported` is only for a call that would otherwise have run": the same listing through an
    # executor that binds is sent, its condition's value apart from the text
    fake = Recording(supports_parameters=True)
    page = values(
        request.getfixturevalue(package), "user.country", connection=fake, caller_view=ON_USER
    )
    assert page.refusal is None and fake.calls
    sql, params = fake.calls[0]
    assert SECRET in list(params) and SECRET not in sql


@pytest.mark.parametrize("package_uses_adbc", [False, True])
def test_snowflake_row_filters_use_the_callers_connection_options(
    pigeon_texts, package_uses_adbc, monkeypatch
):
    from unittest.mock import Mock

    from semantic_rails.loader import load_package_texts

    manifest = "package: pigeon\nwarehouse: snowflake\nschema: pigeon\ntimezone: UTC\n"
    adbc = {"account": "example", "user": "reader", "password_env": "EXAMPLE_PASSWORD"}
    if package_uses_adbc:
        manifest += "connection: {account: example, user: reader, password_env: EXAMPLE_PASSWORD}\n"
    package = load_package_texts({**pigeon_texts, "package.yml": manifest}).package
    assert package is not None
    override = {"account": "other", "user": "reader", "token": "t"} if package_uses_adbc else adbc
    adapter = Mock(supports_parameters=True)
    # the type of the column that the view compares with its value, then the values
    adapter.query_prepared.side_effect = [[{"takes0": "VARCHAR(16777216)[LOB]"}], []]
    open_adapter = Mock(return_value=adapter)
    monkeypatch.setattr("semantic_rails._connection.open_adapter", open_adapter)

    out = query(
        package,
        {"metrics": ["accounts"]},
        caller_view=ON_ACCOUNT,
        dry_run=True,
        connection=override,
    )
    open_adapter.assert_not_called()
    page = values(package, "account.plan", caller_view=ON_ACCOUNT, connection=override)
    assert out.verdict == "defined" and page.refusal is None and page.warehouse_error is None
    open_adapter.assert_called_once()
    assert open_adapter.call_args.args[1]["account"] == override["account"]
    call = adapter.query_prepared.call_args
    assert SECRET in call.kwargs["parameters"] and SECRET not in call.args[0].sql


@pytest.mark.parametrize(
    "view",
    [CallerView(), CallerView(sees_sql=False), hide("sms_cost")],
    ids=["a view that changes nothing", "sees_sql false", "another name hidden"],
)
def test_a_view_with_no_row_condition_is_not_refused_by_an_executor_that_binds_nothing(pkg, view):
    # the refusal is for a statement that has parameters, and only a row condition gives it any
    fake = Recording()
    page = values(pkg, "account.plan", connection=fake, caller_view=view)
    assert page.refusal is None and fake.calls


# ---------------------------------------------------------------- the order
@pytest.mark.parametrize(
    "hidden", [(), ("account.plan",)], ids=["a fault alone", "a fault and a hidden name"]
)
def test_a_fault_in_the_view_raises_argument_invalid_before_anything_else(
    pkg, pkg_on_athena, hidden
):
    # "A fault in the view raises `ArgumentInvalid`; then `not_permitted`; then `unsupported`". Its
    # findings have file and line null
    view = CallerView(hidden_names=frozenset(hidden), row_conditions=FAULT)
    fake = Recording()
    for run in (
        lambda: values(pkg, "account.plan", connection=fake, caller_view=view),
        lambda: values(pkg_on_athena, "account.plan", caller_view=view),
    ):
        with pytest.raises(ArgumentInvalid) as caught:
            run()
        assert caught.value.findings
        assert all((f.file, f.line) == (None, None) for f in caught.value.findings)
    assert fake.calls == []


def test_on_a_warehouse_that_binds_nothing_a_table_that_cannot_reach_is_not_permitted_not_unsupported(
    pkg_on_athena,
):
    not_permitted(
        values(pkg_on_athena, "account.plan", caller_view=ON_USER),
        "account.plan",
        "cannot_reach",
        "user",
    )


def test_on_a_warehouse_that_binds_nothing_a_hidden_attribute_under_a_row_condition_is_not_permitted(
    pkg_on_athena,
):
    view = hide("account.plan", row_conditions=ON_ACCOUNT.row_conditions)
    not_permitted(
        values(pkg_on_athena, "account.plan", caller_view=view),
        "account.plan",
        "hidden_name",
        None,
    )


@pytest.mark.parametrize("supports", [None, False], ids=["absent", "false"])
def test_through_an_executor_that_binds_nothing_a_table_that_cannot_reach_is_not_permitted_not_unsupported(
    pkg, supports
):
    fake = Recording(supports_parameters=supports)
    not_permitted(
        values(pkg, "account.plan", connection=fake, caller_view=ON_USER),
        "account.plan",
        "cannot_reach",
        "user",
    )
    assert fake.calls == []


# ---------------------------------------------------------------- every other refusal
@pytest.mark.parametrize(
    "view", [None, CallerView()], ids=["no view", "a view that changes nothing"]
)
def test_a_name_that_is_no_attribute_is_refused_with_not_permitted_null(pkg, view):
    # "A name that is not an attribute gives an empty page and the refusal `not_an_attribute`"; "On
    # every other refusal `not_permitted` is null"
    fake = Recording()
    page = values(pkg, "emails_sent", connection=fake, caller_view=view)
    assert (page.refusal.code, page.refusal.not_permitted) == ("not_an_attribute", None)
    assert page.model_dump(mode="json")["refusal"]["not_permitted"] is None
    assert page.values == [] and fake.calls == []


def test_an_entity_name_respects_caller_view_row_conditions_and_hidden_names(pkg):
    fake = Recording(supports_parameters=True)
    # account cannot reach user under ON_USER -> not_permitted, nothing sent
    not_permitted(
        values(pkg, "account", connection=fake, caller_view=ON_USER),
        "account",
        "cannot_reach",
        "user",
    )
    assert fake.calls == []
    # hidden entity -> not_permitted, nothing sent
    not_permitted(
        values(pkg, "account", connection=fake, caller_view=hide("account")),
        "account",
        "hidden_name",
        None,
    )
    assert fake.calls == []
    # entity with row condition on itself -> binds parameter safely
    page = values(pkg, "account", connection=fake, caller_view=ON_ACCOUNT)
    assert page.refusal is None and fake.calls
    sql, params = fake.calls[0]
    assert SECRET in list(params) and SECRET not in sql
