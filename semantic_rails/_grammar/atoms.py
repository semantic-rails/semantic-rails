"""Grammar primitives, row conditions and arithmetic."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pyparsing as pp

from .literals import _fail, _number, _period
from .printer import _print_reference
from .trees import (
    And,
    Arithmetic,
    ChainStep,
    Comparison,
    InList,
    IsNull,
    Lit,
    Negative,
    Not,
    Or,
    Parameter,
    Period,
    Reference,
    TextMatch,
)
from .words import _FORM_SHAPES, _IDENT, _UNSTABLE_CASE_LETTERS, RESERVED


# ---------------------------------------------------------------- the grammar, built once
@dataclass(frozen=True)
class _Word:
    """A bare grammar word where a call's argument is due: date_trunc(month, x)."""

    word: str
    position: int


@dataclass(frozen=True)
class _Tail:
    """The part of a condition after its name."""

    kind: str
    position: int
    a: Any = None
    b: Any = None


def _named(toks: pp.ParseResults, name: str) -> Any:
    """The one value a results name holds, or None when the text left it out."""
    if name not in toks:
        return None
    value = toks[name]
    while isinstance(value, pp.ParseResults):
        value = value[0]
    return value


def _kw(word: str) -> pp.ParserElement:
    return pp.Keyword(word)


def _skw(word: str) -> pp.ParserElement:
    return pp.Suppress(pp.Keyword(word))


_LP = pp.Suppress("(")
_RP = pp.Suppress(")")
_COMMA = pp.Suppress(",")


def _not_reserved(s: str, loc: int, toks: pp.ParseResults) -> bool:
    return str(toks[0]) not in RESERVED


def _name() -> pp.ParserElement:
    return pp.Regex(_IDENT).add_condition(_not_reserved)


def _quoted() -> pp.ParserElement:
    return pp.Regex(r'"[^"\x00\n]+"').set_parse_action(lambda s, loc, toks: toks[0][1:-1])


def _reference(*, keep_quotes: bool = False) -> pp.ParserElement:
    any_step = (_skw("any") + _LP + _name() + _RP).set_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]), any=True)
    )
    bare_step = _name().add_parse_action(lambda s, loc, toks: ChainStep(str(toks[0])))
    quoted_step = _quoted().add_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]), quoted=keep_quotes)
    )
    step = any_step | bare_step | quoted_step

    def build(s: str, loc: int, toks: pp.ParseResults) -> Reference:
        steps = tuple(toks)
        # Only a single-step reference in a model expression can name a physical warehouse column;
        # a dotted chain or semantic reference names entities/attributes/dimensions/clocks.
        if len(steps) > 1:
            steps = tuple(ChainStep(st.name, st.any) for st in steps)
        return Reference(steps)

    return (step + pp.ZeroOrMore(pp.Suppress(".") + step)).set_parse_action(build)


def _text_value(s: str, loc: int, toks: pp.ParseResults) -> Lit:
    return Lit("text", str(toks[0])[1:-1].replace("''", "'"))


def _text() -> pp.ParserElement:
    return pp.Regex(r"'(?:[^']|'')*'").set_parse_action(_text_value)


def _unsigned_number() -> pp.ParserElement:
    return pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(
        lambda s, loc, toks: Lit("number", _number(str(toks[0])))
    )


def _signed_number() -> pp.ParserElement:
    return pp.Regex(r"-?\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(
        lambda s, loc, toks: Lit("number", _number(str(toks[0])))
    )


def _period_value(s: str, loc: int, toks: pp.ParseResults) -> Period:
    raw = str(toks[0])
    period = _period(raw)
    if period is None:
        _fail(
            "unknown_word",
            f"{raw} is not a period literal the grammar can read.",
            _FORM_SHAPES["period"],
            s,
            loc,
        )
    return period


def _period_literal() -> pp.ParserElement:
    """A period literal: a year, a quarter, a month or a day."""
    return pp.Regex(r"\d{4}(?:-(?:Q\d|\d{2}(?:-\d{2})?))?(?![A-Za-z0-9_.\-])").set_parse_action(
        _period_value
    )


def _dated_literal() -> pp.ParserElement:
    """A date or period literal in a condition (it has a dash; a bare year is a number)."""
    return pp.Regex(r"\d{4}-(?:Q\d|\d{2}(?:-\d{2})?)(?![A-Za-z0-9_.\-])").set_parse_action(
        lambda s, loc, toks: Lit("period", _period_value(s, loc, toks).text)
    )


