"""Compositions that build on each other: an inline composition may name one given before it.

An earlier composition is read as if its formula were written out in place, with a filter on it
carried onto every name under it, so every rule of a formula holds on the governed names beneath.
Each entry stays a result column and the reply stays `composed`.
"""

from __future__ import annotations

import pytest

from semantic_rails import query

PAID = {"paid": "orders where status = 'paid'"}
CHAINED_SHARE = ["orders", PAID, {"paid_share": "100 * paid / orders"}]
ONE_ENTRY_SHARE = [{"paid_share": "100 * (orders where status = 'paid') / orders"}]


def test_a_single_inline_ratio_with_a_filtered_operand_is_composed(shop):
    result = query(shop.package, {"metrics": ONE_ENTRY_SHARE}, connection=shop.connection)
    assert (result.verdict, result.reason) == ("composed", None), result.message
    assert result.rows == [[pytest.approx(80.0)]]


@pytest.mark.parametrize("by", [[], ["customer.tier"]], ids=["whole", "by_tier"])
def test_a_chained_ratio_equals_the_ratio_written_in_one_entry(shop, by):
    chained = query(shop.package, {"metrics": CHAINED_SHARE, "by": by}, connection=shop.connection)
    single = query(shop.package, {"metrics": ONE_ENTRY_SHARE, "by": by}, connection=shop.connection)
    assert chained.verdict == "composed", chained.message
    assert single.verdict == "composed", single.message
    assert chained.rows is not None and single.rows is not None
    assert [row[: len(by)] + row[-1:] for row in chained.rows] == [
        [*row[: len(by)], pytest.approx(row[-1])] for row in single.rows
    ]
    assert [c.name for c in chained.columns] == [*by, "orders", "paid", "paid_share"]


def test_order_and_having_name_a_chained_column(shop):
    call = {
        "metrics": CHAINED_SHARE,
        "by": ["customer.tier"],
        "order": ["paid_share desc"],
        "having": ["paid_share > 70"],
    }
    result = query(shop.package, call, connection=shop.connection)
    assert result.verdict == "composed", result.message
    assert result.rows == [["basic", 1, 1, 100.0], [None, 1, 1, 100.0]]


@pytest.mark.parametrize(
    ("metrics", "written_out", "value"),
    [
        (
            ["orders", PAID, {"paid_north": "paid where region.name = 'North'"}],
            "orders where status = 'paid' and region.name = 'North'",
            2,
        ),
        (
            ["orders", PAID, {"paid_share": "100 * paid / orders"}, {"rest": "100 - paid_share"}],
            "100 - 100 * (orders where status = 'paid') / orders",
            20.0,
        ),
    ],
    ids=["filtered_alias", "three_deep"],
)
def test_a_chain_answers_what_its_formula_written_out_answers(shop, metrics, written_out, value):
    chained = query(shop.package, {"metrics": metrics}, connection=shop.connection)
    single = query(shop.package, {"metrics": [{"x": written_out}]}, connection=shop.connection)
    assert chained.verdict == "composed", chained.message
    assert single.rows == [[pytest.approx(value)]]
    assert chained.rows is not None and chained.rows[0][-1] == pytest.approx(value)


def test_composed_columns_hold_the_expanded_formula_over_governed_names(shop):
    """The expr of a chained column is its formula written out, and can be sent as it is."""
    chained = query(shop.package, {"metrics": CHAINED_SHARE}, dry_run=True)
    single = query(shop.package, {"metrics": ONE_ENTRY_SHARE}, dry_run=True)
    assert chained.verdict == "composed", chained.message
    columns = {c.name: c for c in chained.composed_columns}
    assert set(columns) == {"paid", "paid_share"}
    assert columns["paid_share"].expr == single.composed_columns[0].expr
    assert columns["paid"].expr == "orders where status = 'paid'"
    assert columns["paid_share"].base_definitions == ["orders"]
    resent = query(shop.package, {"metrics": [{"again": columns["paid_share"].expr}]}, dry_run=True)
    assert resent.verdict == "composed", resent.message


