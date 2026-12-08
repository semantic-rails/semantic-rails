# Security Policy

## Reporting A Vulnerability

Please do not open a public issue for a suspected vulnerability.

Report security concerns privately through GitHub's private vulnerability reporting for this
repository:
[https://github.com/semantic-rails/semantic-rails/security/advisories/new](https://github.com/semantic-rails/semantic-rails/security/advisories/new)
("Security" tab → "Report a vulnerability").

Include:

- A short description of the issue and affected surface.
- Steps to reproduce, if available.
- Any relevant logs, request payloads, or package snippets.

The maintainer will acknowledge valid reports as capacity allows, investigate, and coordinate a
fix or disclosure path when the issue affects supported code.

## Supported Surface

Security reports should focus on the active runtime, package loading, the command line, the MCP
servers, the documentation and the example packages shipped in this repository. The comparison
material under `comparisons/` is not a supported runtime surface.

## Trust Boundaries In The OSS Default

Semantic Rails has no HTTP server. The Query and Architect MCP servers serve over stdio only. An
MCP client starts them as a local process, and they run with the rights of the operating-system
user who starts them and with the warehouse connection that user's package or configuration
names. Neither server authenticates its caller or tells one caller from another: anyone who can
talk to the process can use every tool it serves. A deployment that serves several users must put
its own authenticated boundary in front and give each user only the connection they may use.

A program that embeds the Python API can limit one caller with `caller_view` (hidden names and
row conditions); [docs/QUERY_CALL.md](docs/QUERY_CALL.md) states what it holds and the three
limits of a row condition in 0.4.0. The MCP servers and the command line take no caller view.

## Probe SQL Surface

Authored `table:` identifiers from package YAML flow into the column-reachability probe
(`semantic-rails check`).
Each dotted part is validated against a strict SQL-identifier regex
before any DESCRIBE or `information_schema.columns` lookup runs, and Snowflake probes use
parameter binds. An adversarial package cannot mutate the probe SQL by authoring a malicious
identifier; the check reports a `columns_exist` failure that names the table's line instead.
