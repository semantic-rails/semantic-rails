"""semantic_rails.call: the call a caller sends, read with the grammar.

Implements `Call`, `CallTime`, `ParsedMetric`, `ParsedTime`, `ParsedCall` and `parse_call`:
validators on `Call` read each string with `semantic_rails.grammar.parse`, check that a composition
has exactly one key, that `from` and `to` come together, that `fill` has a `grain`, and that `now`
reads as an ISO date-time or a date. Each error's type is its fault (a grammar code, or a named
fault such as `fill_without_grain`), with `at`, `problem` and `fix` in its context, and every bad
entry of a list is reported. `parse_call` takes a `Call` that validated and raises nothing.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import Any, Literal

from pydantic import (
    Field,
    ModelWrapValidatorHandler,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError, ValidationError

from semantic_rails.grammar import (
    _MAX_DEPTH,
    _MAX_TREE_DEPTH,
    And,
    At,
    Conversion,
    DistinctCount,
    ForEntry,
    Form,
    GrammarError,
    NameRef,
    OrderEntry,
    Period,
    Reference,
    _children,
    _depth,
    _rebuilt,
    _tree_depth,
    _walk,
    parse,
    print_tree,
)
from semantic_rails.shapes import Grain, StrictShape

_NAME = re.compile(r"[a-z][a-z0-9_]*")


_LARGEST = 2**63 - 1


def _refuse(fault: str, at: str, problem: str, fix: str) -> PydanticCustomError:
    """A validator's error: its type is the fault, with at, problem and fix in its context."""
    return PydanticCustomError(fault, "{problem}", {"at": at, "problem": problem, "fix": fix})


def _read(text: str, form: Form, at: str) -> Any:
    """One string of the call, read as `form`; a GrammarError becomes an error of its own code."""
    try:
        return parse(text, form)
    except GrammarError as error:
        raise _refuse(error.code, at, error.problem, error.fix) from None


def _fault(loc: tuple[str | int, ...], error: PydanticCustomError, value: Any) -> InitErrorDetails:
    return InitErrorDetails(type=error, loc=loc, input=value)


def _report(title: str, faults: list[InitErrorDetails]) -> None:
    """Raise every fault at once, each at its own location."""
    if faults:
        raise ValidationError.from_exception_data(title, faults)


def _entry_faults(
    values: list[Any], key: str, check: Callable[[Any, str], object]
) -> list[InitErrorDetails]:
    """The fault of every bad entry of a list field, each at (key, i)."""
    faults: list[InitErrorDetails] = []
    for index, value in enumerate(values):
        try:
            check(value, f"{key}[{index}]")
        except PydanticCustomError as error:
            faults.append(_fault((index,), error, value))
    return faults


def _each(values: list[Any], key: str, check: Callable[[Any, str], object]) -> list[Any]:
    """Check every entry of a list field, so that each bad entry is reported at (key, i)."""
    _report("Call", _entry_faults(values, key, check))
    return values


def _reader(form: Form) -> Callable[[str, str], object]:
    return lambda text, at: _read(text, form, at)


def _read_now(text: str) -> dt.datetime:
    """An ISO date-time or a date; no offset is UTC; a date is its first instant."""
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            moment = dt.datetime.combine(dt.date.fromisoformat(text), dt.time())
        else:
            moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise _refuse(
            "bad_now",
            "time.now",
            f"{text!r} is not an ISO date-time or date.",
            "write now as 2026-07-01T00:00:00Z or 2026-07-01",
        ) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.UTC)
    return moment.astimezone(dt.UTC)


