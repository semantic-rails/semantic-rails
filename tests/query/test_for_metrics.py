"""A `for` entry that names a metric reads a member with no row as the metric's own column does: a
count and a sum that may be added up read 0, a statistic and a ratio read blank, which passes no
test, and a formula reads what it makes of those.

The package: `members` (Bo and Gus never came; Gus paid nothing either), `visits` (Cy came once,
to no class; Fay's one visit has blank minutes) and `payments`.
"""

import pytest

from semantic_rails import CallerView, query, render_text

GRAPH = """\
entities: [member, visit, payment]
links: {visit -> member: visits, payment -> member: payments}
"""
MODELS = {
    "members": """\
table: members
keys: {member_id: primary member}
dimensions: [name, plan]
measures: {members: count()}
""",
    "visits": """\
table: visits
keys: {visit_id: primary visit, member_id: foreign member}
clocks: [visited_on]
dimensions: [kind]
measures:
  visits: count()
  minutes_sum: sum(minutes)
  minutes_blank: {is: sum(minutes), empty: blank}
  average: avg(minutes)
""",
    "payments": """\
table: payments
keys: {payment_id: primary payment, member_id: foreign member}
clocks: [paid_on]
measures: {payments: count(), paid: sum(amount)}
""",
}
METRICS = """\
same_visits: visits
class_visits: visits where kind = 'class'
full_visits: visits where member.plan = 'full'
same_minutes: minutes_sum
same_blank: minutes_blank
same_average: average
minutes_per_visit: minutes_sum / visits
other_visits: visits - class_visits
visits_and_payments: visits + payments
visits_less_payments: visits - payments
half_hours: minutes_sum / 30
idle_members: {is: members, for: [member with same_visits = 0]}
"""
TABLES = {
    "members": (
        [("member_id", "int"), ("name", "text"), ("plan", "text")],
        [
            (1, "Ann", "full"),
            (2, "Bo", "full"),
            (3, "Cy", "full"),
            (4, "Di", "guest"),
            (6, "Fay", "full"),
            (7, "Gus", "guest"),
        ],
    ),
    "visits": (
        [
            ("visit_id", "int"),
            ("member_id", "int"),
            ("kind", "text"),
            ("minutes", "int?"),
            ("visited_on", "date"),
        ],
        [
            (1, 1, "class", 30, "2026-03-02"),
            (2, 1, "free", 90, "2026-03-09"),
            (3, 4, "class", 20, "2026-03-07"),
            (4, 3, "free", 45, "2026-02-10"),
            (5, 6, "class", None, "2026-03-12"),
        ],
    ),
    "payments": (
        [("payment_id", "int"), ("member_id", "int"), ("amount", "int"), ("paid_on", "date")],
        [
            (1, 1, 7, "2026-02-15"),
            (2, 1, 50, "2026-03-01"),
            (3, 2, 20, "2026-03-05"),
            (4, 3, 5, "2026-03-22"),
        ],
    ),
}
EVERYONE = ["Ann", "Bo", "Cy", "Di", "Fay", "Gus"]


@pytest.fixture(scope="module")
def ask(verifier_warehouse):
    package = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, metrics=METRICS)

    def reply(call, **options):
        result = query(package, call, connection=verifier_warehouse.connection, **options)
        assert result.verdict == "defined", (result.message, result.warehouse_error)
        return result

    return reply


@pytest.mark.parametrize(
    "entry, names",
    [
        # every comparison that 0 passes, and two that it does not
        ("same_visits = 0", ["Bo", "Gus"]),
        ("same_visits < 2", ["Bo", "Cy", "Di", "Fay", "Gus"]),
        ("same_visits <= 0", ["Bo", "Gus"]),
        ("same_visits != 2", ["Bo", "Cy", "Di", "Fay", "Gus"]),
        ("same_visits >= 0", EVERYONE),
        ("same_visits > 0", ["Ann", "Cy", "Di", "Fay"]),
        ("same_visits != 0", ["Ann", "Cy", "Di", "Fay"]),
        # a member whose rows the metric does not count
        ("class_visits = 0", ["Bo", "Cy", "Gus"]),
        ("full_visits = 0", ["Bo", "Di", "Gus"]),
        ("(same_visits where kind = 'class') = 0", ["Bo", "Cy", "Gus"]),
        # a sum: 0 with no row, blank where every value is
        ("same_minutes = 0", ["Bo", "Gus"]),
        ("half_hours < 1", ["Bo", "Di", "Gus"]),
        ("same_blank < 100", ["Cy", "Di"]),
        # two measures, of one table and of two
        ("other_visits = 0", ["Bo", "Di", "Fay", "Gus"]),
        ("visits_and_payments = 0", ["Gus"]),
        ("visits_less_payments = 0", ["Ann", "Cy", "Gus"]),
        # a statistic and a ratio over nothing are blank and pass no test
        ("same_average < 100", ["Ann", "Cy", "Di"]),
        ("minutes_per_visit >= 0", ["Ann", "Cy", "Di"]),
        ("minutes_per_visit != 1", ["Ann", "Cy", "Di"]),
    ],
)
def test_a_metric_reads_a_member_with_no_row_as_its_column_does(ask, entry, names):
    result = ask({"metrics": ["members"], "by": ["name"], "for": [f"member with {entry}"]})
    assert [row[0] for row in result.rows] == names
    # The count beside the rows is of the same members.
    assert [(p.period, p.entities) for p in result.for_[0].passing] == [(None, len(names))]
    assert result.for_[0].of == len(EVERYONE)
    assert f"{len(names)} of {len(EVERYONE)} members pass." in render_text(result)


def test_a_metric_reads_a_member_with_no_row_in_the_period(ask, plain):
    window = {"from": "2026-02", "to": "2026-03", "grain": "month"}
    entry = "member with {} = 0{}"
    for scope, rows, passing in (
        ("", [["2026-02-01", 7], ["2026-03-01", 25]], [5, 3]),  # Ann in February, Bo, Cy in March
        (" over window", [["2026-03-01", 20]], [2]),
        (" over all time", [["2026-03-01", 20]], [2]),
        (" over 2026-02", [["2026-02-01", 7], ["2026-03-01", 70]], [5]),
    ):
        for name in ("visits", "same_visits"):
            call = {"metrics": ["paid"], "for": [entry.format(name, scope)], "time": window}
            result = ask(call)
            assert plain([[str(day), int(paid)] for day, paid in result.rows]) == rows, call
            assert [p.entities for p in result.for_[0].passing] == passing, call


def test_an_entry_in_a_metrics_own_for_reads_it_too(ask, plain):
    result = ask({"metrics": ["members", "idle_members"]})
    assert plain(result.rows) == [[6, 2]]
    assert [p.entities for p in result.for_[0].passing] == [2]


def test_a_member_the_caller_does_not_see_is_not_kept(ask):
    view = CallerView(
        row_conditions={"member": {"where": "plan = :plan", "params": {"plan": "full"}}}
    )
    call = {"metrics": ["members"], "by": ["name"], "for": ["member with same_visits = 0"]}
    result = ask(call, caller_view=view)
    assert [row[0] for row in result.rows] == ["Bo"]
    assert [p.entities for p in result.for_[0].passing] == [1] and result.for_[0].of == 4
