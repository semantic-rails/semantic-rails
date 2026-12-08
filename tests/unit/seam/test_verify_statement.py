"""verify_statement: the check after compile, on the tree.

- item 2: every table a statement reads is the `table:` of a model; anything else fails; a generated series of
  days, which reads no table, is allowed;
- item 3: each place a table that reaches a filtered entity is read carries that entity's condition;
- item 4: no other table is read, except a shared table when the view accepts shared, and a table
  read only for attributes;
- a failure is `not_available`, `not_permitted`, cause `unchecked_read`; its `entity` is null, its
  `names` `[]`, and its fix is the fixed text "This is an engine fault. Report the call."

- entry 58 (items 1 to 4): a CTE under the account table's bare name, the account reads written
  unqualified; the filtered read of the account list, the join whose ON holds the view's condition,
  turned RIGHT or FULL; the account list read under a second spelling (`main.accounts`, or in
  capitals) beside the first. Each is `unchecked_read`.
- entry 110 (item 3, "where it enters its scope"): on `emails_sent` by `account.plan` under a condition on
  account, the restricted read's condition, found by its `SqlParameter` nodes in a join's `on` or in a nested
  select's `where`, moved to the outermost `where`, or dropped from that one read: `unchecked_read`.

- a RIGHT, FULL or CROSS join onto such a table that is not shared, in a statement whose rows nothing else
  removes (`sms_cost` by `account.plan` on Pigeon with `shared: true` on the SMS table, under a condition on
  user with shared accepted), is `unchecked_read`;
- such a table read as a statement's own source of rows (a statement that counts accounts, checked against
  the view of `emails_sent` by `account.plan` under a condition on user) is `unchecked_read`;"""

from __future__ import annotations

import dataclasses

import pytest

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.compiler import build_statements
from semantic_rails.lineage import physical_lineage
from semantic_rails.refusal import NotPermitted
from semantic_rails.seam import bind_view, verify_statement
from semantic_rails.sql_ast import (
    SqlCte,
    SqlJoin,
    SqlLiteral,
    SqlParameter,
    SqlSelect,
    SqlTableRef,
    StatementSet,
    sql_nodes,
)

ACCOUNT = CallerView(
    row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})}
)
USER = CallerView(
    row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})}
)
HIDDEN_ONLY = CallerView(hidden_names=frozenset({"sms_cost"}))

ENGINE_FAULT_FIX = "This is an engine fault. Report the call."

# (package fixture, view, call): calls whose statements must all pass the check
CASES = [
    ("pigeon", ACCOUNT, {"metrics": ["sms_sent"], "by": ["account"]}),
    (
        "pigeon",
        ACCOUNT,
        {
            "metrics": ["emails_sent"],
            "by": ["account.plan"],
            "time": {"from": "2026-01", "to": "2026-03"},
        },
    ),
    ("pigeon", ACCOUNT, {"metrics": ["emails_sent"], "by": ["campaign.account.plan"]}),
    (
        "pigeon",
        ACCOUNT,
        {
            "metrics": ["emails_sent"],
            "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "fill": "zero"},
        },
    ),
    (
        "pigeon",
        ACCOUNT,
        {
            "metrics": ["credit_balance"],
            "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
        },
    ),
    ("pigeon", ACCOUNT, {"metrics": ["delivery_rate"], "by": ["account.region"]}),
    ("pigeon", USER, {"metrics": ["emails_sent"], "by": ["account.plan"]}),
    (
        "pigeon",
        USER,
        {
            "metrics": ["emails_sent"],
            "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
        },
    ),
    ("pigeon", HIDDEN_ONLY, {"metrics": ["sms_sent"], "by": ["account.plan"]}),
    (
        "pigeon_sms_shared",
        CallerView(row_conditions=USER.row_conditions, shared="accept"),
        {"metrics": ["sms_cost"]},
    ),
]
IDS = [
    "account_sms_by_account",
    "account_call_6_1",
    "account_by_campaign_chain",
    "account_fill_zero_spine",
    "account_snapshot_closing_day",
    "account_metric",
    "user_attribute_lookup",
    "user_by_month",
    "hidden_only",
    "user_shared_table",
]


def statement_set(package, routed_call, now, view) -> StatementSet:
    out = build_statements(package, routed_call, now=now, view=view)
    assert isinstance(out, StatementSet), out
    return out


