# Examples

[`pigeon/`](pigeon) is a complete package: accounts, their users, the email campaigns they run,
the emails and text messages they send, and a daily credit balance per account. Every page of the
[docs](../docs/README.md) uses its names.

```bash
semantic-rails check --static --path examples/pigeon
semantic-rails catalog --path examples/pigeon
semantic-rails query --path examples/pigeon --dry-run --query-json '{"metrics": ["emails_sent", "delivery_rate"], "by": ["account.plan"], "time": {"from": "2026-01", "to": "2026-03", "grain": "month"}}'
```

The package names no connection. To run a call on data, pass one: `connection={"path": ...}` from
Python, or add `connection: {path: <a DuckDB file>}` to `package.yml`.
