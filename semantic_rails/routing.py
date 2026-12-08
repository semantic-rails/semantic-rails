"""semantic_rails.routing: the router.

Plain ways, the default way, what one reference reads, and a whole call (every reference each
measure must reach, the moments a dated model is read at, the clock that dates each measure), with
the routing refusals. Also the unmatched cases the SQL piece counts. The router reads a
`LoadedPackage`, never a warehouse, and raises nothing for anything in a package or a call; where
the routing rules are silent the answer is `not_available`, reason `unsupported`.
"""

from __future__ import annotations

import threading as threading
import weakref as weakref
from collections.abc import Callable as Callable
from collections.abc import Iterator as Iterator
from collections.abc import Mapping as Mapping
from collections.abc import Sequence as Sequence
from dataclasses import dataclass as dataclass
from dataclasses import field as field
from dataclasses import replace as replace
from typing import Any as Any
from typing import Literal as Literal

from semantic_rails.call import ParsedCall as ParsedCall
from semantic_rails.call import ParsedTime as ParsedTime
from semantic_rails.grammar import And as And
from semantic_rails.grammar import Arithmetic as Arithmetic
from semantic_rails.grammar import ChainStep as ChainStep
from semantic_rails.grammar import Comparison as Comparison
from semantic_rails.grammar import Conversion as Conversion
from semantic_rails.grammar import DistinctCount as DistinctCount
from semantic_rails.grammar import ForEntry as ForEntry
from semantic_rails.grammar import GrammarError as GrammarError
from semantic_rails.grammar import InList as InList
from semantic_rails.grammar import IsNull as IsNull
from semantic_rails.grammar import MeasureLine as MeasureLine
from semantic_rails.grammar import MetricLine as MetricLine
from semantic_rails.grammar import NameRef as NameRef
from semantic_rails.grammar import Negative as Negative
from semantic_rails.grammar import Not as Not
from semantic_rails.grammar import Or as Or
from semantic_rails.grammar import Reference as Reference
from semantic_rails.grammar import Share as Share
from semantic_rails.grammar import Statistic as Statistic
from semantic_rails.grammar import TextMatch as TextMatch
from semantic_rails.grammar import TimeFunction as TimeFunction
from semantic_rails.grammar import parse as parse
from semantic_rails.grammar import print_tree as print_tree
from semantic_rails.package_model import EntityDef as EntityDef
from semantic_rails.package_model import KeyLine as KeyLine
from semantic_rails.package_model import LinkDef as LinkDef
from semantic_rails.package_model import LoadedPackage as LoadedPackage
from semantic_rails.package_model import ModelDef as ModelDef
from semantic_rails.package_model import RouteDef as RouteDef
from semantic_rails.refusal import ByName as ByName
from semantic_rails.refusal import CallError as CallError
from semantic_rails.refusal import Instead as Instead
from semantic_rails.refusal import Option as Option
from semantic_rails.refusal import Refusal as Refusal
from semantic_rails.refusal import RoutingEntry as RoutingEntry
from semantic_rails.refusal import Way as Way

