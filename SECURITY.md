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
servers, the documentation and the example packages shipped in this repository.

## Trust Boundaries In The OSS Default

Semantic Rails has no HTTP server. The Query and Architect MCP servers serve over stdio only. An
MCP client starts them as a local process, and they run with the rights of the operating-system
user who starts them and with the warehouse connection that user's package or configuration
names. Neither server authenticates its caller or tells one caller from another: anyone who can
talk to the process can use every tool it serves. A deployment that serves several users must put
its own authenticated boundary in front and give each user only the connection they may use.

A program that embeds the Python API can limit one caller with `caller_view` (hidden names and
row conditions); [docs/QUERY_CALL.md](docs/QUERY_CALL.md) states what it holds and the limits
of a row condition. The MCP servers and the command line take no caller view.

## Table Names From A Package

DuckDB reads a file or an address where the database has no table of that name. On DuckDB,
MotherDuck and DuckLake, a `table:` or `schema:` in package YAML that DuckDB would read so is refused
when the package loads, the table of `loads:` included. A view in the database may still read files.

A package can name every table and view that its connection may read: limit what the connection
sees, not what the package says.