@pytest.mark.parametrize("package_name, view, call", CASES, ids=IDS)
def test_every_statement_built_with_the_bound_view_passes_the_check(
    request, routed, now, package_name, view, call
):
    package = request.getfixturevalue(package_name)
    r = routed(package, call)
    bound = bind_view(package, r, view)
    built = statement_set(package, r, now, bound)
    assert verify_statement(package, built.answer, bound) is None
    for statement in built.statements:
        assert verify_statement(package, statement.tree, bound) is None


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["sms_sent"], "by": ["account"]},
        {"metrics": ["accounts"]},
        {"metrics": ["emails_sent"], "by": ["account.plan"]},
        {
            "metrics": ["credit_balance"],
            "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
        },
    ],
    ids=["sms_by_account", "accounts", "emails_by_plan", "snapshot"],
)
def test_an_answer_built_without_the_view_is_an_unchecked_read(pigeon, routed, now, call):
    r = routed(pigeon, call)
    bound = bind_view(pigeon, r, ACCOUNT)
    unfiltered = statement_set(pigeon, r, now, None)
    out = verify_statement(pigeon, unfiltered.answer, bound)
    assert isinstance(out, NotPermitted)
    assert (out.cause, out.entity, list(out.names)) == ("unchecked_read", None, [])


def test_an_answer_built_without_the_view_under_a_condition_on_user_is_an_unchecked_read(
    pigeon, routed, now
):
    """emails_sent by account.plan under a condition on user; email_sends reaches user and must carry
    its condition, even though the account table is rightly read without one."""
    r = routed(pigeon, {"metrics": ["emails_sent"], "by": ["account.plan"]})
    bound = bind_view(pigeon, r, USER)
    out = verify_statement(pigeon, statement_set(pigeon, r, now, None).answer, bound)
    assert isinstance(out, NotPermitted)
    assert out.cause == "unchecked_read"


def test_an_answer_carrying_another_entitys_condition_is_an_unchecked_read(pigeon, routed, now):
    """Each restricted read carries *that* entity's condition. A statement built through the condition
    on user, checked against the view's condition on account, fails."""
    r = routed(pigeon, {"metrics": ["emails_sent"], "by": ["account.plan"]})
    built_on_user = statement_set(pigeon, r, now, bind_view(pigeon, r, USER)).answer
    out = verify_statement(pigeon, built_on_user, bind_view(pigeon, r, ACCOUNT))
    assert isinstance(out, NotPermitted)
    assert out.cause == "unchecked_read"


def test_the_unchecked_read_fix_is_the_fixed_engine_fault_text(pigeon, routed, now):
    r = routed(pigeon, {"metrics": ["sms_sent"], "by": ["account"]})
    bound = bind_view(pigeon, r, ACCOUNT)
    out = verify_statement(pigeon, statement_set(pigeon, r, now, None).answer, bound)
    assert out.fix == ENGINE_FAULT_FIX


def test_an_answer_reading_a_table_no_model_names_is_an_unchecked_read(pigeon, routed, now):
    r = routed(pigeon, {"metrics": ["sms_sent"], "by": ["account"]})
    bound = bind_view(pigeon, r, ACCOUNT)
    answer = statement_set(pigeon, r, now, bound).answer
    forged = dataclasses.replace(answer, from_table=SqlTableRef("pigeon.not_a_model", "x"))
    out = verify_statement(pigeon, forged, bound)
    assert isinstance(out, NotPermitted)
    assert (out.cause, out.entity, list(out.names), out.fix) == (
        "unchecked_read",
        None,
        [],
        ENGINE_FAULT_FIX,
    )


def test_a_table_no_model_names_is_an_unchecked_read_with_no_condition_in_the_view(
    pigeon, routed, now
):
    """Item 2 holds for every statement: an unmodelled relation always fails."""
    r = routed(pigeon, {"metrics": ["sms_sent"], "by": ["account"]})
    bound = bind_view(pigeon, r, HIDDEN_ONLY)
    answer = statement_set(pigeon, r, now, bound).answer
    forged = dataclasses.replace(answer, from_table=SqlTableRef("pigeon.not_a_model", "x"))
    out = verify_statement(pigeon, forged, bound)
    assert out is not None and out.cause == "unchecked_read"