def test_a_chain_over_a_governed_metric_lists_every_definition_under_it(shop):
    metrics = [{"per_order": "revenue_per_order"}, {"doubled": "2 * per_order"}]
    result = query(shop.package, {"metrics": metrics}, dry_run=True)
    assert result.verdict == "composed", result.message
    doubled = next(c for c in result.composed_columns if c.name == "doubled")
    assert set(doubled.base_definitions) == {"revenue_per_order", "revenue", "orders"}


ORDER_FAULTS = {
    "self": (
        [{"loop": "loop + orders"}],
        "metrics[0]",
        "loop names itself",
        "a composed column cannot name itself",
    ),
    "self_filtered": (
        [{"loop": "loop where status = 'paid'"}],
        "metrics[0]",
        "loop names itself",
        "a composed column cannot name itself",
    ),
    "self_after_a_chain": (
        [PAID, {"loop": "paid + loop"}],
        "metrics[1]",
        "loop names itself",
        "a composed column cannot name itself",
    ),
    "self_named_like_a_measure": (
        [{"revenue": "revenue where status = 'paid'"}],
        "metrics[0]",
        "revenue is the name of a definition.",
        "choose a name no definition uses",
    ),
    "self_named_like_a_metric": (
        [{"revenue_per_order": "2 * revenue_per_order"}],
        "metrics[0]",
        "revenue_per_order is the name of a definition.",
        "choose a name no definition uses",
    ),
    "repeated_composition_naming_the_first": (
        [PAID, {"paid": "2 * paid"}],
        "metrics[1]",
        "paid names a result column metrics[0] already names.",
        "rename it or remove it: every result column has its own name",
    ),
    "forward": (
        [{"paid_share": "100 * paid / orders"}, PAID],
        "metrics[0]",
        "paid_share names paid, which metrics gives later",
        "give paid before paid_share: a composed column may name only the composed columns before it",
    ),
    "two_step_cycle": (
        [{"a": "b + orders"}, {"b": "a + orders"}],
        "metrics[0]",
        "a names b, which metrics gives later",
        "give b before a: a composed column may name only the composed columns before it",
    ),
    "filter_on_a_distinct_count": (
        [
            "orders",
            {"buyers": "count_distinct(customer)"},
            {"paid_buyers": "buyers where status = 'paid'"},
        ],
        "metrics[2]",
        "a filter on buyers cannot reach count_distinct or conversion",
        "write the condition inside buyers",
    ),
    "filter_on_a_column_with_no_name": (
        [{"hundred": "100"}, {"paid_hundred": "2 * (hundred where status = 'paid') + orders"}],
        "metrics[1]",
        "a filter on hundred has nothing to filter: hundred names no measure or metric",
        "write the condition on a measure or a metric",
    ),
    "shadows_a_measure": (
        [{"revenue": "orders * 2"}],
        "metrics[0]",
        "revenue is the name of a definition.",
        "choose a name no definition uses",
    ),
    "shadows_a_metric": (
        [{"revenue_per_order": "revenue / orders"}],
        "metrics[0]",
        "revenue_per_order is the name of a definition.",
        "choose a name no definition uses",
    ),
}


@pytest.mark.parametrize(
    ("metrics", "at", "problem", "fix"), ORDER_FAULTS.values(), ids=ORDER_FAULTS
)
def test_a_composition_that_cannot_be_read_is_invalid_at_its_place(shop, metrics, at, problem, fix):
    result = query(shop.package, {"metrics": metrics}, connection=shop.connection)
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem, e.fix) for e in result.errors] == [(at, problem, fix)]


def test_a_composition_that_names_itself_is_reported_beside_the_other_faults(shop):
    call = {"metrics": [{"loop": "loop + orders"}], "order": ["nothing"]}
    result = query(shop.package, call, dry_run=True)
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem) for e in result.errors] == [
        ("metrics[0]", "loop names itself"),
        ("order[0]", "nothing is not a result column."),
    ]