def _parameter() -> pp.ParserElement:
    return pp.Regex(r":" + _IDENT).set_parse_action(
        lambda s, loc, toks: Parameter(str(toks[0])[1:])
    )


def _like_fix(name: str, negated: bool, pattern: str) -> str:
    """The one text word the pattern means, or all three where it fits none."""
    lead = "not " if negated else ""
    for word, shape in (
        ("contains", r"%([^%_\\]+)%"),
        ("starts_with", r"([^%_\\]+)%"),
        ("ends_with", r"%([^%_\\]+)"),
    ):
        found = re.fullmatch(shape, pattern)
        if found and not any(letter in _UNSTABLE_CASE_LETTERS for letter in found.group(1)):
            quoted = found.group(1).replace("'", "''")
            return f"{lead}{name} {word} '{quoted}'"
    return (
        f"write {lead}{name} contains 'x', {lead}{name} starts_with 'x' or {lead}{name} ends_with 'x', "
        f"or list the exact values with {name} in ('a', 'b')"
    )


def _build_atom(s: str, loc: int, toks: pp.ParseResults) -> Any:
    name: Reference = toks[0]
    tail: _Tail = toks[1]
    shown = _print_reference(name)
    refs = (name, tail.b) if isinstance(tail.b, Reference) else (name,)
    if any(step.any for ref in refs for step in ref.steps):
        _fail(
            "unknown_word",
            "any() is for by and for only; a condition cannot read many members as one.",
            # the for form
            "filter entities in for, such as account with (users where country = 'US') > 0, or in a "
            "call account with any(user).country = 'US'",
            s,
            loc,
        )
    if tail.kind == "cmp":
        return Comparison(name, tail.a, tail.b)
    if tail.kind == "in":
        return InList(name, tuple(tail.b), negated=tail.a)
    if tail.kind == "is":
        return IsNull(name, negated=tail.a)
    if tail.kind == "like":
        pattern = tail.b.value if isinstance(tail.b, Lit) else ""
        _fail(
            "like_refused",
            "like and ilike are not in the grammar; a text word says what a pattern says.",
            _like_fix(shown, tail.a, str(pattern)),
            s,
            tail.position,
        )
    text = tail.b
    if isinstance(text, Lit):
        letters = sorted({c for c in str(text.value) if c in _UNSTABLE_CASE_LETTERS})
        if letters:
            _fail(
                "text_word_letter",
                f"{' '.join(letters)} folds to lower case differently on different warehouses, so "
                f"{tail.a} cannot read it.",
                f"match the exact values with {shown} in ('...')",
                s,
                tail.position,
            )
        text = str(text.value)
    return TextMatch(name, tail.a, text)


def _fold_logic(kind: type[And] | type[Or]) -> Callable[[str, int, pp.ParseResults], Any]:
    def fold(s: str, loc: int, toks: pp.ParseResults) -> Any:
        if len(toks) == 1:
            return toks[0]
        args: list[Any] = []
        for item in toks:
            args.extend(item.args if isinstance(item, kind) else (item,))
        return kind(tuple(args))

    return fold


def _conditions(
    comparison: pp.ParserElement,
    item: pp.ParserElement,
    text_value: pp.ParserElement,
    *,
    reference: pp.ParserElement | None = None,
) -> pp.ParserElement:
    """The right operands accepted for comparisons, membership and text matches."""
    cond = pp.Forward()
    cmp_op = pp.Regex(r"!=|<=|>=|=|<|>")
    cmp_tail = (cmp_op + comparison).set_parse_action(
        lambda s, loc, toks: _Tail("cmp", loc, str(toks[0]), toks[1])
    )
    in_tail = (
        pp.Optional(_kw("not")) + _skw("in") + _LP + pp.Group(pp.DelimitedList(item)) + _RP
    ).set_parse_action(lambda s, loc, toks: _Tail("in", loc, len(toks) == 2, list(toks[-1])))
    is_tail = (
        pp.Suppress(pp.CaselessKeyword("is"))
        + pp.Optional(pp.CaselessKeyword("not"))
        + pp.Suppress(pp.CaselessKeyword("null"))
    ).set_parse_action(lambda s, loc, toks: _Tail("is", loc, len(toks) == 1))
    text_tail = (
        (_kw("contains") | _kw("starts_with") | _kw("ends_with")) + text_value
    ).set_parse_action(lambda s, loc, toks: _Tail("text", loc, str(toks[0]), toks[1]))
    like_tail = (
        pp.Optional(_kw("not")) + (_kw("like") | _kw("ilike")) + pp.Optional(_text())
    ).set_parse_action(
        lambda s, loc, toks: _Tail(
            "like", loc, str(toks[0]) == "not", toks[-1] if isinstance(toks[-1], Lit) else None
        )
    )
    atom = pp.Forward()
    ref = reference or _reference()
    core = (ref + (cmp_tail | in_tail | is_tail | text_tail | like_tail)).set_parse_action(
        _build_atom
    )
    negated = (_skw("not") + atom).set_parse_action(lambda s, loc, toks: Not(toks[0]))
    atom <<= negated | (_LP + cond + _RP) | core
    conjunction = (atom + pp.ZeroOrMore(_skw("and") + atom)).set_parse_action(_fold_logic(And))
    cond <<= (conjunction + pp.ZeroOrMore(_skw("or") + conjunction)).set_parse_action(
        _fold_logic(Or)
    )
    return cond


