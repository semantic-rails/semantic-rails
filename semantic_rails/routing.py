"""semantic_rails.routing: the router.

Plain ways, the default way, what one reference reads, and a whole call (every reference each
measure must reach, the moments a dated model is read at, the clock that dates each measure), with
the routing refusals. Also the unmatched cases the SQL piece counts. The router reads a
`LoadedPackage`, never a warehouse, and raises nothing for anything in a package or a call; where
the routing rules are silent the answer is `not_available`, reason `unsupported`.
"""

from __future__ import annotations

from semantic_rails._routing.call_inputs import (
    answer_measures,
    call_faults,
    names_read,
)
from semantic_rails._routing.call_router import (
    VERDICT_RANK,
)
from semantic_rails._routing.calls import (
    counted_entities,
    drop_unreached,
    listing_anchor,
    listing_candidates,
    listing_possible,
    route_call,
    route_call_ranked,
    route_listing,
)
from semantic_rails._routing.clocks import members_read
from semantic_rails._routing.members import route_members
from semantic_rails._routing.moments import (
    moment_text,
)
from semantic_rails._routing.references import (
    UNANSWERED,
    _disallowed,
    _own_columns,
    _split_columns,
    column_readers,
    resolve_reference,
    unlisted_column_message,
)
from semantic_rails._routing.types import (
    ChosenBy,
    EntityWay,
    Hop,
    MemberScan,
    MomentRead,
    Place,
    Reading,
    RoutedCall,
    RoutedMeasure,
    WayChoice,
)
from semantic_rails._routing.unmatched import (
    UnmatchedCheck,
    unmatched_checks,
)
from semantic_rails._routing.ways import (
    default_way,
    plain_ways,
)

__all__ = [
    "ChosenBy",
    "EntityWay",
    "Hop",
    "MemberScan",
    "MomentRead",
    "Place",
    "Reading",
    "RoutedCall",
    "RoutedMeasure",
    "UNANSWERED",
    "UnmatchedCheck",
    "VERDICT_RANK",
    "members_read",
    "WayChoice",
    "_disallowed",
    "_own_columns",
    "_split_columns",
    "answer_measures",
    "call_faults",
    "column_readers",
    "counted_entities",
    "default_way",
    "drop_unreached",
    "names_read",
    "listing_anchor",
    "listing_candidates",
    "listing_possible",
    "moment_text",
    "plain_ways",
    "resolve_reference",
    "route_call",
    "route_call_ranked",
    "route_listing",
    "route_members",
    "unlisted_column_message",
    "unmatched_checks",
]