class CallTime(StrictShape):
    from_: str | None = Field(default=None, alias="from")  # a period literal
    to: str | None = None  # a period literal, included
    grain: Grain | None = None
    clock: str | None = None  # a clock by its own name
    fill: Literal["none", "zero"] | None = None
    now: str | None = None  # an ISO date-time or date

    @field_validator("from_", "to")
    @classmethod
    def _period(cls, value: str | None, info: Any) -> str | None:
        if value is not None:
            _read(value, "period", "time.from" if info.field_name == "from_" else "time.to")
        return value

    @field_validator("clock")
    @classmethod
    def _clock(cls, value: str | None) -> str | None:
        if value is not None:
            _read(value, "reference", "time.clock")
        return value

    @field_validator("now")
    @classmethod
    def _now(cls, value: str | None) -> str | None:
        if value is not None:
            _read_now(value)
        return value

    @model_validator(mode="wrap")
    @classmethod
    def _together(cls, data: Any, handler: ModelWrapValidatorHandler[CallTime]) -> CallTime:
        """The checks across fields, run on the raw input so they are reported beside every fault
        of a single field."""
        faults = _time_faults(data) if isinstance(data, dict) else []
        try:
            time = handler(data)
        except ValidationError as error:
            _report("CallTime", [*_carried(error), *faults])
            raise
        _report("CallTime", faults)
        return time


def _carried(error: ValidationError) -> list[InitErrorDetails]:
    """The field faults pydantic found, each kept with its own type, to raise with the others."""
    carried: list[InitErrorDetails] = []
    for detail in error.errors(include_url=False):
        context = detail.get("ctx") or {}
        if "problem" in context:  # one of this module's faults
            carried.append(
                _fault(
                    tuple(detail["loc"]),
                    PydanticCustomError(detail["type"], "{problem}", context),
                    detail["input"],
                )
            )
        else:  # one of pydantic's own, such as a fill outside its literal
            carried.append(
                InitErrorDetails(
                    type=detail["type"],
                    loc=tuple(detail["loc"]),
                    input=detail["input"],
                    ctx=context,
                )
            )
    return carried


_TIME_KEYS = frozenset({"from", "to", "grain", "clock", "fill", "now"})


def _time_faults(data: dict[str, Any]) -> list[InitErrorDetails]:
    """from and to together, fill with a grain, and to not before from."""
    faults: list[InitErrorDetails] = []
    start, end = data.get("from"), data.get("to")
    # a lone end is its own fault only when nothing else explains it: a misspelt key ("through")
    # or an end of the wrong type is reported once, at its own place
    explained = bool(set(data) - _TIME_KEYS) or any(
        value is not None and not isinstance(value, str) for value in (start, end)
    )
    if not explained and (start is None) != (end is None):
        missing = "to" if end is None else "from"
        faults.append(
            _fault(
                (missing,),
                _refuse(
                    "from_and_to_together",
                    f"time.{missing}",
                    "from and to come together: a call sends both or neither.",
                    "write both from and to; both ends are included",
                ),
                None,
            )
        )
    # a fill that is not one of its words is already a fault of its own
    if data.get("fill") in ("none", "zero") and data.get("grain") is None:
        faults.append(
            _fault(
                ("fill",),
                _refuse(
                    "fill_without_grain",
                    "time.fill",
                    "fill fills the periods of a grain, and the call sends no grain.",
                    "add a grain, or leave out fill",
                ),
                data["fill"],
            )
        )
    if isinstance(start, str) and isinstance(end, str):
        try:
            first, last = parse(start, "period"), parse(end, "period")
        except GrammarError:
            return faults  # a bad period is reported by its own field
        if (
            isinstance(first, Period)
            and isinstance(last, Period)
            and last.last_day < first.first_day
        ):
            faults.append(
                _fault(
                    ("to",),
                    _refuse(
                        "to_before_from",
                        "time.to",
                        f"to ({end}) ends before from ({start}) begins.",
                        "send a to on or after from",
                    ),
                    end,
                )
            )
    return faults


