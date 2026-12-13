"""The 0.4.0 Query MCP server: `semantic-rails-query-mcp [--path P] [--typed] [--timeout-s S]
[--duckdb-memory-limit SIZE] [--query-tag T] [--export-dir D]`, over stdio.

The server, its tools, what a tool returns, the listing's size and how it starts, on the
public boundary only: it imports names
of `semantic_rails`'s public names and modules of this folder, nothing else of the engine.

- `--path` names the package folder; without it, the folder the server is started in.
- `--export-dir` enables local dataset export to the named directory.
- `--typed` sends, for each call, one line and the typed result as `structuredContent`.
  Without it a reply is `render_text` of the typed result and nothing else.
- `--timeout-s` bounds engine-managed warehouse calls, including connection startup. The default
  is 30 seconds and zero disables the bound. `--query-tag` tags query statements.
- It serves stdio only. The package is loaded when a tool is first called and
  again when one of its files changes; a package that does not load makes each call a tool error
  that gives the count of its errors, and the check report goes to the operator's log (stderr).
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path

from semantic_rails import __version__

from ._serve import check_start_flags, serve
from ._tools import INSTRUCTIONS, ConnectionFactory, Loaded, Operator, memory_bytes, tools

__all__ = ["ConnectionFactory", "main"]


def main(
    argv: Sequence[str] | None = None, *, connection_factory: ConnectionFactory | None = None
) -> None:
    """Serve stdio. An optional factory supplies a connection map or borrowed executor per call."""
    parser = argparse.ArgumentParser(
        prog="semantic-rails-query-mcp",
        description="Serve the Query MCP of one semantic package over stdio.",
    )
    parser.add_argument("--path", default=".", help="the package folder (default: this folder)")
    parser.add_argument(
        "--typed", action="store_true", help="send the typed result as structuredContent"
    )
    parser.add_argument(
        "--timeout-s",
        type=float,
        default=None,
        help="warehouse call timeout in seconds (default 30, 0 disables)",
    )
    parser.add_argument(
        "--duckdb-memory-limit",
        type=memory_bytes,
        default="1GB",
        metavar="SIZE",
        help="embedded DuckDB buffer limit, e.g. 512MB or 2GiB (default 1GB)",
    )
    parser.add_argument("--query-tag", default=None, help="tag each query's warehouse statements")
    parser.add_argument("--export-dir", type=Path, help="enable dataset export in this directory")
    args = parser.parse_args(argv)
    problem = check_start_flags(args.timeout_s or None, args.query_tag)
    if problem is not None:
        parser.error(problem)
    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        parser.error(f"--path {args.path} is not a folder")
    operator = Operator(
        args.typed, args.timeout_s, args.query_tag, connection_factory, args.duckdb_memory_limit
    )
    loaded = Loaded(root)
    enabled = tools(loaded, operator)
    with ExitStack() as stack:
        if args.export_dir is not None:
            from ._dataset import dataset_tool

            try:
                enabled.append(dataset_tool(loaded, operator, args.export_dir, stack))
            except (OSError, ValueError, RuntimeError):
                parser.error(
                    "--export-dir requires an existing, pinnable directory on Linux or macOS"
                )
        serve("semantic-rails-query", __version__, INSTRUCTIONS, enabled, typed=args.typed)
