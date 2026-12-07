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
from collections.abc import Callable
from dataclasses import dataclass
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
    ForEntry,
    Form,
    GrammarError,
    NameRef,
    OrderEntry,
    Period,
    Reference,
    parse,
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


def _each(values: list[Any], key: str, check: Callable[[Any, str], object]) -> list[Any]:
    """Check every entry of a list field, so that each bad entry is reported at (key, i)."""
    faults: list[InitErrorDetails] = []
    for index, value in enumerate(values):
        try:
            check(value, f"{key}[{index}]")
        except PydanticCustomError as error:
            faults.append(_fault((index,), error, value))
    _report("Call", faults)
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

    @field_validator("metrics")
    @classmethod
    def _metrics(cls, values: list[str | dict[str, str]]) -> list[str | dict[str, str]]:
        return _each(values, "metrics", _check_metric)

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
        return _each(values, "for", _reader("for_entry"))

    @field_validator("having")
    @classmethod
    def _having(cls, values: list[str], info: ValidationInfo) -> list[str]:
        # having compares result columns by name, so an entry that does not read is refused at
        # that entry with the columns it may compare
        names = [
            m if isinstance(m, str) else next(iter(m), "") for m in info.data.get("metrics", [])
        ]
        columns = ", ".join(dict.fromkeys([*info.data.get("by", []), *names]))

        def check(text: str, at: str) -> object:
            try:
                return parse(text, "condition")
            except GrammarError as error:
                fix = f"compare a result column by name: {columns}" if columns else error.fix
                raise _refuse(error.code, at, error.problem, fix) from None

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


def parse_call(call: Call) -> ParsedCall:
    """The parsed call. Takes a Call that validated; raises nothing."""
    return ParsedCall(
        metrics=tuple(_metric(entry) for entry in call.metrics),
        by=tuple(parse(text, "reference") for text in call.by),  # type: ignore[misc]
        where=tuple(parse(text, "condition") for text in call.where),
        for_=tuple(parse(text, "for_entry") for text in call.for_),  # type: ignore[misc]
        having=tuple(parse(text, "condition") for text in call.having),
        time=None if call.time is None else _time(call.time),
        order=tuple(parse(text, "order_entry") for text in call.order),  # type: ignore[misc]
        limit=call.limit,
        offset=call.offset,
        dry_run=call.dry_run,
    )