class Call(StrictShape):
    metrics: list[str | dict[str, str]] = []  # a defined name, or {new name: formula}
    by: list[str] = []
    where: list[str] = []
    for_: list[str] = Field(default=[], alias="for")
    having: list[str] = []
    time: CallTime | None = None
    order: list[str] = []
    limit: int = Field(default=50, ge=1)
    offset: int = Field(default=0, ge=0)
    dry_run: bool = False
    distinct: bool = Field(default=True, exclude_if=lambda value: value)
    include_empty: bool = Field(default=False, exclude_if=lambda value: not value)
    show: list[str] | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("show")
    @classmethod
    def _show(cls, values: list[str] | None) -> list[str] | None:
        if values is not None and (not values or len(set(values)) != len(values)):
            raise _refuse(
                "invalid_projection",
                "show",
                "show needs one or more different result column names.",
                "list each column to display once, in display order",
            )
        return values

    @field_validator("metrics")
    @classmethod
    def _metrics(cls, values: list[str | dict[str, str]]) -> list[str | dict[str, str]]:
        # each entry on its own first, then the compositions that name one another
        faults = _entry_faults(values, "metrics", _check_metric)
        unread = {int(fault["loc"][0]) for fault in faults}
        faults = [*faults, *_chain_faults(values, unread)]
        _report("Call", sorted(faults, key=lambda fault: int(fault["loc"][0])))
        return values

    @field_validator("by")
    @classmethod
    def _by(cls, values: list[str]) -> list[str]:
        return _each(values, "by", _reader("reference"))

    @field_validator("where")
    @classmethod
    def _where(cls, values: list[str]) -> list[str]:
        return _each(values, "where", _reader("condition"))

    @field_validator("for_")
    @classmethod
    def _for(cls, values: list[str]) -> list[str]:
        return _each(values, "for", _reader("call_for_entry"))

    @field_validator("having")
    @classmethod
    def _having(cls, values: list[str], info: ValidationInfo) -> list[str]:
        # having compares result columns by name, so an entry that does not read is refused at
        # that entry with the columns it may compare
        names = [
            m if isinstance(m, str) else next(iter(m), "") for m in info.data.get("metrics", [])
        ]
        # a listing, which has no metric, has no value to compare
        fix = having_fix([*info.data.get("by", []), *names] if names else [])

        def check(text: str, at: str) -> object:
            try:
                return parse(text, "condition")
            except GrammarError as error:
                raise _refuse(error.code, at, error.problem, fix or error.fix) from None

        return _each(values, "having", check)

    @field_validator("limit", "offset")
    @classmethod
    def _fits(cls, value: int, info: ValidationInfo) -> int:
        # no ceiling of their own, but each fits a signed 64-bit integer
        if value > _LARGEST:
            key = str(info.field_name)
            raise _refuse(
                "too_large",
                key,
                f"{key} is larger than a signed 64-bit integer holds.",
                f"send a whole number up to {_LARGEST}",
            )
        return value

    @field_validator("order")
    @classmethod
    def _order(cls, values: list[str]) -> list[str]:
        return _each(values, "order", _reader("order_entry"))


def having_fix(columns: Iterable[str]) -> str:
    """The result columns a `having` entry can compare, "" with none: a condition reads neither
    the period's column, named by a word of the grammar, nor one made by `any()`."""

    def compared(name: str) -> bool:
        try:
            return parse(f"{name} is not null", "condition") is not None
        except GrammarError:
            return False

    names = ", ".join(filter(compared, dict.fromkeys(columns)))
    return names and f"compare a result column by name: {names}"


def _check_metric(entry: str | dict[str, str], at: str) -> None:
    """One entry of metrics: a defined name, or a composition {new name: formula}."""
    if isinstance(entry, str):
        if not isinstance(_read(entry, "call_formula", at), NameRef) or " " in entry.strip():
            raise _refuse(
                "unnamed_formula",
                at,
                "A formula in metrics needs a name for its result column.",
                f'give it a name: {{"<name>": "{entry}"}}',
            )
        return
    if len(entry) != 1:
        raise _refuse(
            "composition_keys",
            at,
            f"A composition has exactly one key, the new name; this one has {len(entry)}.",
            'send one {"<name>": "<formula>"} per composed metric',
        )
    ((name, formula),) = entry.items()
    if not _NAME.fullmatch(name):
        raise _refuse(
            "bad_composed_name",
            at,
            f"{name!r} is not a valid name for a composed metric.",
            "name it in lower-case letters, digits and _, starting with a letter",
        )
    _read(formula, "call_formula", f"{at}.{name}")


