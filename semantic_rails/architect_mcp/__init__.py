"""The 0.4.0 Architect MCP server: `semantic-rails-architect-mcp [--workspace-root P]
[--counts-only] [--timeout-s S] [--duckdb-memory-limit SIZE] [--query-tag T]`, over stdio.

The server, its nine tools, the profiling tools' bounds and how it starts, on the public
boundary only: it imports names of
`semantic_rails`'s frozen list and modules of the surface folders, nothing else of the engine.

- `--workspace-root` is the folder the server may write packages in (default: the folder it is
  started in); every `project` is a package folder inside it, and a dbt project `create_project`
  reads is inside it too.
- A package that does not load is answered with its check report: this server's reader is the
  package's author.
- `--counts-only` forces `counts_only` on every profile and check, so an agent cannot turn values
  back on.
- `--timeout-s` and `--query-tag` are passed to every `query()` the server makes; a tag that
  breaks the query-tag rule, or a timeout not a finite number above zero, stops the
  server at start. With no `--timeout-s` there is no timeout. No tool takes either.
- `--duckdb-memory-limit` is the ceiling the Query server puts on a DuckDB connection, by the same
  means, on every connection a tool opens: checks and profiles as well as queries.
- stdio only; the Streamable HTTP transport is not offered in 0.4.0.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from semantic_rails import __version__
from semantic_rails.query_mcp._serve import add_memory_flag, check_start_flags, serve

from ._tools import INSTRUCTIONS, Operator, show_report, tools

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> None:
    """Start the Architect MCP server over stdio."""
    parser = argparse.ArgumentParser(
        prog="semantic-rails-architect-mcp",
        description="Serve the Architect MCP over stdio, writing packages in the workspace.",
    )
    parser.add_argument(
        "--workspace-root", default=".", help="the folder packages are written in (default: here)"
    )
    parser.add_argument(
        "--counts-only", action="store_true", help="never show values in profiles and checks"
    )
    parser.add_argument("--timeout-s", type=float, default=None, help="bound each query's time")
    add_memory_flag(parser)
    parser.add_argument("--query-tag", default=None, help="tag each query's warehouse statements")
    args = parser.parse_args(argv)
    problem = check_start_flags(args.timeout_s, args.query_tag)
    if problem is not None:
        parser.error(problem)
    workspace = Path(args.workspace_root).expanduser().resolve()
    if not workspace.is_dir():
        parser.error(f"--workspace-root {args.workspace_root} is not a folder")
    operator = Operator(
        workspace=workspace,
        counts_only=args.counts_only,
        timeout_s=args.timeout_s,
        query_tag=args.query_tag,
        duckdb_limit=args.duckdb_memory_limit,
    )
    serve(
        "semantic-rails-architect",
        __version__,
        INSTRUCTIONS,
        tools(operator),
        author=show_report,
        at_once=1,  # a call that writes files is one transaction, and the next reads what it wrote
    )
