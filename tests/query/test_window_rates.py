"""A window rate divides its two totals. Equal weighting of days is a separate calculation."""

import pytest

from semantic_rails import CallerView, query


@pytest.fixture(scope="module")
def traffic(duckdb_built, tmp_path_factory):
    return duckdb_built(
        tmp_path_factory.mktemp("traffic"),
        graph="entities: [account]\n",
        models={
            "activity": """table: activity
keys: {account_id: foreign account}
clocks: [on_day]
dimensions: [channel]
measures:
  buyers: sum(purchases)
  visits: sum(opportunities)
  private_buyers: {is: sum(purchases), internal: true}
""",
            "accounts": """table: accounts
keys: {id: primary account}
dimensions: [eligible]
measures:
  members: count()
""",
        },
        tables={
            "activity": (
                [
                    ("account_id", "int"),
                    ("on_day", "date"),
                    ("channel", "text"),
                    ("purchases", "int"),
                    ("opportunities", "int?"),
                ],
                [
                    (1, "2026-03-31", "web", 1, 1),
                    (1, "2026-04-01", "web", 1, 9),
                    (1, "2026-04-02", "web", 3, 4),
                    (1, "2026-04-03", "web", 0, 0),
                    (1, "2026-04-04", "web", 0, None),
                    (1, "2026-04-05", "web", 0, None),
                    (2, "2026-04-01", "web", 90, 90),
                    (1, "2026-04-01", "shop", 100, 100),
                ],
            ),
            "accounts": ([("id", "int"), ("eligible", "int")], [(1, 1), (2, 0)]),
        },
        metrics="""rate: buyers / visits as percent
internal_rate: private_buyers / visits
eligible_rate:
  is: rate where channel = 'web' as percent
  for: [account with (members where eligible = 1) > 0 over all time]
trailing_rate: rolling(eligible_rate, 2 days) as percent
""",
    )


def test_named_window_preserves_cohort_filters_units_and_undefined_denominators(traffic):
    call = {
        "metrics": ["trailing_rate", {"composed_rate": "rolling(eligible_rate, 2 days)"}],
        "time": {"grain": "day"},
    }
    result = query(traffic.package, call, connection=traffic.connection)
    assert result.rows is not None, result.message
    # Removing both restrictions would give 192/200 on April 1.
    for index in (1, 2):
        assert [row[index] for row in result.rows] == pytest.approx(
            [1, 2 / 10, 4 / 13, 3 / 4, None, None]
        )
    assert [(c.basis, c.unit, c.may_be_added_up.across_periods) for c in result.columns[1:]] == [
        ("defined", "percent", False),
        ("composed", "percent", False),
    ]


@pytest.mark.parametrize("hidden", ["buyers", "visits", "eligible_rate"])
def test_a_window_never_bypasses_the_callers_hidden_names(traffic, hidden):
    result = query(
        traffic.package,
        {"metrics": ["trailing_rate"], "time": {"grain": "day"}},
        caller_view=CallerView(hidden_names=frozenset([hidden]), sees_sql=False),
        dry_run=True,
    )
    assert result.reason == "not_permitted"
    assert result.sql is None and hidden not in result.message


@pytest.mark.parametrize(
    ("function", "expected"),
    [
        ("running", [1, 2 / 10, 5 / 14]),
        ("ytd", [1, 2 / 10, 5 / 14]),
        ("qtd", [1, 1 / 9, 4 / 13]),
        ("mtd", [1, 1 / 9, 4 / 13]),
    ],
)
def test_cumulative_rate_resets_with_the_calendar(traffic, function, expected):
    result = query(
        traffic.package,
        {
            "metrics": [{"percent_value": f"{function}(100 * eligible_rate)"}],
            "time": {"grain": "day"},
        },
        connection=traffic.connection,
    )
    assert [row[1] for row in result.rows[:3]] == pytest.approx([100 * x for x in expected])