# ---------------------------------------------------------------- compositions that name others
# A composition may name a composition given before it in metrics; parse_call puts the earlier
# composition's tree in place of its name, so every formula of a parsed call names defined names
# only. The checks below run on the text alone, before any package is read.

_MAX_TERMS = 2000  # nodes of the expanded formulas of one call's chained compositions, in all


def _composition(entry: str | dict[str, str]) -> tuple[str, str] | None:
    """The new name and formula of a composition entry, None for a defined name."""
    if isinstance(entry, dict) and len(entry) == 1:
        ((name, formula),) = entry.items()
        return name, formula
    return None


def _given(entry: str | dict[str, str]) -> str | None:
    """The result column an entry names: a defined name as written, or a composition's new name;
    None for an entry that is neither."""
    if isinstance(entry, str):
        return entry.strip()
    written = _composition(entry)
    return None if written is None else written[0]


def formula_names(node: Any) -> Iterator[NameRef]:
    """The names a formula reads as formula names, in the order they are written; a name inside
    a condition is not one."""
    if isinstance(node, NameRef):
        yield node
    for child in _children(node):
        yield from formula_names(child)


@dataclass(frozen=True)
class _Size:
    """The size of an expanded formula, worked out from its parts without building it.

    `depth` is the deepest node outside the names' own conditions; `names` holds, for each name
    the formula reads, its depth and the shape of its condition (`_shape`); `conditions` counts
    the names with no condition, with one condition, and with an `and` of several."""

    nodes: int
    depth: int
    names: frozenset[tuple[int, int, int]]
    conditions: tuple[int, int, int]
    sealed: bool  # holds count_distinct or conversion, which no condition reaches

    def deepest(self) -> int:
        """The depth of the whole formula, as parse measures a tree."""
        below = (_below(kind, inner) + at for at, kind, inner in self.names)
        return max([self.depth, *below])

    def shifted(self, by: int) -> _Size:
        """The same formula placed `by` levels further down."""
        names = frozenset((at + by, kind, inner) for at, kind, inner in self.names)
        return _Size(self.nodes, self.depth + by, names, self.conditions, self.sealed)

    def carrying(self, condition: Any) -> _Size:
        """The formula with `condition` joined to the condition of every name in it."""
        kind, inner = _shape(condition)
        size = _count(condition)
        joined = kind == 2  # an `and` takes the name's own conditions in among its own
        bare, one, several = self.conditions
        nodes = self.nodes + bare * size + one * (size + 1 - joined) + several * (size - joined)
        names = frozenset(
            (at, *_joined((kind, inner), (own, deep))) for at, own, deep in self.names
        )
        conditions = (0, bare if kind == 1 else 0, one + several + (bare if kind == 2 else 0))
        return _Size(nodes, self.depth, names, conditions, self.sealed)


def _shape(condition: Any) -> tuple[int, int]:
    """A name's condition as (kind, inner depth): (0, 0) for none, (1, its depth) for one
    condition, (2, the depth of its deepest part) for an `and`."""
    if condition is None:
        return 0, 0
    if isinstance(condition, And):
        return 2, max(_tree_depth(part) for part in condition.args)
    return 1, _tree_depth(condition)


def _below(kind: int, inner: int) -> int:
    """How many levels a condition of this shape adds under its name."""
    return (0, inner, inner + 1)[kind]


def _joined(carried: tuple[int, int], own: tuple[int, int]) -> tuple[int, int]:
    """The shape of `_both(carried, own)`."""
    return carried if own[0] == 0 else (2, max(carried[1], own[1]))


def _count(node: Any) -> int:
    """How many nodes a tree holds."""
    return sum(1 for item in _walk(node) if not isinstance(item, tuple))


