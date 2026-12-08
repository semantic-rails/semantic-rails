# Developer-only Scripts

Utility scripts used during refactors. Not part of the user-facing CLI.

| Script | Purpose |
|---|---|
| `function_lengths.py` | List functions over `--min` lines (default 150), longest first, with totals over 150 and 300 lines. Report-only; `make complexity` runs it with ruff's complexity rules. To check that no function a change touches got longer, diff `--by-name --min 0` output from before and after. For per-function complexity scores, run `uv run ruff check semantic_rails --select C901,PLR0912,PLR0915 --exit-zero --output-format concise`. |

## Typical refactor workflow

```bash
# Before changing anything
uv run python scripts/dev/function_lengths.py --by-name --min 0 > /tmp/functions_before.txt

# Make refactor commits

# After
uv run python scripts/dev/function_lengths.py --by-name --min 0 > /tmp/functions_after.txt
diff /tmp/functions_before.txt /tmp/functions_after.txt
```
