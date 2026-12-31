"""Parsers for row values and measure lines."""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, NoReturn

import pyparsing as pp

from .atoms import (
    _COMMA,
    _LP,
    _MODEL_CONDITION,
    _RP,
    _arithmetic,
    _kw,
    _name,
    _named,
    _quoted,
    _reference,
    _skw,
    _text,
    _unsigned_number,
    _Word,
)
from .literals import _fail, _function_list
from .trees import CallNode, ChainStep, Condition, If, Lit, MeasureLine, Reference, _walk
from .words import (
    _CAST_TYPES,
    _DIFF_UNITS,
    _FORMULA_FORMS,
    _IDENT,
    _MEASURE_FORMS,
    _ONE_ARG,
    _ROW_CALL_FORMS,
    _STATS,
    FORMULA_FUNCTIONS,
    GRAINS,
    MEASURE_FUNCTIONS,
    RESERVED,
    ROW_CALLS,
    UNITS,
)


# ---- row values
def _bad_call(name: str, problem: str, s: str, loc: int) -> NoReturn:
    _fail("bad_call", f"{name}(...) {problem}", _ROW_CALL_FORMS[name], s, loc)


def _row_arg(value: Any, name: str, s: str, loc: int) -> Any:
    """An argument that must be a row value (null is allowed as a call's argument)."""
    if isinstance(value, _Word):
        _fail(
            "reserved_word",
            f"{value.word} is a word of the grammar; a column of that name is written in double quotes.",
            f'write "{value.word}", or give the column another name with derived:',
            s,
            value.position,
        )
    if isinstance(value, Condition):
        _bad_call(name, "takes a value here, not a condition.", s, loc)
    return value


def _quoted_word(value: Any, name: str, accepted: Sequence[str], s: str, loc: int) -> str:
    if not (isinstance(value, Lit) and value.kind == "text" and value.value in accepted):
        _bad_call(name, f"takes {', '.join(repr(a) for a in accepted)} in quotes first.", s, loc)
    return str(value.value)


def _whole(value: Any) -> bool:
    return isinstance(value, Lit) and value.kind == "number" and isinstance(value.value, int)


def _build_call(s: str, loc: int, toks: pp.ParseResults) -> Any:
    name = str(toks[0])
    args = list(toks[1:])
    if name not in _ROW_CALL_FORMS:
        fix = f"use one of the calls the grammar has: {_function_list(ROW_CALLS)}"
        if name.lower() == "try_cast":
            fix = f"write cast(x, '<type>') in place of try_cast. {fix}"
        _fail("unknown_function", f"{name}(...) is not a call the grammar has.", fix, s, loc)
    count = len(args)
    if name == "now" and count:
        _bad_call(name, "takes no arguments.", s, loc)
    if name == "if":
        if count != 3:
            _bad_call(name, f"takes a condition and two values, not {count} arguments.", s, loc)
        if not isinstance(args[0], Condition):
            _bad_call(name, "takes a condition first.", s, loc)
        if any(isinstance(ref, Reference) and len(ref.steps) != 1 for ref in _walk(args[0])):
            _bad_call(name, "reads only columns of its own table.", s, loc)
        return If(args[0], _row_arg(args[1], name, s, loc), _row_arg(args[2], name, s, loc))
    if name in _ONE_ARG or name in ("power", "nullif", "replace"):
        wanted = 1 if name in _ONE_ARG else {"power": 2, "nullif": 2, "replace": 3}[name]
        if count != wanted:
            _bad_call(name, f"takes {wanted} arguments, not {count}.", s, loc)
    elif name in ("coalesce", "concat"):
        if count < 2:
            _bad_call(name, "takes two or more values.", s, loc)
    elif name == "round":
        if count not in (1, 2) or (count == 2 and not _whole(args[1])):
            _bad_call(name, "takes a value and, optionally, a whole number.", s, loc)
    elif name in ("substr", "substring"):
        if count not in (2, 3):
            _bad_call(name, f"takes 2 or 3 arguments, not {count}.", s, loc)
        if any(isinstance(a, Lit) and a.kind == "number" and not _whole(a) for a in args[1:]):
            _bad_call(name, "counts from a whole number.", s, loc)
    elif name in ("date_diff", "date_add"):
        if count != 3:
            _bad_call(name, f"takes 3 arguments, not {count}.", s, loc)
        _quoted_word(args[0], name, _DIFF_UNITS, s, loc)
        if (
            name == "date_add"
            and isinstance(args[1], Lit)
            and args[1].kind == "number"
            and not _whole(args[1])
        ):
            _bad_call(name, "adds a whole number of units.", s, loc)
        return CallNode(
            name, (args[0], _row_arg(args[1], name, s, loc), _row_arg(args[2], name, s, loc))
        )
    elif name == "date_trunc":
        if count != 2:
            _bad_call(name, f"takes 2 arguments, not {count}.", s, loc)
        _quoted_word(args[0], name, GRAINS, s, loc)
        return CallNode(name, (args[0], _row_arg(args[1], name, s, loc)))
    elif name == "cast":
        if count != 2:
            _bad_call(name, f"takes 2 arguments, not {count}.", s, loc)
        target = args[1]
        if not (
            isinstance(target, Lit) and target.kind == "text" and _cast_type(str(target.value))
        ):
            _bad_call(name, "takes one of its types in quotes second.", s, loc)
        return CallNode(name, (_row_arg(args[0], name, s, loc), target))
    return CallNode(name, tuple(_row_arg(a, name, s, loc) for a in args))


