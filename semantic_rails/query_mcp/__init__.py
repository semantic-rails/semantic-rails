"""The 0.4.0 Query MCP server: `semantic-rails-query-mcp [--path P] [--typed] [--timeout-s S]
[--query-tag T]`, over stdio.

The server, its three tools, what a tool returns, the listing's size and how it starts, on the
public boundary only: it imports names
of `semantic_rails`'s public names and modules of this folder, nothing else of the engine.

- `--path` names the package folder; without it, the folder the server is started in (the
  0.3.8 local default package is read by engine code the boundary does not export, so it is
  not consulted here).
- `--typed` sends, for each call, one line and the typed result as `structuredContent`.
  Without it a reply is `render_text` of the typed result and nothing else.
- `--timeout-s` and `--query-tag` are passed to every `query()` as `timeout_s` and `query_tag`.
  A tag that breaks the query-tag rule, or a timeout that is not a finite
  number above zero, stops the server at start, naming the rule. With no `--timeout-s` there is no timeout.
- It serves stdio only. The package is loaded when a tool is first called and
  again when one of its files changes; a package that does not load makes each call a tool error
  that gives the count of its errors, and the check report goes to the operator's log (stderr).
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from semantic_rails import __version__

from ._serve import check_start_flags, serve
from ._tools import INSTRUCTIONS, Loaded, Operator, tools

__all__ = ["main"]


def main(argv: Sequence[str] | None = None) -> None:
    """Start the Query MCP server over stdio."""
    parser = argparse.ArgumentParser(
        prog="semantic-rails-query-mcp",
        description="Serve the Query MCP of one semantic package over stdio.",
    )
    parser.add_argument("--path", default=".", help="the package folder (default: this folder)")
    parser.add_argument(
        "--typed", action="store_true", help="send the typed result as structuredContent"
    )
    parser.add_argument("--timeout-s", type=float, default=None, help="bound each query's time")
    parser.add_argument("--query-tag", default=None, help="tag each query's warehouse statements")
    args = parser.parse_args(argv)
    problem = check_start_flags(args.timeout_s, args.query_tag)
    if problem is not None:
        parser.error(problem)
    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"--path {args.path} is not a folder")
    operator = Operator(typed=args.typed, timeout_s=args.timeout_s, query_tag=args.query_tag)
    serve(
        "semantic-rails-query",
        __version__,
        INSTRUCTIONS,
        tools(Loaded(root), operator),
        typed=args.typed,
    )
