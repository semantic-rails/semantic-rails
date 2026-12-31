# Examples

[`pigeon/`](pigeon) is a complete package: accounts, their users, the email campaigns they run,
the emails and text messages they send, and a daily credit balance per account. Every page of the
[docs](../docs/README.md) uses its names.

```bash
uv run semantic-rails check --static --path examples/pigeon
uv run semantic-rails catalog --path examples/pigeon
uv run semantic-rails query --path examples/pigeon --dry-run --query-json '{"metrics": ["emails_sent", "delivery_rate"], "by": ["account.plan"], "time": {"from": "2026-01", "to": "2026-03", "grain": "month"}}'
```

The repository holds the package, not its data. [`pigeon_data.py`](pigeon_data.py) writes Pigeon's
six tables, a few rows each, into `pigeon/pigeon.duckdb`, the file the package's own
`connection: {path: pigeon.duckdb}` names; after it, the calls run on rows:

```bash
uv run python examples/pigeon_data.py
uv run semantic-rails check --path examples/pigeon
uv run semantic-rails values --path examples/pigeon account.plan
uv run semantic-rails query --path examples/pigeon --query-json '{"metrics": ["emails_sent", "delivery_rate"], "by": ["account.plan"]}'
```

From Python, a call may name another file: `connection={"path": ...}`.