def test_an_answer_built_without_a_view_passes_against_a_view_with_no_condition(
    pigeon, routed, now
):
    r = routed(pigeon, {"metrics": ["sms_sent"], "by": ["account.plan"]})
    bound = bind_view(pigeon, r, HIDDEN_ONLY)
    assert verify_statement(pigeon, statement_set(pigeon, r, now, None).answer, bound) is None


def test_the_same_statement_and_view_give_the_same_answer_twice(pigeon, routed, now):
    r = routed(pigeon, {"metrics": ["sms_sent"], "by": ["account"]})
    bound = bind_view(pigeon, r, ACCOUNT)
    answer = statement_set(pigeon, r, now, None).answer
    assert verify_statement(pigeon, answer, bound) == verify_statement(pigeon, answer, bound)


# ================================================================
# Trees changed after they were built, each refused by the check (entries 58, 110 and 114 of
# buildrun/cut-probes/uncovered-protected.md). An expression is moved or dropped whole, never
# opened.


def _swap(node, target, new):
    """`node` with the one node `target` (found by identity) put back as `new`. Every part that holds no
    `target` is kept as the same object, so `_swap(tree, x, y) is tree` says `x` was not in it."""
    if node is target:
        return new
    if isinstance(node, (list, tuple)):
        items = [_swap(item, target, new) for item in node]
        return node if all(a is b for a, b in zip(items, node, strict=False)) else type(node)(items)
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        changes = {}
        for field in dataclasses.fields(node):
            if field.init:
                value = getattr(node, field.name)
                swapped = _swap(value, target, new)
                if swapped is not value:
                    changes[field.name] = swapped
        return dataclasses.replace(node, **changes) if changes else node
    return node


def _true():
    return SqlLiteral(value=True, temporal=False)


def _refs_to(tree, package, model: str) -> list:
    """The SqlTableRefs of `tree` that name the table of `model` (as the tree spells it, schema or none)."""
    table = package.models[model].table.split(".")[-1]
    return [
        n
        for n in sql_nodes(tree)
        if isinstance(n, SqlTableRef) and n.name.split(".")[-1].strip('"') == table
    ]


def _unchecked(out) -> bool:
    return isinstance(out, NotPermitted) and (out.cause, out.entity, list(out.names)) == (
        "unchecked_read",
        None,
        [],
    )


def _built_and_accepted(package, routed, now, call, view):
    """(the bound view, the statement set built with it); the unchanged answer passes the check."""
    r = routed(package, call)
    bound = bind_view(package, r, view)
    built = statement_set(package, r, now, bound)
    assert verify_statement(package, built.answer, bound) is None
    return r, bound, built


SMS_BY_ACCOUNT = {"metrics": ["sms_sent"], "by": ["account"]}
EMAILS_BY_PLAN = {"metrics": ["emails_sent"], "by": ["account.plan"]}


# ---------------------------------------------------------------- entry 58: reads the check cannot prove
@pytest.mark.parametrize("body", ["unfiltered_answer", "filtered_answer"])
def test_a_cte_named_like_the_accounts_table_is_an_unchecked_read(pigeon, routed, now, body):
    r, bound, built = _built_and_accepted(pigeon, routed, now, SMS_BY_ACCOUNT, ACCOUNT)
    refs = _refs_to(built.answer, pigeon, "accounts")
    assert refs, "the condition on account reads the account list (its key and attributes)"
    bare = pigeon.models["accounts"].table.split(".")[-1]
    inner = (
        statement_set(pigeon, r, now, None).answer if body == "unfiltered_answer" else built.answer
    )
    forged = built.answer
    for ref in refs:
        forged = _swap(forged, ref, dataclasses.replace(ref, name=bare))
    assert not [
        n
        for n in sql_nodes(forged)
        if isinstance(n, SqlTableRef)
        and n.name != bare
        and n.name.split(".")[-1].strip('"') == bare
    ], "every read of the account list is unqualified"
    forged = dataclasses.replace(forged, ctes=[SqlCte(name=bare, query=inner), *forged.ctes])
    assert _unchecked(verify_statement(pigeon, forged, bound))


def _holds_parameter(expression) -> bool:
    """A placeholder anywhere in `expression`, inside a subquery (`IN (SELECT ...)`) too."""
    return expression is not None and any(
        isinstance(n, SqlParameter) for n in sql_nodes(expression)
    )


