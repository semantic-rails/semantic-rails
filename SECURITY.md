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
servers, documentation, and demo surfaces shipped in this repository. Experimental notes and
archived planning documents are not supported runtime guarantees.

## Trust Boundaries In The OSS Default

Semantic Rails 0.4.0 has no HTTP server. The HTTP API server of 0.3, with its request-header
policy resolver and its debug-SQL switch, is not part of 0.4.0.

The Query and Architect MCP servers serve over stdio only. An MCP client starts them as a local
process, and they run with the rights of the operating-system user who starts them and with the
warehouse connection that user's package or configuration names. Neither server authenticates
its caller or tells one caller from another: anyone who can talk to the process can use every
tool it serves. A deployment that serves several users must put its own authenticated boundary in
front and give each user only the connection they may use.

## Probe SQL Surface

Authored `table:` identifiers from package YAML flow into the column-reachability probe
(`semantic-rails check`).
Each dotted part is validated against a strict SQL-identifier regex
before any DESCRIBE or `information_schema.columns` lookup runs, and Snowflake probes use
parameter binds. An adversarial package cannot mutate the probe SQL by authoring a malicious
identifier; the check returns a structured `WAREHOUSE_TABLE_NOT_FOUND` error instead.