def _total(parts: list[_Size]) -> _Size:
    return _Size(
        nodes=sum(part.nodes for part in parts),
        depth=max(part.depth for part in parts),
        names=frozenset().union(*(part.names for part in parts)),
        conditions=(
            sum(part.conditions[0] for part in parts),
            sum(part.conditions[1] for part in parts),
            sum(part.conditions[2] for part in parts),
        ),
        sealed=any(part.sealed for part in parts),
    )


class _Unsized(Exception):
    """A formula names a composition whose own formula is at fault: it has no size."""


class _ChainFault(Exception):
    """A fault of one composition, placed at its entry by `_chain_faults`."""

    def __init__(self, fault: str, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.fault, self.problem, self.fix = fault, problem, fix


def _size(node: Any, at: int, sizes: dict[str, _Size | None]) -> _Size:
    """The size of `node`, `at` levels down, with each composition in `sizes` expanded."""
    if isinstance(node, NameRef) and node.name in sizes:
        named = sizes[node.name]
        if named is None:
            raise _Unsized
        if node.where is not None:
            if named.sealed:
                raise _ChainFault(
                    "composition_filter",
                    f"a filter on {node.name} cannot reach count_distinct or conversion",
                    f"write the condition inside {node.name}",
                )
            if not named.names:
                raise _ChainFault(
                    "composition_filter",
                    f"a filter on {node.name} has nothing to filter: {node.name} names no "
                    "measure or metric",
                    "write the condition on a measure or a metric",
                )
            named = named.carrying(node.where)
        return named.shifted(at - 1)
    if isinstance(node, NameRef):
        kind, inner = _shape(node.where)
        conditions = (int(kind == 0), int(kind == 1), int(kind == 2))
        nodes = 1 + (0 if node.where is None else _count(node.where))
        return _Size(nodes, at, frozenset({(at, kind, inner)}), conditions, False)
    children = _children(node)
    others = [
        getattr(node, f.name)
        for f in fields(node)
        if not any(getattr(node, f.name) is child for child in children)
    ]
    others = [value for value in others if is_dataclass(value) or isinstance(value, tuple)]
    own = _Size(
        nodes=1 + sum(_count(value) for value in others),
        depth=max([at, *(at + _tree_depth(value) for value in others)]),
        names=frozenset(),
        conditions=(0, 0, 0),
        sealed=isinstance(node, Conversion | DistinctCount),
    )
    return _total([own, *(_size(child, at + 1, sizes) for child in children)])


def _order_fault(
    name: str, tree: Any, index: int, first: dict[str, int], composed: set[int]
) -> None:
    """A composition may name only the compositions given before it. A name first given later as
    a plain entry is a measure or a metric, not a composition, and is read as one. A composition
    that names itself is left to the package's faults: its name may be a definition's."""
    for ref in formula_names(tree):
        place = first.get(ref.name)
        if place is not None and place > index and place in composed:
            raise _ChainFault(
                "composition_order",
                f"{name} names {ref.name}, which metrics gives later",
                f"give {ref.name} before {name}: a composed column may name only the composed "
                "columns before it",
            )


def _names_earlier(tree: Any, sizes: dict[str, _Size | None]) -> bool:
    """Whether a formula names a composition given before it."""
    return any(ref.name in sizes for ref in formula_names(tree))


class _Terms:
    """The terms, written out, of the compositions of one call that name an earlier
    composition: a running total, held to `_MAX_TERMS` for the whole call."""

    def __init__(self) -> None:
        self.total = 0

    @property
    def spent(self) -> bool:
        return self.total > _MAX_TERMS

    def take(self, name: str, size: _Size) -> None:
        """Count one composition; the one that takes the total past the limit is refused."""
        self.total += size.nodes
        if self.spent:
            raise _ChainFault(
                "composition_size",
                f"with {name}, the compositions of this call hold more than {_MAX_TERMS:,} terms "
                "in all, written out",
                "name fewer composed columns, or write shorter formulas",
            )


def _sized(name: str, tree: Any, sizes: dict[str, _Size | None], terms: _Terms) -> _Size:
    """The size of a composition's expanded formula. One that names an earlier composition counts
    toward the call's terms, and is refused deeper than a formula read from one text may be."""
    size = _size(tree, 1, sizes)
    if not _names_earlier(tree, sizes):
        return size
    if terms.spent:  # the call is already refused for its size: this one is not measured
        raise _Unsized
    terms.take(name, size)
    if size.deepest() > _MAX_TREE_DEPTH:
        raise _ChainFault(
            "composition_size",
            f"{name} nests too deep",
            f"name fewer composed columns inside {name}",
        )
    return size


def _written_out(name: str, tree: Any, trees: dict[str, Any]) -> Any:
    """A composition's formula with the earlier compositions it names written out; one whose
    written-out text nests more brackets than a text may is refused, since that text is the
    reply's `expr` and is sent again as one composition."""
    expanded = _expanded(tree, trees)
    if expanded is not tree and _depth(print_tree(expanded)) > _MAX_DEPTH:
        raise _ChainFault(
            "composition_size",
            f"{name} nests too deep",
            f"name fewer composed columns inside {name}",
        )
    return expanded


def _chain_faults(entries: list[str | dict[str, str]], unread: set[int]) -> list[InitErrorDetails]:
    """The faults of compositions that name other compositions: a name given after the
    composition itself, a filter that cannot be carried, a formula that expands too deep, and
    compositions that, written out, hold more terms in all than a call may. `unread` holds the
    entries already at fault on their own; a composition that names one of them is not
    measured."""
    first: dict[str, int] = {}
    for index, entry in enumerate(entries):
        given = _given(entry)
        if given is not None:  # a name given twice is given at its first place
            first.setdefault(given, index)
    composed = {index for index, entry in enumerate(entries) if _composition(entry) is not None}
    sizes: dict[str, _Size | None] = {}
    trees: dict[str, Any] = {}
    terms = _Terms()
    faults: list[InitErrorDetails] = []
    for index, entry in enumerate(entries):
        written = _composition(entry)
        if written is None:
            continue
        name, text = written
        size: _Size | None = None
        expanded = None
        if index not in unread:
            tree = parse(text, "call_formula")
            try:
                _order_fault(name, tree, index, first, composed)
                size = _sized(name, tree, sizes, terms)
                expanded = _written_out(name, tree, trees)
            except _ChainFault as fault:
                size = None
                error = _refuse(fault.fault, f"metrics[{index}]", fault.problem, fault.fix)
                faults.append(_fault((index,), error, entry))
            except _Unsized:
                pass
        if first[name] == index:
            sizes[name] = size
            if size is not None:
                trees[name] = expanded
    return faults


def _both(carried: Any, own: Any) -> Any:
    """One condition holding both: an `and` of their parts, the carried condition first."""
    if own is None:
        return carried
    return And(
        tuple(part for c in (carried, own) for part in (c.args if isinstance(c, And) else (c,)))
    )


def _filtered(node: Any, condition: Any) -> Any:
    """The formula with `condition` joined to the condition of every name in it."""
    if isinstance(node, NameRef):
        return NameRef(node.name, _both(condition, node.where))
    children = _children(node)
    if not children:
        return node
    return _rebuilt(node, [_filtered(child, condition) for child in children])


def _expanded(node: Any, earlier: dict[str, Any]) -> Any:
    """The formula with each name of an earlier composition replaced by that composition's
    expanded formula, a filter on the name carried onto every name inside it."""
    if isinstance(node, NameRef) and node.name in earlier:
        tree = earlier[node.name]
        return tree if node.where is None else _filtered(tree, node.where)
    children = _children(node)
    if not children:
        return node
    rebuilt = [_expanded(child, earlier) for child in children]
    if all(new is old for new, old in zip(rebuilt, children, strict=True)):
        return node
    return _rebuilt(node, rebuilt)


@dataclass(frozen=True)
class ParsedMetric:
    name: str  # the result column's name
    formula: Any  # a Formula; for a defined name, NameRef(name)
    composed: bool  # true for a {name: formula} entry


@dataclass(frozen=True)
class ParsedTime:
    start: Period | None  # from
    end: Period | None  # to
    grain: Grain | None
    clock: Reference | None
    fill: Literal["none", "zero"] | None
    now: dt.datetime | None  # as the call sent it, an aware datetime in UTC (tzinfo
    # dt.timezone.utc); None when it sent none


@dataclass(frozen=True)
class ParsedCall:
    metrics: tuple[ParsedMetric, ...]
    by: tuple[Reference, ...]
    where: tuple[Any, ...]  # Conditions
    for_: tuple[ForEntry, ...]
    having: tuple[Any, ...]  # Conditions
    time: ParsedTime | None
    order: tuple[OrderEntry, ...]
    limit: int
    offset: int
    dry_run: bool
    distinct: bool = True
    include_empty: bool = False
    order_metrics: tuple[ParsedMetric, ...] = ()
    order_attributes: tuple[Reference, ...] = ()
    show: tuple[str, ...] | None = None
    detail_model: str | None = None  # the table whose rows form a parent-only call's groups
    # the names the caller's view hides: a date is chosen among the others (`_routing.clocks`)
    hidden: frozenset[str] = frozenset()

    @property
    def needs_detail_model(self) -> bool:
        """The grouped call has parent values and no measure at the detail grain."""
        if not self.by:
            return False
        pending = [metric.formula for metric in self.metrics]
        parent = False
        while pending:
            node = pending.pop()
            if isinstance(node, At):
                parent = True
            elif isinstance(node, NameRef | DistinctCount | Conversion):
                return False
            else:
                pending.extend(_children(node))
        return parent

    @property
    def read_metrics(self) -> tuple[ParsedMetric, ...]:
        return self.metrics + self.order_metrics


def _metric(entry: str | dict[str, str]) -> ParsedMetric:
    if isinstance(entry, str):
        name = entry.strip()
        return ParsedMetric(name, NameRef(name), False)
    ((name, formula),) = entry.items()
    return ParsedMetric(name, parse(formula, "call_formula"), True)


def _time(time: CallTime) -> ParsedTime:
    def period(text: str | None) -> Period | None:
        return None if text is None else parse(text, "period")  # type: ignore[return-value]

    clock = None if time.clock is None else parse(time.clock, "reference")
    now = None if time.now is None else _read_now(time.now)
    return ParsedTime(period(time.from_), period(time.to), time.grain, clock, time.fill, now)  # type: ignore[arg-type]


def _metrics_of(entries: list[str | dict[str, str]]) -> tuple[ParsedMetric, ...]:
    """The metrics in order, each composition's formula with the earlier compositions it names
    expanded; a name given twice keeps its first formula, and a composition's own name in its
    formula stays a name."""
    earlier: dict[str, Any] = {}
    given: set[str] = set()
    metrics: list[ParsedMetric] = []
    for entry in entries:
        metric = _metric(entry)
        if metric.composed:
            metric = replace(metric, formula=_expanded(metric.formula, earlier))
            if metric.name not in given:
                earlier[metric.name] = metric.formula
        given.add(metric.name)
        metrics.append(metric)
    return tuple(metrics)


def parse_call(call: Call) -> ParsedCall:
    """The parsed call. Takes a Call that validated; raises nothing. A composition that names an
    earlier composition holds that composition's formula in place of its name."""
    return ParsedCall(
        metrics=_metrics_of(call.metrics),
        by=tuple(parse(text, "reference") for text in call.by),  # type: ignore[misc]
        where=tuple(parse(text, "condition") for text in call.where),
        for_=tuple(parse(text, "call_for_entry") for text in call.for_),  # type: ignore[misc]
        having=tuple(parse(text, "condition") for text in call.having),
        time=None if call.time is None else _time(call.time),
        order=tuple(parse(text, "order_entry") for text in call.order),  # type: ignore[misc]
        limit=call.limit,
        offset=call.offset,
        dry_run=call.dry_run,
        distinct=call.distinct,
        include_empty=call.include_empty,
        show=None if call.show is None else tuple(call.show),
    )