@pytest.mark.parametrize("join_type", ["RIGHT", "FULL"])
def test_a_filtered_read_joined_right_or_full_is_an_unchecked_read(pigeon, routed, now, join_type):
    """ "Each place in the tree where a table that reaches a filtered entity is read carries that
    entity's condition ... where it enters its scope." On `sms_sent` by `account` under a condition
    on account, the account list is read with the condition in the ON of the join that reads it, the
    view's placeholders there (found by its `SqlParameter` nodes, inside an `IN` subquery too). A
    RIGHT or a FULL join keeps every row of its table whatever its ON says, so turned RIGHT or FULL
    that read no longer carries the condition where it enters its scope: each changed tree, one join
    at a time, is refused."""
    _, bound, built = _built_and_accepted(pigeon, routed, now, SMS_BY_ACCOUNT, ACCOUNT)
    refs = _refs_to(built.answer, pigeon, "accounts")
    joins = [
        n
        for n in sql_nodes(built.answer)
        if isinstance(n, SqlJoin) and any(n.table is ref for ref in refs) and _holds_parameter(n.on)
    ]
    assert joins, "the account list is read by a join whose ON holds the view's condition"
    for join in joins:
        forged = _swap(built.answer, join, dataclasses.replace(join, join_type=join_type))
        assert forged is not built.answer
        assert _unchecked(verify_statement(pigeon, forged, bound)), join_type


@pytest.mark.parametrize("spelling", ["main", "upper_case"])
def test_the_account_list_read_under_a_second_spelling_beside_the_first_is_an_unchecked_read(
    pigeon, routed, now, spelling
):
    """Beside the account list as the built tree names it, the same table is read under another
    spelling, joined with no condition: `main.accounts`, or the tree's own name in capitals. A check
    that takes the second spelling for another relation finds a relation no model reads; one that
    takes it for the same table finds it read without the account's condition. Either way the
    statement is refused (entry 58: "a second spelling of a filtered table (main.t)")."""
    _, bound, built = _built_and_accepted(pigeon, routed, now, SMS_BY_ACCOUNT, ACCOUNT)
    refs = _refs_to(built.answer, pigeon, "accounts")
    assert refs
    table = pigeon.models["accounts"].table.split(".")[-1]
    name = f"main.{table}" if spelling == "main" else refs[0].name.upper()
    second = SqlJoin(
        join_type="LEFT", table=SqlTableRef(name=name, alias="accounts_99"), on=_true()
    )
    forged = dataclasses.replace(built.answer, joins=[*built.answer.joins, second])
    assert _unchecked(verify_statement(pigeon, forged, bound))


# ---------------------------------------------------------------- A table read only for attributes
ACCOUNTS_TABLE = "pigeon.accounts"
USER_SHARED_ACCEPTED = CallerView(row_conditions=USER.row_conditions, shared="accept")
SMS_COST_BY_PLAN = {"metrics": ["sms_cost"], "by": ["account.plan"]}


@pytest.mark.parametrize("join_type", ["RIGHT", "FULL", "CROSS"])
def test_a_table_read_for_attributes_joined_so_that_it_adds_rows_is_an_unchecked_read(
    pigeon_sms_shared, routed, now, join_type
):
    """Pigeon with `shared: true` on the SMS table, a condition on user, shared accepted: `sms_cost` by
    `account.plan` passes (the SMS table cannot reach user and is shared; the account list cannot
    reach user and is read only for the plan), so no model the call reads is read through a
    condition (`BoundView.conditions` is empty) and the account list is among `unconditioned`, and
    it is not shared.

    Why the changed join adds rows to the answer, shown from the tree and not from an engine. That
    takes away no condition (there is none to take) and no filter or window (the call states none; a
    row leaves the answer only for something the call states), and the check still accepts it: the
    SMS table is shared, the account list is looked up by its left join. Then the answer's join of
    the account list is turned RIGHT or FULL (every account row is kept whatever the ON finds) or
    CROSS (every account row is paired with every SMS row, with no ON). Nothing in the statement
    removes those rows: no `where`, and the call has no `having`."""
    package = pigeon_sms_shared
    _, bound, built = _built_and_accepted(
        package, routed, now, SMS_COST_BY_PLAN, USER_SHARED_ACCEPTED
    )
    assert not bound.conditions, "no model this call reads reaches user"
    assert "accounts" in bound.unconditioned, "the account list is read only for attributes"
    answer = built.answer
    refs = _refs_to(answer, package, "accounts")
    joins = [j for j in answer.joins if any(j.table is ref for ref in refs)]
    assert joins, "the plan is looked up by a join of the one SELECT"
    plain = dataclasses.replace(answer, where=[])
    assert verify_statement(package, plain, bound) is None, (
        "the left lookup with no where is accepted"
    )
    forged = dataclasses.replace(
        plain,
        joins=[
            dataclasses.replace(j, join_type=join_type, on=None if join_type == "CROSS" else j.on)
            if any(j is k for k in joins)
            else j
            for j in plain.joins
        ],
    )
    assert _unchecked(verify_statement(package, forged, bound)), join_type