def test_a_formula_that_does_not_read_says_it_may_name_earlier_new_names(shop):
    result = query(shop.package, {"metrics": ["orders", {"x": "orders +"}]}, dry_run=True)
    assert result.verdict == "invalid_request"
    assert [(e.at, e.fix) for e in result.errors] == [
        (
            "metrics[1]",
            "a formula over defined names and earlier new names, such as "
            "emails_sent / sending_accounts",
        )
    ]


@pytest.mark.parametrize(
    "metrics",
    [["orders", {"orders": "orders * 2"}], ["orders", {"x": "orders * 2"}, {"orders": "revenue"}]],
    ids=["names_itself", "named_before_it"],
)
def test_a_composition_named_like_an_entry_before_it_is_a_duplicate_not_a_definition(shop, metrics):
    """The plain entry gives the name first: the composition shadows it and repeats it."""
    result = query(shop.package, {"metrics": metrics}, dry_run=True)
    at = f"metrics[{len(metrics) - 1}]"
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem) for e in result.errors] == [
        (at, "orders is the name of a definition."),
        (at, "orders names a result column metrics[0] already names."),
    ]


def _bracketed(last: int) -> list[str | dict[str, str]]:
    """a0 = orders, and each a<k> = 2 * (a<k-1> + 1): one more bracket per step written out."""
    return [{"a0": "orders"}, *({f"a{k}": f"2 * (a{k - 1} + 1)"} for k in range(1, last + 1))]


def test_a_chain_whose_written_out_formula_nests_too_many_brackets_is_invalid(shop):
    """The written-out formula is the reply's expr, sent again as one composition."""
    under = query(shop.package, {"metrics": _bracketed(24)}, dry_run=True)
    assert under.verdict == "composed", under.message
    expr = under.composed_columns[-1].expr
    resent = query(shop.package, {"metrics": [{"again": expr}]}, dry_run=True)
    assert resent.verdict == "composed", resent.errors
    result = query(shop.package, {"metrics": _bracketed(25)}, dry_run=True)
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem, e.fix) for e in result.errors] == [
        ("metrics[25]", "a25 nests too deep", "name fewer composed columns inside a25")
    ]


def test_a_chain_whose_written_out_tree_nests_too_deep_is_invalid(shop):
    """A long sum is a deep tree with no bracket; a few more terms on it, written out, pass the
    depth a formula read from one text may have."""
    long_sum = " + ".join(["orders"] * 110)
    under = query(
        shop.package, {"metrics": [{"a0": long_sum}, {"a1": "a0" + " + 1" * 5}]}, dry_run=True
    )
    assert under.verdict == "composed", under.errors
    result = query(
        shop.package, {"metrics": [{"a0": long_sum}, {"a1": "a0" + " + 1" * 15}]}, dry_run=True
    )
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem, e.fix) for e in result.errors] == [
        ("metrics[1]", "a1 nests too deep", "name fewer composed columns inside a1")
    ]


@pytest.mark.parametrize(
    "metrics",
    [
        [{"rate": "revenue / orders"}, "orders"],
        [{"rate": "revenue / orders"}, "revenue", "orders"],
        [{"twice": "revenue_per_order * 2"}, "revenue_per_order"],
        [{"rest": "revenue - orders"}, {"share": "100 * rest / revenue"}, "revenue"],
    ],
    ids=["one_part_after", "both_parts_after", "a_metric_after", "a_chain_then_a_part"],
)
def test_a_composition_given_before_a_measure_it_names_reads_the_measure(shop, metrics):
    """A plain entry given later is a measure or a metric, not a composition: the call answers
    as the same columns in the other order."""
    plain = [entry for entry in metrics if isinstance(entry, str)]
    composed = [entry for entry in metrics if not isinstance(entry, str)]
    call = {"metrics": metrics, "by": ["status"]}
    result = query(shop.package, call, connection=shop.connection)
    reordered = query(
        shop.package, {"metrics": plain + composed, "by": ["status"]}, connection=shop.connection
    )
    assert (result.verdict, result.errors) == ("composed", []), result.errors
    assert reordered.verdict == "composed", reordered.errors
    names = [c.name for c in result.columns]
    again = [c.name for c in reordered.columns]
    assert names[0] == again[0] == "status"
    assert result.rows is not None and reordered.rows is not None
    for row, other in zip(result.rows, reordered.rows, strict=True):
        by_name = dict(zip(names, row, strict=True))
        assert by_name == pytest.approx(dict(zip(again, other, strict=True)))


