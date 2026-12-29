# First 48 hours: from dbt and MetricFlow to Semantic Rails

For an engineer who moves a dbt project with MetricFlow definitions. The goal after two days is that
the questions that matter are answered by both tools and by independent SQL, with every difference
explained or decided. A package that loads is not that goal.

You need a checkout of this repository, for the
[converter](../tools/metricflow_converter/README.md), and the dbt project with its warehouse. The steps
and the converter were tried on DuckDB with MetricFlow 0.213. On another warehouse, or with several
hundred metrics, start with a few questions.

## Day 1: know the old numbers

**1. Parse the project.** Set the environment variables it reads, then write the manifests afresh:

```bash
dbt parse
```

*Good:* exit 0, and `target/semantic_manifest.json` and `target/manifest.json` are from just now. Read
dbt's warnings too: "filtering on the conversion input is not fully supported yet" means that
MetricFlow ignores that filter.

**2. Read the old definitions** for the traps below before you copy them. MetricFlow 0.213 mentions none
of them in its answer.

| Trap | What you see | What to do |
|---|---|---|
| One side of a formula has no row | a blank instead of a number | `fill_nulls_with: 0`; for periods also `join_to_timespine: true` |
| A ratio of a metric to itself, one side filtered | always 1 | give that side an `alias` |
| A filter on a cumulative metric's measure | the filter is ignored | put it on the metric |
| A metric used as a filter | it is tested over all time, not over the period asked | put the period inside that metric |
| A running total by month | the value of the month's first day | `period_agg: last` |
| An attribute as it was at an event during the day | the version of the start of the day | look it up in a dbt model |
| `not flag`, or `!=`, on a column with blanks | rows with a blank are dropped | `is not true`, `is distinct from` |
| A conversion rate | it counts converted events, not starting events | decide which one the business means |

**3. Write down 20 to 30 real questions**, each with its owner. Say what a blank means, which date counts,
whether an empty month is 0 or absent, and which day closes a balance. Ask for each important metric
once without any date: a total can be wrong where every month is right.

**4. Get plain SQL from someone who has seen neither tool's answer**, one query for each question. Then ask
MetricFlow and compare:

```bash
mf query --metrics revenue --group-by metric_time__month --csv revenue_by_month.csv
```

*Good:* every question matches, or you can name the cause. Fix the request or write the cause down;
don't edit the SQL to fit.

## Day 2: convert, read, compare

**5. Convert.** Write the questions as MetricFlow requests in
[`requests.yml`](../tools/metricflow_converter/README.md#requests), and run this in the checkout with the
paths of your project:

```bash
uv run python tools/metricflow_converter/convert.py --manifest target/semantic_manifest.json --dbt-manifest target/manifest.json --requests requests.yml --name shop --out converted-1 --check
```

*Good:* "the engine loads the package". Take a new `--out` folder each time, so you can compare two
runs. The converter never replaces a file that you edited: it writes nothing, names the file and
exits 2.

**6. Read `report.md`** in this order:

- **Left out:** decide each one with its owner. Expect conversion metrics here.
- **Translated with an assumption:** check each line that starts with "Assumes" against your data. A
  line that starts with "Behaviour" only explains.
- **Exact:** compare these too.
- **Other constructs left out, and with an assumption:** dimensions and lookups. The reason for a
  declined request can stand only there.

Then read `calls.yml`: `not_expressible` gives the reason a request was declined, and `note` says how
the rows can differ.

An attribute that changes over time, such as a customer's plan, needs care. Beside a running total, or
to split a count of the customers themselves, the two tools can read it on different days, so the
converter declines the request. The metric is still in the package, and if you ask for it that way you
get the engine's reading.

**7. Ask the package the same questions.** Copy `converted-1/package` to a folder of your own, add the
`connection:` to its `package.yml` ([the options](PACKAGE_AUTHORING.md#packageyml)), and test its claims
on the rows:

```bash
semantic-rails check --path shop
```

`snapshot_grain` can fail on a converted balance whose numbers are right; the converter's README
[says when](../tools/metricflow_converter/README.md#where-the-two-can-differ).

Then ask every converted call, with the copy's own connection:

```text
import yaml
from semantic_rails import load_package, query, render_text

package = load_package("shop")
for name, asked in yaml.safe_load(open("converted-1/calls.yml")).items():
    print("==", name)
    if "not_expressible" in asked:
        print("declined:", asked["not_expressible"])
        continue
    print(render_text(query(package, asked["call"])))
```

On a DuckDB file, also run the queries that show where an assumption doesn't hold. On another
warehouse, take them from `check` in `calls.yml`; they are written for DuckDB.

```bash
uv run python tools/metricflow_converter/run_checks.py converted-1/calls.yml warehouse.duckdb
```

*Good:* every answer equals the plain SQL, and you understand every decline.

**8. Settle each difference** as a mistake of ours, a different meaning, which the owner chooses, or a
defect. Change the old YAML and not the package, then go back to step 1 with a new folder. If the
engine or the converter is wrong, please
[open an issue](https://github.com/semantic-rails/semantic-rails/issues) with a small example.

**Stop and ask** when plain SQL and the two tools give three different answers, when nobody owns a
definition, or when the report leaves out a metric that people use every day.

## Next

[Writing a package](PACKAGE_AUTHORING.md) has the format of the files you now own, and
[the query call](QUERY_CALL.md) what an agent can ask of them.