COUNT_ACCOUNTS = {
    "ungrouped": {"metrics": ["accounts"]},
    "by_plan": {"metrics": ["accounts"], "by": ["account.plan"]},
}


@pytest.mark.parametrize("name", list(COUNT_ACCOUNTS))
def test_a_table_read_for_attributes_read_as_a_statements_own_source_of_rows_is_an_unchecked_read(
    pigeon, routed, now, name
):
    """The view of `emails_sent` by `account.plan` under a condition on user leaves the account list
    unconditioned, read only for attributes ("bind_view puts the account model in unconditioned"). A
    statement that counts the accounts (the measure `accounts`, built with no view, alone or by
    plan) reads the account list and nothing else, as its own source of rows: every account row is
    counted, none of them a visible row's label. Checked against that view it is refused. (The call
    itself is refused by `permit`, cause `cannot_reach`; the check after compile refuses the
    statement too.)"""
    _, bound, _ = _built_and_accepted(pigeon, routed, now, EMAILS_BY_PLAN, USER)
    assert "accounts" in bound.unconditioned
    counted = statement_set(pigeon, routed(pigeon, COUNT_ACCOUNTS[name]), now, None).answer
    assert set(physical_lineage(counted)) == {ACCOUNTS_TABLE}, (
        "the statement reads the account list alone"
    )
    assert _unchecked(verify_statement(pigeon, counted, bound)), name


READING_THE_ACCOUNT_LIST_UNDER_USER = {
    # Grouped by an attribute of the account list, which is read only for it
    "grouped_by_its_attribute": {"metrics": ["emails_sent"], "by": ["account.plan"]},
    # The account list is looked up for the region, so a statement of its own counts the unmatched
    # rows, testing the carried key against that table
    "with_its_unmatched_count": {"metrics": ["emails_sent"], "by": ["account.region"]},
}


@pytest.mark.parametrize("name", list(READING_THE_ACCOUNT_LIST_UNDER_USER))
def test_every_statement_the_builder_writes_reading_the_account_list_for_attributes_is_accepted(
    pigeon, routed, now, name
):
    """Under a condition on user the account list is read only for attributes; every statement of the
    built set (the answer, its lookup the right side of a join that keeps the visible rows, and the
    count of unmatched rows, which reads the account list to test the carried key against it) is
    accepted unchanged, so the rule of 223(b) refuses none of them."""
    _, bound, built = _built_and_accepted(
        pigeon, routed, now, READING_THE_ACCOUNT_LIST_UNDER_USER[name], USER
    )
    assert "accounts" in bound.unconditioned
    assert ACCOUNTS_TABLE in physical_lineage(built.answer), "the answer reads the account list"
    if name == "with_its_unmatched_count":
        counts = [s for s in built.statements if "unmatched" in s.purposes]
        assert any(ACCOUNTS_TABLE in physical_lineage(s.tree) for s in counts), (
            "a count statement tests the carried key against the account list"
        )
    for statement in built.statements:
        assert verify_statement(pigeon, statement.tree, bound) is None, statement.purposes


# ---------------------------------------------------------------- entry 110: where the condition stands
def _has_parameter(expression) -> bool:
    return any(
        isinstance(n, SqlParameter) for n in sql_nodes(expression, descend_into_queries=False)
    )