_LITERAL = (
    _dated_literal()
    | _signed_number()
    | _text()
    | _kw("true").set_parse_action(lambda s, loc, toks: Lit("boolean", True))
    | _kw("false").set_parse_action(lambda s, loc, toks: Lit("boolean", False))
)


def _literal_only(s: str, loc: int, toks: pp.ParseResults) -> None:
    _fail(
        "unknown_word",
        "A membership or text match takes literal values.",
        "write literals in the list or quote the text to match; compare columns with = or !=",
        s,
        loc,
    )


def _word_for_a_value(s: str, loc: int, toks: pp.ParseResults) -> None:
    word = str(toks[0])
    if word == "null":
        _fail("unknown_word", "A blank is tested, not compared.", "<name> is null", s, loc)
    _fail("unknown_word", f"{word} is written in lower case.", f"write {word}", s, loc)


# NULL, TRUE and FALSE in any other case would otherwise be read as column names.
_WORD_FOR_A_VALUE = pp.MatchFirst(
    [pp.CaselessKeyword(word) for word in ("null", "true", "false")]
).add_parse_action(_word_for_a_value)
_NAME_IN_MATCH = _reference().add_parse_action(_literal_only)
_CONDITION = _conditions(
    _LITERAL | _WORD_FOR_A_VALUE | _reference(), _LITERAL | _NAME_IN_MATCH, _text() | _NAME_IN_MATCH
)
# Model-local conditions (`if(...)` in derived/row values, and a measure line's `where`) read
# physical columns directly, so explicit double quotes are preserved for case-folding warehouses.
_MODEL_CONDITION = _conditions(
    _LITERAL | _WORD_FOR_A_VALUE | _reference(keep_quotes=True),
    _LITERAL | _NAME_IN_MATCH,
    _text() | _NAME_IN_MATCH,
    reference=_reference(keep_quotes=True),
)


def _member_reference() -> pp.ParserElement:
    """`any(tag).label` in a `for` entry of a call, read as `tag.label` of the member tested."""
    member = _skw("any") + _LP + _name() + _RP + pp.Suppress(".") + _reference()
    return member.set_parse_action(
        lambda s, loc, toks: Reference((ChainStep(str(toks[0])), *toks[1].steps))
    )


_MEMBER_CONDITION = _conditions(
    _LITERAL | _WORD_FOR_A_VALUE,
    _LITERAL | _NAME_IN_MATCH,
    _text() | _NAME_IN_MATCH,
    reference=_member_reference(),
)
_ROW_CONDITION = _conditions(_parameter(), _parameter(), _parameter())


def _fold_arithmetic(s: str, loc: int, toks: pp.ParseResults) -> Any:
    node = toks[0]
    for index in range(1, len(toks), 2):
        node = Arithmetic(str(toks[index]), node, toks[index + 1])  # type: ignore[arg-type]
    return node


def _arithmetic(operand: pp.ParserElement, whole: pp.Forward) -> pp.ParserElement:
    """+ - * / with their precedence, and a leading minus: formula, term and factor of 5.3."""
    unary = pp.Forward()
    unary <<= (pp.Suppress("-") + unary).set_parse_action(
        lambda s, loc, toks: Negative(toks[0])
    ) | operand
    term = (unary + pp.ZeroOrMore(pp.one_of("* /") + unary)).set_parse_action(_fold_arithmetic)
    return (term + pp.ZeroOrMore(pp.one_of("+ -") + term)).set_parse_action(_fold_arithmetic)