def _cast_type(text: str) -> bool:
    if text in _CAST_TYPES:
        return True
    found = re.fullmatch(r"decimal\((\d+),(\d+)\)", text.replace(" ", ""))
    if found is None:
        return False
    return 1 <= int(found.group(1)) <= 38 and 0 <= int(found.group(2)) <= int(found.group(1))


def _call_fallback(place: str, allow_distinct: bool = False) -> pp.ParserElement:
    """A name before "(" that no form of this place reads: unknown_function, or bad_call for a
    function this place has whose arguments are not in its form."""

    def refuse(s: str, loc: int, toks: pp.ParseResults) -> NoReturn:
        name = str(toks[0])
        if place == "row":
            if name in _ROW_CALL_FORMS:
                _bad_call(name, "is not written in its form.", s, loc)
            _build_call(s, loc, toks)
        if place == "measure":
            if name == "count":
                inner = re.match(
                    r"count\s*\(\s*(?:distinct\s+)?(" + _IDENT + r"(?:\." + _IDENT + r")*)", s[loc:]
                )
                target = inner.group(1) if inner and inner.group(1) not in RESERVED else "<entity>"
                _fail(
                    "count_takes_nothing",
                    f"count() takes nothing in the brackets. For the number of different "
                    f"{target}s write count_distinct({target}).",
                    f"count(), or count_distinct({target})",
                    s,
                    loc,
                )
            if name in MEASURE_FUNCTIONS:
                _fail(
                    "bad_call",
                    f"{name}(...) is not written in its form.",
                    f"write a measure line as one of: {_MEASURE_FORMS}",
                    s,
                    loc,
                )
            extra = (
                " A time function belongs to a metric or a call."
                if name in FORMULA_FUNCTIONS
                else ""
            )
            _fail(
                "unknown_function",
                f"{name}(...) is not a function of a measure line.{extra}",
                f"use one of: {_MEASURE_FORMS}",
                s,
                loc,
            )
        if name in _FORMULA_FORMS and (name != "count_distinct" or allow_distinct):
            _fail(
                "bad_call",
                f"{name}(...) is not written in its form.",
                f"write {_FORMULA_FORMS[name]}",
                s,
                loc,
            )
        if name == "count_distinct":
            inner = re.match(r"count_distinct\s*\((.*?)\)", s[loc:])
            target = inner.group(1).strip() if inner else "<dimension>"
            _fail(
                "unknown_function",
                "A metric cannot compose count_distinct(...); a distinct count is a measure.",
                f"write the measure line count_distinct({target}) in the dimension's model, and name "
                "that measure here",
                s,
                loc,
            )
        call_forms = {
            "at": "at(<formula>[, <by column>, ...])",
            "rank": "rank(<formula> asc|desc)",
            "dense_rank": "dense_rank(<formula> asc|desc)",
        }
        if allow_distinct and name in call_forms:
            _fail("bad_call", f"{name}(...) is not written in its form.", call_forms[name], s, loc)
        names = list(FORMULA_FUNCTIONS) + (
            ["count_distinct", *call_forms] if allow_distinct else []
        )
        _fail(
            "unknown_function",
            f"{name}(...) is not a function of a formula.",
            "write (<measure> where <condition>)"
            if name.lower() == "where"
            else f"use one of: {_function_list(names)}",
            s,
            loc,
        )

    return (pp.Regex(_IDENT) + pp.FollowedBy("(")).set_parse_action(refuse)


