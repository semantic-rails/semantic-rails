"""Parsers for call and metric formulas."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

import pyparsing as pp

from .atoms import (
    _COMMA,
    _CONDITION,
    _LP,
    _RP,
    _arithmetic,
    _kw,
    _name,
    _named,
    _reference,
    _skw,
    _unsigned_number,
)
from .literals import _LONGEST_WHOLE, _fail
from .rows import _call_fallback
from .trees import (
    At,
    Conversion,
    DistinctCount,
    NameRef,
    Rank,
    Reference,
    Share,
    Statistic,
    TimeFunction,
)
from .words import _CONVERSION_UNITS, _FORMULA_FORMS, _IDENT, _STATS, _TIME_UNITS, GRAINS


# ---- formulas
def _count_of(function: str) -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> int:
        raw = str(toks[0])
        if "." in raw or len(raw) > _LONGEST_WHOLE or int(raw) <= 0:
            _fail(
                "bad_call",
                f"{function} counts a whole number of units greater than 0, not {raw}.",
                f"write {_FORMULA_FORMS[function]}",
                s,
                loc,
            )
        return int(raw)

    return pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(check)


def _unit_of(function: str, units: Mapping[str, str]) -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> str:
        word = str(toks[0])
        if word not in units:
            _fail(
                "bad_call",
                f"{word} is not a unit {function} takes.",
                f"write {_FORMULA_FORMS[function]}, the unit one of {', '.join(sorted(set(units.values()), key=_unit_rank))}",
                s,
                loc,
            )
        return units[word]

    return pp.Regex(_IDENT).set_parse_action(check)


def _unit_rank(unit: str) -> int:
    return ("minute", "hour", *GRAINS).index(unit)


def _per_target() -> pp.ParserElement:
    def no_any(s: str, loc: int, toks: pp.ParseResults) -> Reference:
        ref: Reference = toks[0]
        if any(step.any for step in ref.steps):
            _fail(
                "unknown_word",
                "per any(...) is refused: any() is for by and for only.",
                "per <entity>, per <role>, per <chain> or per <grain>, such as per account",
                s,
                loc,
            )
        return ref

    grain = pp.one_of(list(GRAINS), as_keyword=True).set_parse_action(
        lambda s, loc, toks: str(toks[0])
    )
    return _skw("per") + (grain | _reference().add_parse_action(no_any))


def _formula(allow_distinct: bool) -> pp.ParserElement:
    formula = pp.Forward()
    per = pp.Optional(_per_target()("per"))
    p = pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])")

    def statistic(s: str, loc: int, toks: pp.ParseResults) -> Statistic:
        return Statistic(_named(toks, "stat"), _named(toks, "input"), _named(toks, "per"), None)

    def percentile(s: str, loc: int, toks: pp.ParseResults) -> Statistic:
        value = Decimal(str(_named(toks, "p")))
        if not 0 <= value <= 1:
            _fail(
                "bad_call",
                f"percentile takes p from 0 to 1, not {toks['p']}.",
                f"write {_FORMULA_FORMS['percentile']}",
                s,
                loc,
            )
        return Statistic("percentile", _named(toks, "input"), _named(toks, "per"), value)

    stat = (
        pp.one_of(list(_STATS), as_keyword=True)("stat") + _LP + formula("input") + per + _RP
    ).set_parse_action(statistic)
    pct = (
        _skw("percentile") + _LP + formula("input") + per + _COMMA + p("p") + _RP
    ).set_parse_action(percentile)
    to_date = (
        pp.one_of(["ytd", "qtd", "mtd"], as_keyword=True) + _LP + formula + _RP
    ).set_parse_action(lambda s, loc, toks: TimeFunction(toks[0], toks[1]))
    running = (
        _skw("running")
        + _LP
        + formula
        + pp.Optional(_kw("over") + _skw("all") + _skw("time"))
        + _RP
    ).set_parse_action(
        lambda s, loc, toks: TimeFunction("running", toks[0], over_all_time=len(toks) == 2)
    )
    previous = (
        _skw("previous")
        + _LP
        + formula
        + pp.Optional(_COMMA + _count_of("previous") + _unit_of("previous", _TIME_UNITS))
        + _RP
    ).set_parse_action(
        lambda s, loc, toks: TimeFunction(
            "previous", toks[0], *(toks[1:3] if len(toks) == 3 else ())
        )
    )
    rolling = (
        _skw("rolling")
        + _LP
        + formula
        + _COMMA
        + _count_of("rolling")
        + _unit_of("rolling", _TIME_UNITS)
        + _RP
    ).set_parse_action(lambda s, loc, toks: TimeFunction("rolling", toks[0], toks[1], toks[2]))
    share = (
        _skw("share") + _LP + formula + pp.Optional(_skw("across") + _reference()) + _RP
    ).set_parse_action(lambda s, loc, toks: Share(toks[0], toks[1] if len(toks) == 2 else None))

    def conversion_node(s: str, loc: int, toks: pp.ParseResults) -> Conversion:
        keys = tuple(toks[2])
        if len(keys) != len(set(keys)):
            _fail(
                "bad_call",
                "A conversion repeats a matching key.",
                "Write each name after per only once.",
                s,
                loc,
            )
        return Conversion(toks[0], toks[1], keys, toks[3], toks[4])

    conversion = (
        _skw("conversion")
        + _LP
        + _name()
        + _COMMA
        + _name()
        + _skw("per")
        + pp.Group(pp.DelimitedList(_name(), delim="+"))
        + _COMMA
        + _skw("within")
        + _count_of("conversion")
        + _unit_of("conversion", _CONVERSION_UNITS)
        + _RP
    ).set_parse_action(conversion_node)
    calls = stat | pct | to_date | running | previous | rolling | share | conversion
    if allow_distinct:
        at = (
            _skw("at") + _LP + formula + pp.ZeroOrMore(_COMMA + _reference()) + _RP
        ).set_parse_action(lambda s, loc, toks: At(toks[0], tuple(toks[1:])))
        rank = (
            pp.one_of(["rank", "dense_rank"], as_keyword=True)
            + _LP
            + formula
            + pp.one_of(["asc", "desc"], as_keyword=True)
            + _RP
        ).set_parse_action(lambda s, loc, toks: Rank(toks[0], toks[1], toks[2]))
        calls = at | rank | calls

        def distinct(s: str, loc: int, toks: pp.ParseResults) -> DistinctCount:
            ref: Reference = toks[0]
            if any(step.any for step in ref.steps):
                _fail(
                    "unknown_word",
                    "any() is for by and for only.",
                    "count_distinct(<dimension>), such as count_distinct(status)",
                    s,
                    loc,
                )
            return DistinctCount(ref)

        calls = (_skw("count_distinct") + _LP + _reference() + _RP).set_parse_action(
            distinct
        ) | calls
    # A table's column (`orders.amount`): no formula reads one. It is read here as a name no
    # definition has, so the reply is the one a bare column gets, not a fault of the brackets.
    column = pp.Regex(rf"{_IDENT}(?:\.{_IDENT})+")
    name = ((column | _name()) + pp.Optional(_skw("where") + _CONDITION)).set_parse_action(
        lambda s, loc, toks: NameRef(str(toks[0]), toks[1] if len(toks) == 2 else None)
    )
    factor = (
        _unsigned_number()
        | calls
        | _call_fallback("formula", allow_distinct)
        | name
        | (_LP + formula + _RP)
    )
    formula <<= _arithmetic(factor, formula)
    return formula


_CALL_FORMULA = _formula(allow_distinct=True)
_METRIC_FORMULA = _formula(allow_distinct=False)
