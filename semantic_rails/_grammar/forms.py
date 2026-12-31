"""Package and call entry forms and the parser registry."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pyparsing as pp

from .atoms import (
    _CONDITION,
    _LP,
    _MEMBER_CONDITION,
    _ROW_CONDITION,
    _RP,
    _kw,
    _name,
    _named,
    _period_literal,
    _reference,
    _skw,
)
from .formulas import _CALL_FORMULA, _METRIC_FORMULA
from .literals import _check_name, _fail, _number
from .printer import _print_reference, print_tree
from .rows import _ROW, _measure_line, _unit
from .trees import (
    And,
    AnyEntry,
    ChainStep,
    CmpOp,
    ForEntry,
    KeySpec,
    LinkKey,
    MetricLine,
    Not,
    Or,
    OrderEntry,
    Reference,
    RouteKey,
    RouteValue,
    _walk,
)
from .words import _FORM_SHAPES, _IDENT, GRAINS, RESERVED


# ---- the other forms
def _for_parts() -> tuple[pp.ParserElement, pp.ParserElement, pp.ParserElement]:
    """The pieces of a `for` entry: `<entity> with`, the comparison with its number, the scope."""
    cmp_op = pp.Regex(r"!=|<=|>=|=|<|>")
    number = pp.Regex(r"-?\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(
        lambda s, loc, toks: _number(str(toks[0]))
    )
    scope = _skw("over") + (
        _kw("window").set_parse_action(lambda s, loc, toks: "window")
        | (_skw("all") + _skw("time")).set_parse_action(lambda s, loc, toks: "all_time")
        | _period_literal()
    )
    head = _name()("entity") + _skw("with")
    return head, cmp_op("op") + number("number"), pp.Optional(scope("scope"))


def _build_for(s: str, loc: int, toks: pp.ParseResults) -> ForEntry:
    return ForEntry(
        str(_named(toks, "entity")),
        str(_named(toks, "measure")),
        str(_named(toks, "op")),  # type: ignore[arg-type]
        _named(toks, "number"),
        _named(toks, "where"),
        _named(toks, "scope"),
    )


def _for_entry() -> pp.ParserElement:
    """A for: entry: a `where` on the measure stands inside
    brackets with it, `account with (users where country = 'US') > 0 over window`; with no
    `where` there are no brackets, `account with sms_sent > 1`."""
    head, comparison, scope = _for_parts()
    filtered = _LP + _name()("measure") + _skw("where") + _CONDITION("where") + _RP
    entry = head + (filtered | _name()("measure")) + comparison + scope
    return entry.set_parse_action(_build_for)


def _any_entry(entity: str, member: str, where: Any, scope: Any, *, none: bool) -> AnyEntry:
    op: CmpOp = "=" if none else ">"
    return AnyEntry(entity, f"any({member})", op, 0, where, scope, member)


def _build_any(s: str, loc: int, toks: pp.ParseResults) -> AnyEntry:
    """`any(tag where ...)` as it stands, or a test of `any(tag).label`, which one member passes."""
    entity, scope = str(_named(toks, "entity")), _named(toks, "scope")
    if "member" in toks:
        member, where = str(_named(toks, "member")), _named(toks, "where")
        return _any_entry(entity, member, where, scope, none="none" in toks)
    test, none = _named(toks, "test"), False
    while isinstance(test, Not):
        test, none = test.arg, not none
    members = list(
        dict.fromkeys(ref.steps[0].name for ref in _walk(test) if isinstance(ref, Reference))
    )
    if isinstance(test, And | Or):
        one = _any_entry(entity, members[0], test, scope, none=none)
        _fail(
            "unknown_word",
            "One for entry tests one member: it does not say whether the same member passes both "
            "tests, or a different one each.",
            f"{print_tree(one)} when the same member passes both; else one entry for each test"
            if len(members) == 1
            else "write one entry for each member tested",
            s,
            loc,
        )
    return _any_entry(entity, members[0], test, scope, none=none)


def _call_for_entry() -> pp.ParserElement:
    """A for entry of a call: a package's, or whether an entity has any member that passes a test,
    `account with any(user).country = 'US'` or `account with not any(user where country = 'US')`."""
    head, _, scope = _for_parts()
    ahead = pp.FollowedBy(pp.Regex(r"(?:not\b\s*|\(\s*)*any\b"))
    where = pp.Optional(_skw("where") + _CONDITION("where"))
    whole = pp.Optional(_kw("not")("none")) + _skw("any") + _LP + _name()("member") + where + _RP
    entry = head + ahead + (whole + ~pp.Literal(".") | _MEMBER_CONDITION("test")) + scope
    return entry.set_parse_action(_build_any) | _for_entry()


def _old_for_entries() -> pp.ParserElement:
    """The older spellings that are refused, read only to show the entry rewritten: the
    `where` after the number, brackets round a measure with no `where`, and the two together."""
    head, comparison, scope = _for_parts()
    where = _skw("where") + _CONDITION("where")
    after = head + _name()("measure") + comparison + where + scope
    bracketed = head + _LP + _name()("measure") + _RP + comparison + scope
    both = head + _LP + _name()("measure") + _RP + comparison + where + scope
    return (after | both | bracketed).set_parse_action(_build_for)


def _order_entry() -> pp.ParserElement:
    # the time column is named by its grain word, and an order entry names
    # a result column, so a grain word is read there as the time column's name
    time_column = pp.one_of(list(GRAINS), as_keyword=True)
    column = time_column | _reference().add_parse_action(
        lambda s, loc, toks: _print_reference(toks[0])
    )
    return (column + pp.Optional(_kw("asc") | _kw("desc"))).set_parse_action(
        lambda s, loc, toks: OrderEntry(str(toks[0]), len(toks) == 2 and toks[1] == "desc")
    )


def _key_columns() -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> str:
        column = str(toks[0])
        if column in RESERVED:
            _fail(
                "reserved_word",
                f"{column} is a word of the grammar and cannot be listed as a key column.",
                f'give the column another name first: derived: {{{column}_value: "{column}"}}',
                s,
                loc,
            )
        return column

    column = pp.Regex(_IDENT + r"(?![^\s+])").set_parse_action(check)
    return (column + pp.ZeroOrMore(pp.Suppress("+") + column)).set_parse_action(
        lambda s, loc, toks: [tuple(str(t) for t in toks)]
    )


def _key_line() -> pp.ParserElement:
    word = pp.Regex(r"\S+")
    line = (
        pp.one_of(["primary", "unique", "foreign"], as_keyword=True)("kind")
        + word.copy().add_condition(lambda s, loc, toks: toks[0] != "as")("entity")
        + pp.Optional(_skw("as") + word("role"))
    )

    def build(s: str, loc: int, toks: pp.ParseResults) -> KeySpec:
        entity = _check_name(str(toks["entity"]), "entity", s, s.find(str(toks["entity"])))
        role = toks.get("role")
        if role is not None:
            role = _check_name(str(role), "role", s, s.rfind(str(role)))
        return KeySpec(toks["kind"], entity, role)

    return line.set_parse_action(build)


def _arrowed(arrows: Sequence[str], what: tuple[str, str]) -> pp.ParserElement:
    word = pp.Regex(r"[^\s<>=?\-]+")

    def build(s: str, loc: int, toks: pp.ParseResults) -> tuple[str, str, str]:
        left, arrow, right = str(toks[0]), str(toks[1]), str(toks[2])
        if arrow not in arrows:
            _fail(
                "bad_arrow",
                f"{arrow} is not an arrow of graph.yml.",
                _FORM_SHAPES["link_key" if what[0] == "entity" else "route_key"],
                s,
                s.find(arrow),
            )
        _check_name(left, what[0], s, 0)
        _check_name(right, what[1], s, s.rfind(right))
        return (left, arrow, right)

    return (word + pp.Regex(r"[<>=?\-]+") + word).set_parse_action(
        lambda s, loc, toks: [build(s, loc, toks)]
    )


def _route_value() -> pp.ParserElement:
    any_step = (_skw("any") + _LP + pp.Regex(_IDENT) + _RP).set_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]), any=True)
    )
    step = any_step | pp.Regex(r"[^\s.()]+").set_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]))
    )
    chain = pp.Group(step + pp.ZeroOrMore(pp.Suppress(".") + step))
    role = pp.Group(step)
    value = (_skw("through") + chain("through") + pp.Optional(_skw("as") + role("role"))) | (
        _skw("as") + role("role")
    )

    def build(s: str, loc: int, toks: pp.ParseResults) -> RouteValue:
        through = list(toks.get("through", []))
        role_steps = list(toks.get("role", []))
        for item in through + role_steps:
            if item.any:
                _fail(
                    "route_names_any",
                    "A route may never name an any() reading.",
                    "write one plain way: through <entity>[.<entity>][ as <role>]",
                    s,
                    s.find("any("),
                )
        names = tuple(_check_name(item.name, "entity", s, s.find(item.name)) for item in through)
        role_name = (
            _check_name(role_steps[0].name, "role", s, s.rfind(role_steps[0].name))
            if role_steps
            else None
        )
        return RouteValue(names, role_name)

    return value.set_parse_action(build)


_PARSERS: dict[str, pp.ParserElement] = {
    "measure_line": _measure_line(),
    "row_value": _ROW,
    "metric_line": (_METRIC_FORMULA + pp.Optional(_unit())).set_parse_action(
        lambda s, loc, toks: MetricLine(toks[0], _named(toks, "unit"))
    ),
    "call_formula": _CALL_FORMULA,
    "condition": _CONDITION,
    "row_condition": _ROW_CONDITION,
    "for_entry": _for_entry(),
    "call_for_entry": _call_for_entry(),
    "reference": _reference(),
    "order_entry": _order_entry(),
    "period": _period_literal(),
    "key_columns": _key_columns(),
    "key_line": _key_line(),
    "link_key": _arrowed(("->", "->?", "<->"), ("entity", "entity")).add_parse_action(
        lambda s, loc, toks: LinkKey(toks[0][0], toks[0][2], toks[0][1])
    ),
    "route_key": _arrowed(("->",), ("model", "entity")).add_parse_action(
        lambda s, loc, toks: RouteKey(toks[0][0], toks[0][2])
    ),
    "route_value": _route_value(),
}
_OLD_FOR_ENTRIES = _old_for_entries()

# The parsers are shared by every thread, so nothing in them is set up on
# first use. Every parse action and condition above takes (s, loc, toks): pyparsing guesses the
# arity of a shorter one on its first call, in state the function's threads share, and two first
# calls at once could leave the guess wrong for the life of the process. And each parser is
# streamlined here, at import, where pyparsing would otherwise rewrite it on its first parse.
# Each also keeps the text's tabs: pyparsing would turn a tab into spaces before reading, inside
# a quoted value too, where it is part of the value; between words it is white space.
for _parser in (*_PARSERS.values(), _OLD_FOR_ENTRIES):
    _parser.parse_with_tabs().streamline()