def _row_value() -> pp.ParserElement:
    row = pp.Forward()
    bare_word = (
        pp.Regex(_IDENT)
        .add_condition(lambda s, loc, toks: str(toks[0]) in RESERVED)
        .set_parse_action(lambda s, loc, toks: _Word(str(toks[0]), loc))
    )
    null = _kw("null").set_parse_action(lambda s, loc, toks: Lit("null", None))
    argument = _MODEL_CONDITION | row | null | bare_word
    call = (
        pp.Regex(_IDENT) + _LP + pp.Optional(pp.DelimitedList(argument)) + _RP
    ).set_parse_action(_build_call)
    bare_column = _name().add_parse_action(
        lambda s, loc, toks: Reference((ChainStep(str(toks[0])),))
    )
    quoted_column = _quoted().add_parse_action(
        lambda s, loc, toks: Reference((ChainStep(str(toks[0]), quoted=True),))
    )
    column = bare_column | quoted_column
    operand = (
        _unsigned_number()
        | _text()
        | _kw("true").set_parse_action(lambda s, loc, toks: Lit("boolean", True))
        | _kw("false").set_parse_action(lambda s, loc, toks: Lit("boolean", False))
        | call
        | _call_fallback("row")
        | column
        | (_LP + row + _RP)
    )
    row <<= _arithmetic(operand, row)
    return row


_ROW = _row_value()


def _unit() -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> str:
        unit = str(toks[0])
        if unit not in UNITS:
            _fail(
                "unknown_unit",
                f"{unit} is not a unit.",
                "write as percent, as ratio, as count, as number, or as a lower-case currency code "
                "such as as usd",
                s,
                loc,
            )
        return unit

    return _skw("as") + pp.Regex(_IDENT).set_parse_action(check)("unit")


# ---- the measure line
def _measure_line() -> pp.ParserElement:
    def p_value(s: str, loc: int, toks: pp.ParseResults) -> Decimal:
        value = Decimal(str(toks[0]))
        if not 0 <= value <= 1:
            _fail(
                "bad_call",
                f"percentile takes p from 0 to 1, not {toks[0]}.",
                "percentile(x, p), such as percentile(latency_ms, 0.9)",
                s,
                loc,
            )
        return value

    def one_column(s: str, loc: int, toks: pp.ParseResults) -> MeasureLine:
        ref: Reference = toks[1]
        if len(ref.steps) != 1 or ref.steps[0].any:
            _fail(
                "bad_call",
                f"{toks[0]}(...) takes one column of this table.",
                _MEASURE_FORMS,
                s,
                loc,
            )
        return MeasureLine(toks[0], ref, None, None, None, None)

    def distinct(s: str, loc: int, toks: pp.ParseResults) -> MeasureLine:
        ref: Reference = toks[0]
        if any(step.any for step in ref.steps):
            _fail(
                "unknown_word",
                "any() is for by and for only; a measure counts each member once by one way.",
                f"count_distinct({ref.steps[-1].name})",
                s,
                loc,
            )
        return MeasureLine("count_distinct", ref, None, None, None, None)

    p = pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(p_value)
    aggregate = (
        (_skw("count") + _LP + _RP).set_parse_action(
            lambda s, loc, toks: MeasureLine("count", None, None, None, None, None)
        )
        | (_skw("count_distinct") + _LP + _reference() + _RP).set_parse_action(distinct)
        | (pp.one_of(list(_STATS), as_keyword=True) + _LP + _ROW + _RP).set_parse_action(
            lambda s, loc, toks: MeasureLine(toks[0], toks[1], None, None, None, None)
        )
        | (_skw("percentile") + _LP + _ROW + _COMMA + p + _RP).set_parse_action(
            lambda s, loc, toks: MeasureLine("percentile", toks[0], toks[1], None, None, None)
        )
        | (
            (_kw("last") | _kw("first")) + _LP + _reference(keep_quotes=True) + _RP
        ).set_parse_action(one_column)
        | _call_fallback("measure")
    )
    line = (
        aggregate("aggregate")
        + pp.Optional(_skw("where") + _MODEL_CONDITION("where"))
        + pp.Optional(_skw("by") + _reference()("by"))
        + pp.Optional(_unit())
    )

    def build(s: str, loc: int, toks: pp.ParseResults) -> MeasureLine:
        base: MeasureLine = _named(toks, "aggregate")
        return MeasureLine(
            base.function,
            base.argument,
            base.p,
            _named(toks, "where"),
            _named(toks, "by"),
            _named(toks, "unit"),
        )

    return line.set_parse_action(build)