from ._routing.call_inputs import _call_clocks as _call_clocks
from ._routing.call_inputs import _call_counts as _call_counts
from ._routing.call_inputs import _condition_fault as _condition_fault
from ._routing.call_inputs import _condition_references as _condition_references
from ._routing.call_inputs import _formula_names as _formula_names
from ._routing.call_inputs import _swap as _swap
from ._routing.call_inputs import _written as _written
from ._routing.call_inputs import call_faults as call_faults
from ._routing.call_router import _PLACE_RANK as _PLACE_RANK
from ._routing.call_router import VERDICT_RANK as VERDICT_RANK
from ._routing.call_router import _CallRouter as _CallRouter
from ._routing.call_router import _entry as _entry
from ._routing.call_router import _failed_entry as _failed_entry
from ._routing.call_router import _step_word as _step_word
from ._routing.call_router import _time_send as _time_send
from ._routing.call_router import _unique as _unique
from ._routing.call_router import _Use as _Use
from ._routing.calls import _dated_by_several as _dated_by_several
from ._routing.calls import _homes as _homes
from ._routing.calls import _listing_references as _listing_references
from ._routing.calls import _no_any as _no_any
from ._routing.calls import _possible as _possible
from ._routing.calls import _reaches as _reaches
from ._routing.calls import _reads_own_versions as _reads_own_versions
from ._routing.calls import _statistics as _statistics
from ._routing.calls import _tried as _tried
from ._routing.calls import _unlisted as _unlisted
from ._routing.calls import counted_entities as counted_entities
from ._routing.calls import drop_unreached as drop_unreached
from ._routing.calls import listing_anchor as listing_anchor
from ._routing.calls import listing_candidates as listing_candidates
from ._routing.calls import listing_possible as listing_possible
from ._routing.calls import route_call as route_call
from ._routing.calls import route_call_ranked as route_call_ranked
from ._routing.calls import route_listing as route_listing
from ._routing.memo import _MEMO_DONE as _MEMO_DONE
from ._routing.memo import _MEMO_LOCK as _MEMO_LOCK
from ._routing.memo import _MEMOS as _MEMOS
from ._routing.memo import _MISSING as _MISSING
from ._routing.memo import _WORKING as _WORKING
from ._routing.memo import __annotations__ as __annotations__
from ._routing.memo import _memo as _memo
from ._routing.memo import _once as _once
from ._routing.moments import _as_the_rows_hold as _as_the_rows_hold
from ._routing.moments import _in_listed_row as _in_listed_row
from ._routing.moments import _moment_words as _moment_words
from ._routing.moments import _moments as _moments
from ._routing.moments import _own_key as _own_key
from ._routing.moments import _row_moments as _row_moments
from ._routing.moments import moment_text as moment_text
from ._routing.references import _ANY_IN_WHERE_FIX as _ANY_IN_WHERE_FIX
from ._routing.references import _BY_NAME as _BY_NAME
from ._routing.references import _MEASURE_IN_WHERE_FIX as _MEASURE_IN_WHERE_FIX
from ._routing.references import _MODEL_NAME_FIX as _MODEL_NAME_FIX
from ._routing.references import _NOTHING_REACHES as _NOTHING_REACHES
from ._routing.references import _ask as _ask
from ._routing.references import _call_key as _call_key
from ._routing.references import _Chain as _Chain
from ._routing.references import _defined_elsewhere as _defined_elsewhere
from ._routing.references import _disallowed as _disallowed
from ._routing.references import _elsewhere as _elsewhere
from ._routing.references import _entity_reading as _entity_reading
from ._routing.references import _Fail as _Fail
from ._routing.references import _finish as _finish
from ._routing.references import _invalid as _invalid
from ._routing.references import _is_key_column as _is_key_column
from ._routing.references import _is_model_name as _is_model_name
from ._routing.references import _model_name_fault as _model_name_fault
from ._routing.references import _no_way as _no_way
from ._routing.references import _not_defined_disallowed as _not_defined_disallowed
from ._routing.references import _own_columns as _own_columns
from ._routing.references import _print_steps as _print_steps
from ._routing.references import _raw_column as _raw_column
from ._routing.references import _reached_role as _reached_role
from ._routing.references import _read as _read
from ._routing.references import _refuse as _refuse
from ._routing.references import _replace_refusal as _replace_refusal
from ._routing.references import _role_reading as _role_reading
from ._routing.references import _row_entity as _row_entity
from ._routing.references import _row_names as _row_names
from ._routing.references import _since_member_step as _since_member_step
from ._routing.references import _single as _single
from ._routing.references import _tables as _tables
from ._routing.references import _with_options as _with_options
from ._routing.references import _with_rest as _with_rest
from ._routing.references import column_readers as column_readers
from ._routing.references import resolve_reference as resolve_reference
from ._routing.references import unlisted_column_message as unlisted_column_message
from ._routing.types import ChosenBy as ChosenBy
from ._routing.types import EntityWay as EntityWay
from ._routing.types import Hop as Hop
from ._routing.types import MomentRead as MomentRead
from ._routing.types import Place as Place
from ._routing.types import Reading as Reading
from ._routing.types import RoutedCall as RoutedCall
from ._routing.types import RoutedMeasure as RoutedMeasure
from ._routing.types import WayChoice as WayChoice
from ._routing.unmatched import UnmatchedCheck as UnmatchedCheck
from ._routing.unmatched import unmatched_checks as unmatched_checks
from ._routing.ways import _along_links as _along_links
from ._routing.ways import _any_hop as _any_hop
from ._routing.ways import _first_line as _first_line
from ._routing.ways import _hangs_off as _hangs_off
from ._routing.ways import _link_hop as _link_hop
from ._routing.ways import _link_step as _link_step
from ._routing.ways import _member_role as _member_role
from ._routing.ways import _members as _members
from ._routing.ways import _onward as _onward
from ._routing.ways import _own_hop as _own_hop
from ._routing.ways import _pick as _pick
from ._routing.ways import _picked as _picked
from ._routing.ways import _plain_keys as _plain_keys
from ._routing.ways import _plain_ways as _plain_ways
from ._routing.ways import _reached as _reached
from ._routing.ways import _reached_from as _reached_from
from ._routing.ways import _role_route as _role_route
from ._routing.ways import _roles as _roles
from ._routing.ways import _route_way as _route_way
from ._routing.ways import _suggest as _suggest
from ._routing.ways import _suggested as _suggested
from ._routing.ways import _Suggestion as _Suggestion
from ._routing.ways import default_way as default_way
from ._routing.ways import plain_ways as plain_ways

# Keep the original module paths for introspection and serialized routing objects.
for _definition in tuple(globals().values()):
    if str(getattr(_definition, "__module__", "")).startswith("semantic_rails._routing."):
        _definition.__module__ = __name__
        if isinstance(_definition, type):
            for _member in vars(_definition).values():
                if str(getattr(_member, "__module__", "")).startswith("semantic_rails._routing."):
                    _member.__module__ = __name__
del _definition, _member
