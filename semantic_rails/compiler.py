"""The home of ``build_statements``: every statement a call would run,
as trees of :mod:`semantic_rails.sql_ast`. The builder itself is the private package
``semantic_rails._statements``; this module only hands a call to it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import datetime as dt

    from .package_model import LoadedPackage
    from .refusal import Refusal
    from .routing import RoutedCall
    from .seam import BoundView
    from .sql_ast import StatementSet


def build_statements(
    package: LoadedPackage,
    routed: RoutedCall,
    *,
    now: dt.datetime,
    view: BoundView | None = None,
) -> StatementSet | Refusal:
    """Every statement a 0.4.0 call would run, as trees, or a ``Refusal`` (``not_available``,
    ``unsupported``) for a shape it cannot build. It opens no connection and reads no clock:
    ``now`` is handed in."""
    from ._statements import build

    return build(package, routed, now=now, view=view)