def _condition_places(tree) -> list[tuple]:
    """Each place a restricted read's condition is written, found by its SqlParameter nodes: (the SqlJoin, its
    `on`) when the join's own condition holds a parameter, or (the SqlSelect, the `where` item) for a select
    nested in `tree` (a subquery's or a CTE's) whose own `where` item holds one. The outermost `where` is not a
    place here: the condition is to be moved there."""
    places = []
    for node in sql_nodes(tree):
        if isinstance(node, SqlJoin) and node.on is not None and _has_parameter(node.on):
            places.append((node, node.on))
        elif isinstance(node, SqlSelect) and node is not tree:
            places.extend((node, item) for item in node.where if _has_parameter(item))
    return places


def _without(tree, holder, conjunct):
    """`tree` with `conjunct` taken out of the one read that holds it (a join's `on` becomes TRUE)."""
    if isinstance(holder, SqlJoin):
        emptied = dataclasses.replace(holder, on=_true())
    else:
        emptied = dataclasses.replace(
            holder, where=[item for item in holder.where if item is not conjunct]
        )
    out = _swap(tree, holder, emptied)
    assert out is not tree
    return out


def test_a_restricted_reads_condition_moved_to_the_outermost_where_is_an_unchecked_read(
    pigeon, routed, now
):
    """Each place a restricted table is read "carries that entity's condition ... where it enters its
    scope". On `emails_sent` by `account.plan` under a condition on account, the account list is
    looked up by a left join, so its condition stands in that join or in the select that reads it,
    not in the outermost `where`. Each such conjunct, moved to the outermost `where`, gives a tree
    the check refuses (entry 110: "moved from ON to WHERE")."""
    _, bound, built = _built_and_accepted(pigeon, routed, now, EMAILS_BY_PLAN, ACCOUNT)
    places = _condition_places(built.answer)
    assert places, "a looked-up read carries its condition where it enters its scope"
    for holder, conjunct in places:
        moved = _without(built.answer, holder, conjunct)
        moved = dataclasses.replace(moved, where=[*moved.where, conjunct])
        assert _unchecked(verify_statement(pigeon, moved, bound)), type(holder).__name__


def test_a_restricted_reads_condition_dropped_from_that_one_read_is_an_unchecked_read(
    pigeon, routed, now
):
    """The same places, the conjunct dropped from the one read that holds it and put nowhere else; the
    other reads keep theirs. The tree is refused (entry 110: "a predicate dropped from one read").
    """
    _, bound, built = _built_and_accepted(pigeon, routed, now, EMAILS_BY_PLAN, ACCOUNT)
    places = _condition_places(built.answer)
    assert places
    for holder, conjunct in places:
        assert _unchecked(
            verify_statement(pigeon, _without(built.answer, holder, conjunct), bound)
        ), type(holder).__name__


# ---------------------------------------------------------------- entry 114: a side statement is checked too
SIDE_CALLS = {
    # With a window and a grain, the snapshot's table has its data_through read by a statement of
    # its own
    "data_through": {
        "metrics": ["credit_balance"],
        "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
    },
    # A lookup's counts are a statement of their own (tests/unit/sql/test_statement_set.py holds
    # that this call has one)
    "unmatched": {
        "metrics": ["sms_sent"],
        "by": ["account.plan"],
        "time": {"from": "2026-01", "to": "2026-03"},
    },
}


@pytest.mark.parametrize("purpose", list(SIDE_CALLS))
def test_a_side_statement_built_without_the_view_is_an_unchecked_read(pigeon, routed, now, purpose):
    """Point 4 ("for every statement the engine will run for the call ... the `data_through` query and
    the counts of unmatched rows"), item 3 (every count a reply carries, `data_through` among them,
    is computed on visible rows only): the same statement built with no view reads the restricted
    table with no condition and is refused, while the one built with the view passes (entry 114: "a
    refusal of a side read refuses the whole answer")."""
    r, bound, built = _built_and_accepted(pigeon, routed, now, SIDE_CALLS[purpose], ACCOUNT)
    assert all(
        verify_statement(pigeon, s.tree, bound) is None
        for s in built.statements
        if purpose in s.purposes
    )
    bare = [s for s in statement_set(pigeon, r, now, None).statements if purpose in s.purposes]
    assert bare, purpose
    for statement in bare:
        assert _unchecked(verify_statement(pigeon, statement.tree, bound)), statement.purposes
