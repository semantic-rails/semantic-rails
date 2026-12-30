# Contributing

This file is the contributor guide for people and agents alike. `AGENTS.md` points here; keep it a
pointer rather than a second set of rules.

## Scope

This repository holds the Semantic Rails engine, its command line and its two MCP servers:

- `semantic_rails/`: the engine and its three surfaces
- `docs/` and `README.md`: the maintained documentation ([docs/README.md](docs/README.md) indexes it)
- `examples/`: example packages, each loading with no finding, and the script that writes
  Pigeon's data
- `tools/check_agent_surfaces.py`: the check of what an agent reads and of every example in the docs
- `tools/metricflow_converter/`: converts a dbt project's MetricFlow definitions to a package
- `scripts/`: maintenance scripts (changelog fragments, the dependency audit)

Keep application identity, credential storage, billing and deployment
orchestration outside this repository.

## Where things live

- The public Python boundary: `semantic_rails/__init__.py` re-exports the functions of
  `semantic_rails/api.py` (`load_package`, `check_package`, `catalog`, `values`, `query`,
  `export`, `render_text`, `export_contract`, `profile`), `__version__` and the public types. Every other
  module is internal.
- Reading a package: `loader.py`, `package_files.py` and `grammar.py`; the loaded package is
  `package_model.py`, and its findings are `findings.py` and `reports.py`.
- Answering a call: `call.py` reads it, `routing.py` routes it, `seam.py` applies a caller's view,
  `_statements/` builds its SQL as trees of `sql_ast.py`, which `renderer.py` writes for the
  warehouse `dialects.py` describes. `result.py` is the reply.
- Warehouses: `_connection.py` and `_connection_adapters.py` open one connection a call, through the
  adapters of `db.py` and `db_parts/`.
- The surfaces: `cli/` (the `semantic-rails` program), `query_mcp/` and `architect_mcp/` (the two
  MCP servers). A surface imports only the public names of `semantic_rails`.
- Contracts: `contracts/` and the JSON schemas beside it, described in
  [docs/CONTRACTS.md](docs/CONTRACTS.md). The copies in `schemas/` are the same files.

## Expectations

1. Change the owning document in the same pull request as the behaviour it describes.
2. No custom SQL in a package or a call: the engine writes every statement.
3. Keep a surface on the public boundary; a name it needs is added there, not imported from
   inside the engine.
4. Record a user-facing change as a `changelog.d/` fragment (see
   [changelog.d/README.md](changelog.d/README.md)) instead of editing `CHANGELOG.md`.
5. Treat generated distribution files, caches and local virtual environments as non-source
   material.

## Tests

`uv run pytest` runs everything under `tests/`; each folder is a tier and can be run alone.
CI runs `tests/unit/` first and then the other three at once, in the parts of
`scripts/test_tiers.py`; `uv run python scripts/test_tiers.py run` does the same here. That file
also holds how many tests CI expects, with and without the two servers, so a pull request that
removes one lowers the number there.

The DuckDB floor job runs both tiers on Python 3.12 with the minimum supported DuckDB.
To reproduce it in a fresh checkout, run `uv sync --group dev --locked` and
`uv pip install --no-deps duckdb==1.5.6`. Use `uv run --no-sync` for the test commands
so uv leaves the floor installed. Run `uv sync --group dev --locked` to restore the locked version.

A pull request that changes only documents (`docs/`, `changelog.d/`, the Markdown files at the top
except `CHANGELOG.md`, and `LICENSE`) skips the tests; its examples are still run. The merge queue
tests each commit before it becomes `main`, so CI doesn't run again on `main`.

A test that fails when a call takes a second longer is marked `alone`, and runs after the others.
A test that is expected to fail names the error, `@pytest.mark.xfail(strict=True, raises=...)`: CI
counts it only when the test itself raised that error.
A test takes PostgreSQL or ClickHouse from the fixture `live_warehouse` or `verifier_warehouse`, by
which CI's job with the two servers finds it. A new fixture of that kind is added to
`SERVER_FIXTURES` in `tests/conftest.py`.

