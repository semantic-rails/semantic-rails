"""Why a warehouse refused a call that compares a column with a literal of another type.

Asked once a statement has failed, never before: what a warehouse compares by an implicit
cast differs from one to the next, and with the rows, so no rule of the engine's own could refuse
such a comparison and never refuse one that is answered.

Under a caller's row conditions it is asked first (``before``), and by the types alone: a reply
does not depend on the rows the view hides, so whether a literal is taken cannot depend on rows.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING

from semantic_rails._comparison_types import family, literal_fault, refused_by_type
from semantic_rails._statements import literals
from semantic_rails._view_slots import values_for
from semantic_rails._warehouse_errors import ConnectionFailed, StatementFailed
from semantic_rails.refusal import Refusal
from semantic_rails.renderer import render_statement
from semantic_rails.seam import verify_statement

if TYPE_CHECKING:
    from semantic_rails._connection import WarehouseConnection
    from semantic_rails.caller_view import CallerView
    from semantic_rails.package_model import LoadedPackage
    from semantic_rails.result import WarehouseError
    from semantic_rails.routing import RoutedCall
    from semantic_rails.seam import BoundView


@dataclass(frozen=True)
class LiteralFaults:
    """The comparisons with literals of one routed call, read on its own open connection."""

    package: LoadedPackage
    routed: RoutedCall
    now: dt.datetime
    view: CallerView | None
    bound: BoundView | None

    def before(self, conn: WarehouseConnection) -> Refusal | None:
        """Under a row condition, the refusal of a literal that is not written as its column's
        own type, before a statement reads a row. A fault of the warehouse is raised."""
        if self.bound is None or not self.bound.conditions:
            return None
        return self._found(conn, exact=True)

    def of_error(self, conn: WarehouseConnection, error: WarehouseError) -> Refusal | None:
        """The refusal that says which literal to change, for a statement the warehouse refused
        over a type; None when the call wrote no such literal, and the error stands as it is."""
        if not refused_by_type(self.package.warehouse, error):
            return None
        try:
            return self._found(conn)
        except (ConnectionFailed, StatementFailed):
            return None

    def _found(self, conn: WarehouseConnection, *, exact: bool = False) -> Refusal | None:
        """At most one statement, which reads types and no row, through the caller's view as every
        statement is. The reply names only what the call wrote, and `permit` has passed it. Any
        fault met here but the warehouse's own leaves the call's reply as it was."""
        try:
            uses, statement = literals(self.package, self.routed, now=self.now, view=self.bound)
            types: dict[str, object] = {}
            if statement is not None:
                tree = statement.tree
                if self.bound and verify_statement(self.package, tree, self.bound) is not None:
                    return None
                rendered = render_statement(tree, self.package.warehouse)
                values = values_for(self.view, rendered.parameters) if self.view else ()
                names = tuple(field.alias for field in tree.select)
                (row,) = conn.run(rendered, values, purpose="comparison_types", columns=names).rows
                types = dict(zip(names, row, strict=True))
        except (ConnectionFailed, StatementFailed):
            raise
        except Exception:  # noqa: BLE001
            return None
        errors = {}
        for use in uses:
            kind = use.family if use.typed_by is None else family(str(types[use.typed_by]))
            fault = literal_fault(use.at, use.node, kind, clock=use.clock, exact=exact)
            if fault is not None:
                errors[fault.at, fault.problem] = fault
        if not errors:
            return None
        return Refusal(
            "invalid_request",
            None,
            None,
            "the call could not be read",
            errors=tuple(errors.values()),
        )
