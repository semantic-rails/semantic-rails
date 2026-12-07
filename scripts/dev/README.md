# Developer-only Scripts

Utility scripts used during refactors. Not part of the user-facing CLI.

| Script | Purpose |
|---|---|
| `diff_sql_baseline.py` | Diff two baseline JSON files of rendered SQL and queried rows. Set-equivalent with FP tolerance (DuckDB row order is non-deterministic; ULP-level FP results vary). Fails on row diffs and on metrics that no longer compile or run; lists metrics whose SQL changed: a SQL-quality refactor changes SQL, a pure code move must not. 0.4.0 has no script that captures such a baseline (see below). |
| `function_lengths.py` | List functions over `--min` lines (default 150), longest first, with totals over 150 and 300 lines. Report-only; `make complexity` runs it with ruff's complexity rules. To check that no function a change touches got longer, diff `--by-name --min 0` output from before and after. For per-function complexity scores, run `uv run ruff check semantic_rails --select C901,PLR0912,PLR0915 --exit-zero --output-format concise`. |

The 0.3 engine's refactoring tools are gone in 0.4.0 with the engine and the tests they read: the
SQL baseline capture, the compile corpus and its CI check, the route snapshot, and the
regeneration of the rendered-SQL snapshot cases.

## Typical refactor workflow

```bash
# Before changing anything
uv run python scripts/dev/function_lengths.py --by-name --min 0 > /tmp/functions_before.txt

# Make refactor commits

# After
uv run python scripts/dev/function_lengths.py --by-name --min 0 > /tmp/functions_after.txt
diff /tmp/functions_before.txt /tmp/functions_after.txt
```
