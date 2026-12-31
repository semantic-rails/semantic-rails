"""Parsed grammar nodes and tree traversal."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass, fields, is_dataclass
from decimal import Decimal
from typing import Any, Literal

from semantic_rails.shapes import Grain, MeasureClass

Form = Literal[
    "measure_line",  # a measure's line                         -> MeasureLine
    "row_value",  # a derived: value                         -> RowValue
    "metric_line",  # a metric file's line                     -> MetricLine
    "call_formula",  # a composition in a call                  -> Formula
    "condition",  # a condition                              -> Condition
    "row_condition",  # a caller's RowCondition.where          -> Condition, every value a Parameter
    "for_entry",  # a for: entry                             -> ForEntry
    "call_for_entry",  # a for entry of a call               -> ForEntry or AnyEntry
    "reference",  # a by entry, a chain, a clock as listed   -> Reference
    "order_entry",  # an order entry                           -> OrderEntry
    "period",  # a period literal                         -> Period
    "key_columns",  # the left of a key line: "a + b"          -> tuple[str, ...]
    "key_line",  # "<kind> <entity>[ as <role>]"            -> KeySpec
    "link_key",  # "a -> b", "a ->? b", "a <-> b"            -> LinkKey
    "route_key",  # "<model> -> <entity>"                    -> RouteKey
    "route_value",  # "through x.y[ as r]", "as r"             -> RouteValue
]


class GrammarError(ValueError):
    code: str  # the error's code
    problem: str  # what is wrong, plain words
    fix: str  # the accepted form, as a line to write
    text: str  # the text that was being read
    position: int  # 0-based offset in text where reading stopped

    def __init__(self, code: str, problem: str, fix: str, text: str, position: int) -> None:
        super().__init__(f"{code}: {problem}")
        self.code = code
        self.problem = problem
        self.fix = fix
        self.text = text
        self.position = max(0, min(position, len(text)))


# ---------------------------------------------------------------- the parsed tree
CmpOp = Literal["=", "!=", "<", "<=", ">", ">="]


@dataclass(frozen=True)
class ChainStep:
    name: str  # an entity, a role, an attribute, a dimension, a column or a clock
    any: bool = False  # written any(<name>)
    quoted: bool = False  # written in double quotes ("amount")


@dataclass(frozen=True)
class Reference:  # a name with its way: status, account.plan, user.account.plan, any(user).country
    steps: tuple[ChainStep, ...]  # in the order written; the parser does not know what each names


@dataclass(frozen=True)
class Lit:  # a literal
    kind: Literal["text", "number", "boolean", "null", "period"]
    value: (
        str | int | Decimal | bool | None
    )  # text without its quotes; a period as written ("2026-06-30");
    # a number written without a point is an int (6), with one a Decimal
    # (Decimal("0.9")), never a float


@dataclass(frozen=True)
class Parameter:  # :name, in a caller's row condition only
    name: str  # without the colon


@dataclass(frozen=True)
class CallNode:  # one of the closed calls of a row value, in lower case
    name: str  # "substr", "date_trunc", "cast", "coalesce", ...
    args: tuple[RowValue, ...]  # a quoted unit, grain or type is a Lit of kind text


@dataclass(frozen=True)
class If:  # if(condition, a, b)
    condition: Condition
    then: RowValue
    otherwise: RowValue


@dataclass(frozen=True)
class Arithmetic:  # + - * /, in a row value and in a formula
    op: Literal["+", "-", "*", "/"]
    left: Any  # a RowValue in a row value, a Formula in a formula
    right: Any


@dataclass(frozen=True)
class Negative:  # -x
    operand: Any


@dataclass(frozen=True)
class Comparison:
    name: Reference
    op: CmpOp
    value: Lit | Reference | Parameter


@dataclass(frozen=True)
class InList:  # name in (...), name not in (...)
    name: Reference
    values: tuple[Lit | Parameter, ...]
    negated: bool = False


@dataclass(frozen=True)
class IsNull:  # name is null, name is not null
    name: Reference
    negated: bool = False


@dataclass(frozen=True)
class TextMatch:  # name contains 'x', starts_with, ends_with; "not" is a Not around it
    name: Reference
    word: Literal["contains", "starts_with", "ends_with"]
    text: str | Parameter


@dataclass(frozen=True)
class And:
    args: tuple[Condition, ...]  # two or more; "a and b and c" is one node of three


@dataclass(frozen=True)
class Or:
    args: tuple[Condition, ...]


@dataclass(frozen=True)
class Not:
    arg: Condition


@dataclass(frozen=True)
class MeasureLine:
    function: Literal[
        "count",
        "count_distinct",
        "sum",
        "avg",
        "min",
        "max",
        "median",
        "percentile",
        "last",
        "first",
    ]
    argument: Any  # None for count(); a Reference for count_distinct (entity, role, chain
    # or dimension: the loader decides which); otherwise a RowValue
    p: Decimal | None  # percentile only
    where: Condition | None
    by: Reference | None  # the clock, as the table lists it
    unit: str | None  # after "as"


@dataclass(frozen=True)
class NameRef:  # a measure or a metric by name, with an optional extra row condition
    name: str
    where: Condition | None = None


@dataclass(frozen=True)
class Statistic:  # stat(formula[ per target]); percentile(formula[ per target], p)
    stat: Literal["sum", "avg", "min", "max", "median", "percentile"]
    input: Any  # a Formula
    per: (
        Reference | str | None
    )  # an entity, role or chain as a Reference; a grain word as a plain string; None: row level
    p: Decimal | None


@dataclass(frozen=True)
class TimeFunction:  # ytd, qtd, mtd, running, previous, rolling
    function: Literal["ytd", "qtd", "mtd", "running", "previous", "rolling"]
    input: Any  # a Formula
    count: int | None = None  # previous(m, 1 year) -> 1; rolling(m, 7 days) -> 7
    unit: Grain | None = None  # in the singular
    over_all_time: bool = False  # running(m over all time)


@dataclass(frozen=True)
class Share:  # share(m), share(m across <by column>)
    input: Any
    across: Reference | None = None


@dataclass(frozen=True)
class At:
    input: Any
    by: tuple[Reference, ...]


@dataclass(frozen=True)
class Rank:
    function: str
    input: Any
    direction: str


@dataclass(frozen=True)
class Conversion:
    base: str
    converted: str
    per: tuple[str, ...]
    count: int
    unit: Literal["minute", "hour", "day", "week", "month", "quarter", "year"]

    @property
    def match_refs(self) -> tuple[Reference, ...]:
        """Each name is resolved independently on both operands."""
        return tuple(Reference((ChainStep(key),)) for key in self.per)


@dataclass(frozen=True)
class DistinctCount:  # count_distinct(<dimension>), composed in a call only
    dimension: Reference


@dataclass(frozen=True)
class Extremum(DistinctCount):  # min(<dimension>) or max(<dimension>), composed in a call only
    """Read from the rows a `count_distinct` of the same dimension counts, so whatever finds,
    routes or permits a distinct count finds this too. The text parses as a `Statistic` of a
    name: only the package says that the name is a dimension (`_routing.names_read`)."""

    function: Literal["min", "max"]


@dataclass(frozen=True)
class MetricLine:  # formula [ as unit ]
    formula: Any
    unit: str | None


@dataclass(frozen=True)
class Period:  # a period literal
    text: str  # as written: "2026", "2026-Q1", "2026-06", "2026-06-30"
    size: Literal["year", "quarter", "month", "day"]
    first_day: dt.date
    last_day: dt.date  # included


@dataclass(frozen=True)
class ForEntry:  # <entity> with <measure> | (<measure> where ...) <cmp> <number> [scope]
    entity: str
    measure: str  # a measure or a metric
    op: CmpOp
    number: int | Decimal
    where: Condition | None  # on the rows the measure counts
    scope: Any  # None (nothing written), "window", "all_time", or a Period


@dataclass(frozen=True)
class AnyEntry(ForEntry):
    """`<entity> with [not] any(<member> [where ...]) [scope]`: whether the entity has a member that
    passes, or has none. Read as the entry that counts the rows of the table that joins the two,
    `any(<member>)`, above 0, or at 0 with `not`."""

    member: str = ""  # the entity whose members are tested
    model: str = ""  # the table that joins them, once the package is read; "" while it is not

    @property
    def negated(self) -> bool:
        return self.op == "="


@dataclass(frozen=True)
class OrderEntry:  # "<result column> [asc|desc]"
    column: str
    descending: bool


@dataclass(frozen=True)
class KeySpec:  # the value of a key line
    kind: Literal["primary", "unique", "foreign"]
    entity: str
    role: str | None


@dataclass(frozen=True)
class LinkKey:  # the key of a links: line
    source: str
    target: str
    arrow: Literal["->", "->?", "<->"]


@dataclass(frozen=True)
class RouteKey:  # the key of a routes: line
    model: str
    entity: str


@dataclass(frozen=True)
class RouteValue:  # the value of a routes: line
    through: tuple[str, ...]  # every name between, in order; empty for a bare "as <role>"
    as_role: str | None


RowValue = Reference | Lit | CallNode | If | Arithmetic | Negative

Condition = Comparison | InList | IsNull | TextMatch | And | Or | Not

Formula = (
    Lit
    | NameRef
    | Statistic
    | TimeFunction
    | Share
    | At
    | Rank
    | Conversion
    | DistinctCount
    | Arithmetic
    | Negative
)

Tree = (
    MeasureLine
    | MetricLine
    | RowValue
    | Formula
    | Condition
    | ForEntry
    | OrderEntry
    | Period
    | KeySpec
    | LinkKey
    | RouteKey
    | RouteValue
    | tuple
)


# ---------------------------------------------------------------- governed aggregation
@dataclass(frozen=True)
class Governance:
    measure_class: MeasureClass
    allows: frozenset[str]  # the Operation names with at least one allowed form, after allow:
    across_groups: bool  # may the bare measure be added up across groups
    across_periods: bool  # and across periods
    numeric: bool | None = True  # None: the warehouse must establish an extremum's input type

    @property
    def advertised(self) -> frozenset[str]:
        return self.allows if self.numeric else self.allows & {"min", "max", "previous"}


@dataclass(frozen=True)
class MeasureFacts:  # what check_formula needs to know about one measure
    name: str
    governance: Governance
    primary_entity: (
        str | None
    )  # the entity of its model's primary key line; None when the model has none
    snapshot_of: str | None  # the entity of its model's snapshot:; None when it has none
    snapshot_every: str | None  # that snapshot's every column


def _tree_depth(tree: Any) -> int:
    """How many nodes deep a tree goes, counted with a stack so that no depth can overflow it."""
    deepest = 0
    stack: list[tuple[Any, int]] = [(tree, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, tuple):
            stack.extend((item, depth) for item in node)
        elif is_dataclass(node) and not isinstance(node, type):
            deepest = max(deepest, depth)
            for field in fields(node):
                value = getattr(node, field.name)
                if is_dataclass(value) or isinstance(value, tuple):
                    stack.append((value, depth + 1))
    return deepest


def _walk(node: Any) -> Iterator[Any]:
    """Every node of a tree, the root first, with no recursion."""
    stack = [node]
    while stack:
        item = stack.pop()
        yield item
        if isinstance(item, tuple):
            stack.extend(reversed(item))
        elif is_dataclass(item) and not isinstance(item, type):
            values = [getattr(item, f.name) for f in fields(item)]
            stack.extend(v for v in reversed(values) if is_dataclass(v) or isinstance(v, tuple))