def test_chained_inline_rates_are_ratios_of_window_totals_with_the_same_call_filters(traffic):
    call = {
        "time": {"grain": "day", "from": "2026-04-01", "to": "2026-04-02"},
        "where": ["channel = 'web'", "account.eligible = 1"],
        "metrics": [
            {"alias_rate": "buyers / visits"},
            {"pooled": "rolling(alias_rate, 2 days)"},
            {"expanded": "rolling(buyers, 2 days) / rolling(visits, 2 days)"},
            {"weighted": "rolling(internal_rate, 2 days)"},
            {"scaled": "rolling(100 * buyers / visits, 2 days)"},
            {"half": "rolling(visits / 2, 2 days)"},
            {"prior": "previous(rate)"},
            {"prior_window": "previous(rolling(rate, 2 days))"},
        ],
    }
    result = query(traffic.package, call, connection=traffic.connection)
    assert result.rows is not None, result.message
    assert result.rows[0][1:] == pytest.approx([1 / 9, 0.2, 0.2, 0.2, 20, 5, 1, 1])
    assert result.rows[1][1:] == pytest.approx(
        [0.75, 4 / 13, 4 / 13, 4 / 13, 400 / 13, 6.5, 1 / 9, 0.2]
    )


def test_per_day_mean_weights_days_equally_and_remains_unsummable(traffic):
    call = {
        "metrics": [{"mean": "avg(eligible_rate per day)"}],
        "time": {"from": "2026-03-31", "to": "2026-04-01"},
    }
    result = query(traffic.package, call, connection=traffic.connection)
    assert result.rows == [[pytest.approx((1 + 1 / 9) / 2)]]
    call = {"metrics": [{"mean": "rolling(avg(rate per day), 2 days)"}], "time": {"grain": "day"}}
    refused = query(traffic.package, call, dry_run=True)
    assert refused.reason == "forbidden_by_rule"


@pytest.fixture
def stats(duckdb_built, tmp_path):
    return duckdb_built(
        tmp_path,
        graph="entities: []\n",
        models={
            "sales": "table: sales\nclocks: [paid_on]\nmeasures: {buyers: count(), amount: sum(amt)}\n",
            "traffic": "table: traffic\nclocks: [seen_on]\nmeasures: {visits: sum(people)}\n",
        },
        tables={
            "sales": (
                [("paid_on", "date"), ("amt", "int?")],
                [("2026-05-01", 10), ("2026-05-02", None), ("2026-05-03", 5)],
            ),
            "traffic": (
                [("seen_on", "date"), ("people", "int")],
                [("2026-05-01", 1), ("2026-05-02", 9)],
            ),
        },
    )


def test_different_sources_are_grouped_before_windowing(stats):
    result = query(
        stats.package,
        {
            "metrics": [
                {"rate": "rolling(buyers / visits, 2 days)"},
                {"plus": "rolling((buyers + visits) / visits, 2 days)"},
                {"minus": "rolling(visits / (visits - buyers), 2 days)"},
                {"offset": "buyers + 10"},
                {"scaled": "buyers * 10"},
            ],
            "time": {"grain": "day"},
        },
        connection=stats.connection,
    )
    assert [r[1] for r in result.rows] == pytest.approx([1, 2 / 10, 2 / 9])
    # On May 3 there are buyers but no visits. Include both days' buyers.
    assert result.rows[-1][2:4] == pytest.approx([11 / 9, 9 / 7])
    assert [c.may_be_added_up.across_periods for c in result.columns[-2:]] == [False, True]


def test_window_totals_keep_other_inputs_on_blank_and_missing_days(stats):
    result = query(
        stats.package,
        {
            "metrics": [
                {"combined": "rolling(amount + visits, 2 days)"},
                {"separate": "rolling(amount, 2 days) + rolling(visits, 2 days)"},
                {"net": "running(2 * amount - visits)"},
                {"expanded": "2 * running(amount) - running(visits)"},
            ],
            "time": {"grain": "day"},
        },
        connection=stats.connection,
    )
    assert result.rows is not None, result.message
    assert [row[1:] for row in result.rows] == [
        [11, 11, 19, 19],
        [20, 20, 10, 10],
        [14, 14, 20, 20],
    ]