def test_a_name_the_package_disallows_is_refused_as_a_new_name(shop):
    """graph.yml disallows cust_no for customer."""
    metrics = ["orders", {"cust_no": "revenue / orders"}]
    result = query(shop.package, {"metrics": metrics}, connection=shop.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "forbidden_by_rule",
        "cust_no",
    )
    assert result.message == (
        "cust_no is a name the package disallows for customer; choose another name for the column."
    )
    assert [(i.send, i.means) for i in result.instead] == [
        (None, "choose another name for the composed column")
    ]


@pytest.mark.parametrize(
    ("metrics", "reason"),
    [
        (
            [
                {"per_customer": "avg(revenue per customer)"},
                {"top": "max(per_customer per region)"},
            ],
            "forbidden_by_rule",
        ),
        (["orders", PAID, {"x": "sum(amount) / paid"}], "raw_column"),
    ],
    ids=["statistic_over_a_chained_statistic", "raw_column_in_a_chain"],
)
def test_the_rules_of_a_formula_hold_through_a_chain(shop, metrics, reason):
    result = query(shop.package, {"metrics": metrics}, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", reason)


def _doubling(last: int) -> list[str | dict[str, str]]:
    """orders, a1 = orders + orders, and each a<k> = a<k-1> + a<k-1> up to a<last>."""
    chain: list[str | dict[str, str]] = ["orders", {"a1": "orders + orders"}]
    chain += [{f"a{k}": f"a{k - 1} + a{k - 1}"} for k in range(2, last + 1)]
    return chain


def _size_fault(name: str) -> tuple[str, str]:
    return (
        f"with {name}, the compositions of this call hold more than 2,000 terms in all, "
        "written out",
        "name fewer composed columns, or write shorter formulas",
    )


def test_a_chain_that_expands_past_the_size_limit_is_invalid(shop):
    """a<k> holds 2^(k+1) - 1 terms written out; a2 to a8 hold 1,009 in all, a2 to a9 2,032.
    a1 names no composition, so it is not counted."""
    under = query(shop.package, {"metrics": _doubling(8)}, dry_run=True)
    assert under.verdict == "composed", under.message
    result = query(shop.package, {"metrics": _doubling(11)}, dry_run=True)
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem, e.fix) for e in result.errors] == [("metrics[9]", *_size_fault("a9"))]


@pytest.mark.parametrize(("count", "refused"), [(3, None), (4, 12), (200, 12)])
def test_the_size_limit_holds_for_the_compositions_of_a_call_in_all(shop, count, refused):
    """b0 = orders, each b<k> = b<k-1> + b<k-1> to b8 (1,012 terms), then entries of 257
    terms each: three fit under 2,000 in all, the fourth does not. Only the entry that takes the
    call past the limit is refused, however many follow it."""
    chain: list[str | dict[str, str]] = [{"b0": "orders"}]
    chain += [{f"b{k}": f"b{k - 1} + b{k - 1}"} for k in range(1, 9)]
    chain += [{f"m{k}": f"b7 + {k}"} for k in range(count)]
    result = query(shop.package, {"metrics": chain}, dry_run=True)
    if refused is None:
        assert result.verdict == "composed", result.message
        return
    assert result.verdict == "invalid_request"
    name = f"m{refused - 9}"
    assert [(e.at, e.problem, e.fix) for e in result.errors] == [
        (f"metrics[{refused}]", *_size_fault(name))
    ]