| Folder | What it holds | Needs |
|---|---|---|
| `tests/unit/` | One folder per part of the engine (grammar, loader, router, SQL tree, seam, result, API). Pure and in memory: `tests/conftest.py` fails a unit test that opens a warehouse, writes a file, opens a socket or sleeps, and warns when the unit tests together go over `unit_budget_seconds` (`pyproject.toml`) | nothing |
| `tests/smoke/` | The public functions where they read the disk or a warehouse, the command line and the two MCP servers over stdio, on the example package and the data `examples/pigeon_data.py` writes; `embedding/` has a small shop of its own | DuckDB |
| `tests/cases/` | Questions asked through the public functions, each scored against an answer worked out in plain SQL. `bank/` holds the cases, `packages/` the packages they load, `datasets/` one SQL seed per data set; a seed is run into a DuckDB file before the first case, and its tables are checked against the row digests in its `dataset.yml` | DuckDB |
| `tests/query/` | The query call on small packages and tables of their own. They run on DuckDB, and also on PostgreSQL and ClickHouse when `SR_POSTGRES_HOST` or `SR_CLICKHOUSE_HOST` is set (`.env.example` names the variables; `make warehouses-up` starts both in Docker), and skip a warehouse whose host is unset | DuckDB |

A change to what a call answers or refuses comes with a test: a unit test where one part decides
it, a test in `tests/query/` where it takes a warehouse to show. A new case goes in `tests/cases/bank/`
with its answer written from the data in plain SQL, never copied from what the engine returns.

`tests/smoke/embedding/` states what an application that embeds the engine relies on: one test for
each promise, and questions with the facts of their replies. A pull request that has to change one
of them breaks such an application, and says so in its changelog fragment. No test run writes the
recorded facts. `uv run python tests/smoke/embedding/test_embedding.py` does; check each number in
the diff by hand against `shop.sql`.

One module, `tests/query/test_every_statement.py`, also runs on hosted accounts of Snowflake,
Databricks, MotherDuck, BigQuery and Athena, which costs money, so no pull request, merge or tag
starts it.
A maintainer starts the `Warehouse live tests` workflow by hand and chooses the warehouse, or all of
them: on the release commit before tagging it, and with a `select` expression for a targeted check
of a change to one warehouse's SQL. The publish workflow refuses a release until every test has
passed on every warehouse on the tagged commit; the head of `.github/workflows/publish.yml` gives
the order of a release. To run it from a checkout, set that warehouse's variables of
`.env.example`; without them its tests are not collected.

Each run makes a schema of its own (a database on Athena) and drops it, and keeps its cost low where
the warehouse allows:

| Warehouse | Smallest size | Limit on a statement |
|---|---|---|
| Snowflake | any size but X-Small is refused | 60 seconds; 120 for all of one call's |
| Databricks | any size but 2X-Small is refused | 60 seconds; 120 for all of one call's |
| MotherDuck | any size but Pulse is refused when MotherDuck tells the size, which it may keep from the token's user; then the run only warns | none: MotherDuck has no such limit |
| BigQuery | has no sizes | 100 MiB billed, and 60 seconds; 120 for all of one call's |
| Athena | has no sizes | the workgroup's own on the data that a query scans: a workgroup that has none, or lets a client set it aside, is refused |

The run ends by printing how long the checks of each call took, and which ended past the time that a
call gives them. On Athena alone the tests let them run on, so that each statement is tried.

A test added to the module raises `EVERY_TEST` in `scripts/verify_live_tests.py`, which checks after
a live run that every test ran on the warehouse.

## Validation

During development, run the checks and tests for the affected area.
Before merging, the applicable CI checks must pass for the current
commit. The commands below reproduce the validation checks locally.
Record what you ran and identify any checks that remain outstanding.

```bash
uv sync --group dev --all-extras --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy semantic_rails
uv run pytest
uv run python tools/check_agent_surfaces.py
uv run python scripts/changelog_fragments.py check
```

`tools/check_agent_surfaces.py` loads, runs or parses every example of `README.md`, `docs/` and
`examples/`, so a document and the behaviour it describes change together.

To build the wheel:

```bash
uv build --wheel
```

## Dependency advisories

Run `uv run --no-sync python scripts/audit_dependencies.py` after syncing the dev
group. CI's Security audit checks the locked base install as a hard gate, then
audits every extra declared in `pyproject.toml` separately, except the aggregate
`all` extra.

On a pull request or merge group the audit runs in diff mode (`--base HEAD^1`): it
fails only on findings the base branch doesn't already have, and prints the others
as `PRE-EXISTING`. So an advisory published against a dependency that is already
locked doesn't fail unrelated pull requests. It fails the full audit instead, which
runs nightly and on main (`.github/workflows/dependency-audit.yml`) and opens a
"Dependency audit fails on main" issue until a fix or an exception merges. Fix it
in its own pull request, usually the Dependabot security update.

When an upstream connector caps a dependency below its patched version, an entry in
`security/audit-exceptions.toml` lets the advisory pass for that extra until its
review date. Core-reachable packages can never receive one. The docstring of
`scripts/audit_dependencies.py` says what an entry holds and must prove.
