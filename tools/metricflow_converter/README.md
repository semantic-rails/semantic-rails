# From MetricFlow to a Semantic Rails package

`convert.py` reads the semantic manifest that `dbt parse` writes and gives a package of engine 0.4,
with a report that has a line for every construct of the manifest. It needs a checkout of this
repository; the wheel doesn't hold it.

```bash
uv run python tools/metricflow_converter/convert.py --manifest target/semantic_manifest.json --dbt-manifest target/manifest.json --requests requests.yml --name shop --out converted --check
```

| Option | Says |
|---|---|
| `--manifest` | the semantic manifest, `target/semantic_manifest.json` |
| `--dbt-manifest` | dbt's `target/manifest.json`: its `not_null` and `relationships` tests let more filters through |
| `--requests` | MetricFlow requests to turn into query calls, described below |
| `--out` | the folder to write |
| `--name` | the package's name |
| `--warehouse` | the package's `warehouse:`, `duckdb` if left out |
| `--check` | loads the package with the engine and prints what it finds |

It exits 0 when it wrote the files, 1 when `--check` found a fault, and 2 when it wrote nothing.

## What it writes

- `package/`: the package. It has no `connection:`, which you add.
- `report.md` and `report.json`: each construct as exact, translated with a stated assumption, or left
  out with the reason and what to do. The constructs are counted a second time by code that knows
  nothing of the translation, and the run stops when the two lists differ.
- `saved_queries.yml`: the project's saved queries as calls.
- `calls.yml`, with `--requests`: a call for each request, or `not_expressible` with the reason. A
  `note` states how the rows can differ. The queries under `check` return the periods where an
  assumption doesn't hold; on a DuckDB file `run_checks.py` runs them all.
- `converted.json`: the converter's name and the hash of each file. The next run replaces only files
  that still have it. A folder that holds anything else, another tool's `converted.json` or a file
  edited since is left as it is.

The same input gives the same bytes.

## Requests

A request has the names MetricFlow uses. `columns` is optional and gives each column a name of yours.

```text
revenue_by_month:
  metrics: [revenue]
  group_by: [metric_time__month]
  where: ["{{ Dimension('customer__region') }} = 'EU'"]
  start: 2026-01-01
  end: 2026-06-30
  order_by: [-revenue]
  limit: 100
  columns: {metric_time__month: month, revenue: revenue}
```

## Where the two can differ

The converter writes a definition only when it means the same or when it can state the assumption.
These are the differences to know:

- **Time zones.** The package cuts days in UTC, and MetricFlow in the zone of its database session.
  Over a column with a time zone the two agree only if that session runs in UTC. If yours doesn't,
  set `timezone:` in `package.yml`.
- **Attributes that change over time.** MetricFlow cuts an event's time to its day before it looks up
  the version; the package uses the exact time. They differ on the day of a change.
- **A filter on a balance.** MetricFlow filters and then finds the closing day; the package finds the
  closing day of the whole table. The day depends on the periods you ask for, so the query that shows
  where they differ is in `calls.yml`, under `check` beside each call.
- **A date filter on a balance** can read blank where MetricFlow finds an earlier closing day. Use
  `start` and `end`.
- **`semantic-rails check` on a balance.** A balance that MetricFlow reads on the last day with any row
  becomes a `snapshot:` without `of:`, which claims one row a day. Over a table with a row for each
  member and day, `snapshot_grain` fails, though the balance is the sum of that day's rows, as in
  MetricFlow.
- **Empty groups and periods.** Rows that are blank in every metric are left out, and periods before
  the first or after the last day with data can differ. The call's `note` says so.
- **Unknown keys** of a model, a metric or the manifest are reported. Those inside a filter, a time
  spine or an export are not.

It leaves out conversion metrics, since the two tools count conversions differently, and declines
requests that the engine has no form for: a metric that moves along the clock over two tables, or a
running total or a count of members split by an attribute that changes over time.

It was tested with MetricFlow 0.213 manifests and on DuckDB. No other warehouse was tried, so compare
the answers before you rely on them: [First 48 hours](../../docs/FIRST-48-HOURS.md) shows how.

The tests are in `tests/smoke/metricflow_converter/`.
