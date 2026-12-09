"""``semantic-rails`` console-script implementation.

The commands are those of :mod:`semantic_rails.cli._new_engine`: ``query``, ``catalog``,
``values``, ``check``, ``export``, ``export-contract`` and ``mcp stdio``, and a top-level ``--version``.
:func:`main` is the console-script entry point and is re-exported by :mod:`semantic_rails.__main__`.
"""

from __future__ import annotations

import sys


def main() -> None:
    """Run the command in ``sys.argv``."""
    from ._new_engine import run

    raise SystemExit(run(sys.argv[1:]))


__all__ = ["main"]
